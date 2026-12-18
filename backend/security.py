import math
import secrets
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, Literal

import jwt
import pyotp
from cryptography.fernet import Fernet, InvalidToken
from passlib.context import CryptContext
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from config import get_settings
from models import LoginSession, User

TokenType = Literal["access", "refresh", "totp"]
"""What a token may be spent on, carried as its ``typ`` claim.

Three separate types rather than one, and the separation is what makes the
two-step login safe: `decode_token` refuses a token whose type is not the one
asked for, so a half-finished login cannot be spent as a bearer credential and a
bearer credential cannot be spent to skip the second step.
"""

ACCESS_TOKEN_TYPE: TokenType = "access"
"""Value of the ``typ`` claim on tokens accepted as bearer credentials."""

REFRESH_TOKEN_TYPE: TokenType = "refresh"
"""Value of the ``typ`` claim on tokens accepted only by the refresh endpoint."""

TOTP_TOKEN_TYPE: TokenType = "totp"
"""Value of the ``typ`` claim on tokens that authorise one thing: presenting a
second factor.

A third type rather than a reused access token, and the distinction is what
makes the two-step login safe: `decode_token` already refuses a token whose type
is not the one asked for, so a half-finished login cannot be spent as a bearer
credential and a bearer credential cannot be spent to skip the second step."""

TOTP_TOKEN_TTL = timedelta(minutes=5)
"""How long a challenge stays answerable. Long enough to find a phone, short
enough that the token is worthless by the time anybody could misuse it."""

TOTP_SKEW_STEPS = 1
"""Steps either side of now that a code is accepted for.

One step is 30 seconds of tolerance for a phone whose clock has drifted. Wider
multiplies the codes valid at any moment, which is a real weakening; narrower
turns ordinary clock drift into a locked account."""

TOTP_ISSUER = "Daily Tracker"
"""Name shown beside the account in an authenticator app."""

REFRESH_GRACE = timedelta(minutes=1)
"""How long after a rotation the refresh token it replaced is still answered.

Two tabs share one browser's storage and can refresh at the same moment with
the same token; the second asks for what the first was just given. A minute
covers that. Later than that, a token from before the rotation can only be a
copy in use somewhere else, and it ends the session — which a window with no
end would never do, since a copy refreshing just after the owner would get the
current generation each time and stay one step behind for ever.
"""

_pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")

HASH_SLOTS = 2
"""How many passwords are hashed at once; the rest wait their turn.

Each Argon2 hash fills 64 MiB while it runs, and logins arrive in bursts: twenty
at once would hold well over a gigabyte, enough to exhaust the process, whose
restart would also forget every lockout count. Hashing is bound by the CPU, so
on a small machine a third hash at the same moment finishes no sooner anyway."""

_hash_slots = threading.BoundedSemaphore(HASH_SLOTS)

_DUMMY_PASSWORD_HASH = _pwd_context.hash("no account uses this password")
"""A real Argon2 hash that nothing will ever match.

Verifying a login for a username that does not exist against this costs the
same as verifying one for a real account, so the two cases cannot be told
apart by response time. Without it, a missing account would skip hashing
entirely and answer measurably faster than a wrong password for a real one.
"""


class TokenError(Exception):
    """Raised when a token is missing, malformed, expired or of the wrong type."""


class LoginLocked(Exception):
    """Raised when a username has failed to log in too many times recently."""

    def __init__(self, username: str, retry_after: float) -> None:
        """Record who is locked and for how much longer.

        Parameters
        ----------
        username : str
            The username as submitted, not necessarily a real account.
        retry_after : float
            Seconds until the oldest failure in the window ages out and the
            next attempt is allowed again.
        """
        super().__init__(username)
        self.retry_after = retry_after
        """Seconds until the username may try again."""


def lockout_message(retry_after: float) -> str:
    """Say how long a lockout has left, in the words the login form shows.

    Whole minutes rounded up, because "about" is the honest precision: the
    window is measured from a failure the reader did not time. Computed from
    the submitted username's own failures alone, so an unknown username is
    answered exactly as a real one is.

    Parameters
    ----------
    retry_after : float
        Seconds until the next attempt is allowed.

    Returns
    -------
    str
        The sentence for the 429's `detail`.
    """
    minutes = max(1, math.ceil(retry_after / 60))
    wait = "a minute" if minutes == 1 else f"{minutes} minutes"
    return f"Too many attempts. Try again in about {wait}."


def hash_password(password: str) -> str:
    """Hash a plaintext password with Argon2.

    Parameters
    ----------
    password : str
        The plaintext password. Never logged and never stored.

    Returns
    -------
    str
        The encoded Argon2 hash, safe to persist.
    """
    with _hash_slots:
        return _pwd_context.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Check a plaintext password against a stored hash.

    Parameters
    ----------
    password : str
        The candidate plaintext password.
    password_hash : str or None
        The stored Argon2 hash, or None when no account was found. Checked
        against a fixed dummy hash instead of skipped, so a nonexistent
        username costs the same time as a wrong password for a real one.

    Returns
    -------
    bool
        True when the password matches. Always False when `password_hash` is
        None, since the dummy hash matches nothing.
    """
    try:
        with _hash_slots:
            return _pwd_context.verify(password, password_hash or _DUMMY_PASSWORD_HASH)
    except ValueError:
        return False


def utcnow() -> datetime:
    """Return the current instant as naive UTC, the way the database stores it.

    Returns
    -------
    datetime.datetime
        Now, in UTC, without a timezone.
    """
    return datetime.now(UTC).replace(tzinfo=None)


def _mint(
    subject: int,
    token_type: TokenType,
    issued: datetime,
    expires: datetime,
    **extra: int,
) -> str:
    """Sign a token from naive-UTC instants.

    Parameters
    ----------
    subject : int
        Identifier of the user the token authenticates.
    token_type : TokenType
        Written to the ``typ`` claim, so no type can stand in for another.
    issued : datetime.datetime
        When it is issued, naive UTC.
    expires : datetime.datetime
        When it stops being accepted, naive UTC.
    **extra : int
        Further claims: ``sid`` and ``gen``.

    Returns
    -------
    str
        The encoded token.
    """
    settings = get_settings()
    payload = {
        "sub": str(subject),
        "typ": token_type,
        "iat": int(issued.replace(tzinfo=UTC).timestamp()),
        "exp": int(expires.replace(tzinfo=UTC).timestamp()),
        **extra,
    }
    return jwt.encode(payload, settings.signing_key, algorithm=settings.jwt_algorithm)


def create_token(subject: int, token_type: TokenType, ttl: timedelta) -> str:
    """Mint a token that names no sign-in: the challenge of a two-step login.

    Parameters
    ----------
    subject : int
        Identifier of the user the token authenticates.
    token_type : TokenType
        Written to the ``typ`` claim.
    ttl : datetime.timedelta
        How long the token stays valid.

    Returns
    -------
    str
        The encoded token.
    """
    now = utcnow()
    return _mint(subject, token_type, now, now + ttl)


def decode_token(token: str, expected_type: TokenType) -> dict[str, Any]:
    """Verify a token's signature, expiry and type.

    Parameters
    ----------
    token : str
        The encoded token.
    expected_type : TokenType
        The ``typ`` claim the token must carry.

    Returns
    -------
    dict
        The decoded claims.

    Raises
    ------
    TokenError
        If the token is malformed, expired, signed with another key, or of a
        type other than `expected_type`.
    """
    settings = get_settings()
    try:
        claims = jwt.decode(
            token, settings.signing_key, algorithms=[settings.jwt_algorithm]
        )
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc
    if claims.get("typ") != expected_type:
        raise TokenError("wrong token type")
    if not str(claims.get("sub", "")).isdigit():
        raise TokenError("missing subject")
    return claims


def session_ends(session: LoginSession) -> datetime:
    """Return when a sign-in ends unless it is refreshed first.

    Derived on read, never stored, so a changed setting applies to every
    session at once: unused for `refresh_ttl`, or `session_max` after signing
    in, whichever comes first.

    Parameters
    ----------
    session : models.LoginSession
        The sign-in.

    Returns
    -------
    datetime.datetime
        The end, naive UTC.
    """
    settings = get_settings()
    return min(
        session.refreshed_at + settings.refresh_ttl,
        session.created_at + settings.session_max,
    )


def _issue(session: LoginSession, now: datetime) -> dict[str, Any]:
    """Mint the token pair for a sign-in's current generation.

    The refresh token ends with the session. The access token keeps its hour:
    every request reads the session row, so it is refused once the session
    ends either way.

    Parameters
    ----------
    session : models.LoginSession
        The sign-in, flushed so that it has an id.
    now : datetime.datetime
        The moment of issue, naive UTC.

    Returns
    -------
    dict
        ``access_token``, ``refresh_token``, ``token_type`` and ``expires_in``.
    """
    access_ends = now + get_settings().access_ttl
    return {
        "access_token": _mint(
            session.user_id, ACCESS_TOKEN_TYPE, now, access_ends, sid=session.id
        ),
        "refresh_token": _mint(
            session.user_id,
            REFRESH_TOKEN_TYPE,
            now,
            session_ends(session),
            sid=session.id,
            gen=session.generation,
        ),
        "token_type": "bearer",
        "expires_in": int((access_ends - now).total_seconds()),
    }


def start_session(db: Session, user: User, label: str | None) -> dict[str, Any]:
    """Record a sign-in and mint its first token pair.

    The account's expired sign-ins are deleted on the way: they are invisible
    everywhere already, and this is a write the account is making anyway.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session. Not committed here.
    user : models.User
        The account signing in.
    label : str or None
        What the device calls itself.

    Returns
    -------
    dict
        ``access_token``, ``refresh_token``, ``token_type`` and ``expires_in``.
    """
    settings = get_settings()
    now = utcnow()
    db.execute(
        delete(LoginSession).where(
            LoginSession.user_id == user.id,
            (LoginSession.refreshed_at <= now - settings.refresh_ttl)
            | (LoginSession.created_at <= now - settings.session_max),
        )
    )
    session = LoginSession(
        user_id=user.id, label=label, created_at=now, refreshed_at=now, generation=0
    )
    db.add(session)
    db.flush()
    return _issue(session, now)


def _live(db: Session, sid: object, subject: str, now: datetime) -> LoginSession | None:
    """Return the sign-in a token names, if it is the subject's and still live.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session.
    sid : object
        The token's ``sid`` claim, whatever it holds.
    subject : str
        The token's ``sub`` claim.
    now : datetime.datetime
        The moment of the check, naive UTC.

    Returns
    -------
    models.LoginSession or None
        The session, or None when the token names none, another account's, or
        one that has ended.
    """
    if not isinstance(sid, int):
        return None
    session = db.get(LoginSession, sid)
    if session is None or str(session.user_id) != subject:
        return None
    if now >= session_ends(session):
        return None
    return session


def authenticate(db: Session, token: str) -> LoginSession | None:
    """Resolve a bearer token to the live sign-in it belongs to.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session.
    token : str
        The access token presented.

    Returns
    -------
    models.LoginSession or None
        The session, or None when the token is invalid, names no live sign-in,
        or predates sign-ins being recorded.
    """
    try:
        claims = decode_token(token, ACCESS_TOKEN_TYPE)
    except TokenError:
        return None
    return _live(db, claims.get("sid"), claims["sub"], utcnow())


def refresh_session(db: Session, token: str) -> dict[str, Any] | None:
    """Rotate a sign-in's refresh token, or end the sign-in if it was copied.

    The current generation rotates: the session moves on to the next one and
    its idle clock restarts. The generation before it is answered again within
    `REFRESH_GRACE` of the rotation, with a pair for the current generation and
    nothing changed. Anything older is a copy in use, and the session is
    deleted, so that whoever holds any of its tokens is signed out.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session. Not committed here — including the deletion,
        which the caller has to commit even though it answers 401.
    token : str
        The refresh token presented.

    Returns
    -------
    dict or None
        The new pair, or None when the token is refused.
    """
    try:
        claims = decode_token(token, REFRESH_TOKEN_TYPE)
    except TokenError:
        return None
    now = utcnow()
    session = _live(db, claims.get("sid"), claims["sub"], now)
    if session is None:
        return None
    generation = claims.get("gen")
    if generation == session.generation:
        session.generation += 1
        session.refreshed_at = now
    elif not (
        generation == session.generation - 1
        and now - session.refreshed_at <= REFRESH_GRACE
    ):
        db.delete(session)
        return None
    return _issue(session, now)


def live_sessions(db: Session, user_id: int) -> list[LoginSession]:
    """Return an account's sign-ins that have not ended, latest refresh first.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session.
    user_id : int
        The account.

    Returns
    -------
    list of models.LoginSession
        The live sessions.
    """
    now = utcnow()
    rows = db.execute(
        select(LoginSession)
        .where(LoginSession.user_id == user_id)
        .order_by(LoginSession.refreshed_at.desc(), LoginSession.id.desc())
    ).scalars()
    return [row for row in rows if now < session_ends(row)]


def end_sessions(db: Session, user_id: int, keep: int | None = None) -> None:
    """Sign an account out everywhere, or everywhere but one device.

    Their push subscriptions go with them, by the foreign key.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session. Not committed here.
    user_id : int
        The account.
    keep : int or None, optional
        A session to leave alone: the one that asked, by default none.
    """
    statement = delete(LoginSession).where(LoginSession.user_id == user_id)
    if keep is not None:
        statement = statement.where(LoginSession.id != keep)
    db.execute(statement)


class LoginThrottle:
    """A per-username sliding-window failed-login counter.

    Kept in process memory rather than the database: the deployment this app
    documents runs a single process, so there is no cross-worker state to
    reconcile, and a restart clearing the counters is an accepted trade-off
    against carrying login-attempt bookkeeping as persisted data. Keyed on the
    username exactly as submitted, whether or not an account by that name
    exists, so the lockout itself never reveals which usernames are real.
    """

    def __init__(
        self,
        max_attempts: int,
        window: timedelta,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Build a throttle enforcing `max_attempts` failures per `window`.

        Parameters
        ----------
        max_attempts : int
            Failures allowed for one username within `window` before `check`
            raises.
        window : datetime.timedelta
            How long a failure counts against a username.
        clock : Callable[[], float], optional
            Source of the current time, by default `time.monotonic`.
            Overridable in tests to age failures out without sleeping.
        """
        self._max_attempts = max_attempts
        self._window_seconds = window.total_seconds()
        self._clock = clock
        self._lock = threading.Lock()
        self._attempts: dict[str, list[float]] = {}

    def _recent(self, username: str, now: float) -> list[float]:
        """Return `username`'s recorded failure times still inside the window."""
        cutoff = now - self._window_seconds
        return [t for t in self._attempts.get(username, []) if t > cutoff]

    def check(self, username: str) -> None:
        """Raise if `username` has too many recent failures to try again.

        Parameters
        ----------
        username : str
            The username as submitted, not necessarily a real account.

        Raises
        ------
        LoginLocked
            If `max_attempts` failures were recorded within `window`.
        """
        now = self._clock()
        with self._lock:
            recent = self._recent(username, now)
            if len(recent) >= self._max_attempts:
                # The oldest failure still counted is the one whose ageing out
                # lets the next attempt through.
                oldest = recent[-self._max_attempts]
                raise LoginLocked(username, oldest + self._window_seconds - now)

    def record_failure(self, username: str) -> None:
        """Record one failed login attempt for `username`."""
        now = self._clock()
        with self._lock:
            self._attempts[username] = [*self._recent(username, now), now]

    def clear(self, username: str) -> None:
        """Forget any recorded failures for `username`, after a success."""
        with self._lock:
            self._attempts.pop(username, None)


@lru_cache
def get_login_throttle() -> LoginThrottle:
    """Return the process-wide login throttle, built from settings.

    Returns
    -------
    LoginThrottle
        Cached for the lifetime of the process, the same way `get_settings`
        is, so every request shares one counter.
    """
    settings = get_settings()
    return LoginThrottle(
        max_attempts=settings.login_max_attempts,
        window=settings.login_lockout_window_delta,
    )


@lru_cache
def _cipher() -> Fernet:
    """Return the cipher protecting stored TOTP secrets.

    Returns
    -------
    cryptography.fernet.Fernet
        Built from `TOTP_ENCRYPTION_KEY`, cached for the process the same way
        the settings are.

    Raises
    ------
    RuntimeError
        If the key is unset or is not a valid Fernet key.
    """
    try:
        return Fernet(get_settings().totp_key.encode())
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            "TOTP_ENCRYPTION_KEY is not a valid Fernet key. Generate one with "
            "`python -c 'from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())'`."
        ) from exc


def new_totp_secret() -> str:
    """Generate a fresh base32 shared secret.

    Returns
    -------
    str
        A random secret, in the form an authenticator app expects.
    """
    return pyotp.random_base32()


def seal_totp_secret(secret: str) -> str:
    """Encrypt a shared secret for storage.

    Encrypted rather than hashed, unlike a password: verifying a code means
    computing the expected one, which needs the plaintext back.

    Parameters
    ----------
    secret : str
        The base32 secret.

    Returns
    -------
    str
        A Fernet token, safe to persist.
    """
    return _cipher().encrypt(secret.encode()).decode()


def open_totp_secret(sealed: str | None) -> str | None:
    """Recover a stored shared secret.

    Parameters
    ----------
    sealed : str or None
        The stored Fernet token, or None when enrolment never began.

    Returns
    -------
    str or None
        The base32 secret, or None when there is nothing stored or the stored
        value cannot be decrypted with the current key — which is what a
        rotated `TOTP_ENCRYPTION_KEY` looks like from here. Reported as "no
        second factor" rather than as a crash, so a rotated key locks nobody
        out of anything except their own enrolment.
    """
    if not sealed:
        return None
    try:
        return _cipher().decrypt(sealed.encode()).decode()
    except InvalidToken:
        return None


def totp_uri(secret: str, username: str) -> str:
    """Build the `otpauth://` URI an authenticator app scans.

    Parameters
    ----------
    secret : str
        The base32 shared secret.
    username : str
        The account name shown in the app.

    Returns
    -------
    str
        The provisioning URI.
    """
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=TOTP_ISSUER)


def verify_totp(secret: str, code: str, last_step: int | None) -> int | None:
    """Check a code, and report which time-step it belongs to.

    Parameters
    ----------
    secret : str
        The base32 shared secret.
    code : str
        The six digits submitted.
    last_step : int or None
        The highest step already spent on this account, or None when no code
        has been accepted yet.

    Returns
    -------
    int or None
        The step the code belongs to, which the caller must store; or None
        when the code is wrong, already spent, or from a step already passed.

    Notes
    -----
    A code stays valid for its whole 30-second step, so anyone who observes one
    can present it again inside that window. Refusing any step at or below the
    last one accepted makes each code strictly single-use — and refuses an
    *earlier* step too, which matters because the skew window means two
    different codes can be valid at the same moment.
    """
    totp = pyotp.TOTP(secret)
    now = int(time.time())
    for offset in range(-TOTP_SKEW_STEPS, TOTP_SKEW_STEPS + 1):
        at = now + offset * totp.interval
        step = at // totp.interval
        if last_step is not None and step <= last_step:
            continue
        if secrets.compare_digest(totp.at(at), code):
            return int(step)
    return None


def clear_totp(db: Session, user: User) -> None:
    """Strip a second factor from an account and sign its sessions out.

    Every field goes, not only the confirmation: leaving the secret behind
    would let a later `confirm` turn the same one back on without the person
    who owns the account ever scanning it again.

    Every sign-in ends with it, the one that asked included, on the theory that
    the reason a second factor is coming off might be that something is wrong.
    It also means an administrator quietly stripping somebody's second factor
    reaches them as an unexpected logout rather than as nothing at all.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session. Not committed here.
    user : models.User
        The account to clear.
    """
    user.totp_secret = None
    user.totp_confirmed_at = None
    user.totp_last_step = None
    end_sessions(db, user.id)
