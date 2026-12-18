import json
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select

from config import get_settings
from deps import CurrentSession, CurrentUser, DbSession
from models import Catalogue, User
from schemas import (
    DefaultCatalogueChange,
    LoginRequest,
    LoginResult,
    LoginSessionOut,
    MeOut,
    PasswordChange,
    Preferences,
    RefreshRequest,
    TokenPair,
    TotpChallenge,
    TotpCode,
    TotpEnrolment,
    UserOut,
    Version,
)
from security import (
    TOTP_TOKEN_TTL,
    TOTP_TOKEN_TYPE,
    LoginLocked,
    LoginThrottle,
    TokenError,
    clear_totp,
    create_token,
    decode_token,
    end_sessions,
    get_login_throttle,
    hash_password,
    live_sessions,
    lockout_message,
    new_totp_secret,
    open_totp_secret,
    refresh_session,
    seal_totp_secret,
    start_session,
    totp_uri,
    verify_password,
    verify_totp,
)
from version import app_version

router = APIRouter()

APP_VERSION = app_version()
"""Version reported by the public version endpoint.

Read from `version.py`, which reads `pyproject.toml`: one declaration, so the
packaging metadata and what the app tells the world cannot disagree.
"""


def _budget_for(username: str) -> LoginThrottle:
    """Return the failure budget `username` spends, refusing if it is spent.

    One budget per username covers every check of a secret: the password at
    login and in the change form, and a code at login and when turning the
    second factor off. Together they allow no more guesses than any one alone,
    so a copied sign-in gains nothing by guessing from inside the account.

    Parameters
    ----------
    username : str
        The username as submitted, not necessarily a real account.

    Returns
    -------
    security.LoginThrottle
        The process-wide throttle, to record the outcome on.

    Raises
    ------
    fastapi.HTTPException
        With status 429 while `username` has failed too many times recently.
    """
    throttle = get_login_throttle()
    try:
        throttle.check(username)
    except LoginLocked as locked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=lockout_message(locked.retry_after),
        ) from None
    return throttle


@router.get(
    "/version",
    response_model=Version,
    operation_id="getVersion",
    summary="Get the application version",
    description="Report the running application version. Public.",
    tags=["Auth"],
)
def version() -> Version:
    """Report the running application version.

    Returns
    -------
    Version
        The version payload. Public, requiring no authentication.
    """
    return Version(version=APP_VERSION)


@router.post(
    "/login",
    response_model=LoginResult,
    operation_id="login",
    summary="Sign in",
    description=(
        "Exchange a username and password for tokens, or - when the account "
        "carries a second factor - for a short-lived token to present one "
        "with. Unknown usernames and wrong passwords are answered identically, "
        "and take the same time to answer. Too many failures for one username "
        "within the lockout window are refused with `429` until it passes."
    ),
    tags=["Auth"],
)
def login(payload: LoginRequest, db: DbSession) -> LoginResult:
    """Exchange a username and password for tokens, or for a challenge.

    Parameters
    ----------
    payload : LoginRequest
        Submitted credentials.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    LoginResult
        The tokens, or `totp_required` and a token to answer the challenge
        with.

    Raises
    ------
    fastapi.HTTPException
        With status 401 when the credentials do not match, or 429 when the
        submitted username has failed too many times recently. Unknown
        usernames and wrong passwords are answered identically, and the
        lockout is keyed on the submitted username regardless of whether an
        account exists, so neither response can be used to enumerate
        accounts.
    """
    throttle = _budget_for(payload.username)

    user = db.execute(
        select(User).where(User.username == payload.username)
    ).scalar_one_or_none()
    # Always hashes, even for a username that does not exist: skipping it
    # would answer a nonexistent username measurably faster than a wrong
    # password for a real one.
    valid = verify_password(payload.password, user.password_hash if user else None)
    if user is None or not valid:
        throttle.record_failure(payload.username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        )

    # Confirmed, not merely present. A secret written when somebody opened the
    # enrolment page and then closed the tab would otherwise lock them out of
    # their own account with a code they never scanned.
    if user.totp_confirmed_at is not None:
        # The failure budget is deliberately *not* cleared here: the login is
        # not finished, and clearing it would hand an attacker who has the
        # password a fresh allowance to guess codes with.
        return LoginResult(
            status="totp_required",
            totp_token=create_token(user.id, TOTP_TOKEN_TYPE, TOTP_TOKEN_TTL),
        )

    throttle.clear(payload.username)
    tokens = start_session(db, user, payload.device)
    db.commit()
    return LoginResult(status="complete", **tokens)


@router.post(
    "/login/totp",
    response_model=TokenPair,
    operation_id="loginTotp",
    summary="Present a second factor",
    description=(
        "Complete a login by presenting a code from the enrolled "
        "authenticator. Takes the short-lived token the password step handed "
        "out; an access token is refused here. Wrong codes count against the "
        "same per-username budget as wrong passwords."
    ),
    tags=["Auth"],
)
def login_totp(payload: TotpChallenge, db: DbSession) -> TokenPair:
    """Complete a login by presenting a code.

    Parameters
    ----------
    payload : TotpChallenge
        The token from the password step and the digits from the app.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    TokenPair
        The freshly minted tokens.

    Raises
    ------
    fastapi.HTTPException
        With status 401 when the token or the code is not good, or 429 when
        the account has failed too many times recently.
    """
    try:
        claims = decode_token(payload.totp_token, TOTP_TOKEN_TYPE)
    except TokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        ) from None

    user = db.get(User, int(claims["sub"]))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        )

    throttle = _budget_for(user.username)

    secret = open_totp_secret(user.totp_secret)
    step = (
        verify_totp(secret, payload.code, user.totp_last_step)
        if secret and user.totp_confirmed_at is not None
        else None
    )
    if step is None:
        # Into the same bucket as a wrong password, deliberately: five guesses
        # per fifteen minutes against a million is not an attack, and an
        # attacker holding the password gets no fresh allowance by reaching
        # this step.
        throttle.record_failure(user.username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        )

    user.totp_last_step = step
    tokens = start_session(db, user, payload.device)
    db.commit()
    throttle.clear(user.username)
    return TokenPair(**tokens)


@router.post(
    "/refresh",
    response_model=TokenPair,
    operation_id="refreshTokens",
    summary="Renew a sign-in",
    description=(
        "Exchange a refresh token for a new pair: a new access token and the "
        "refresh token that replaces the one presented. The one presented is "
        "answered again for a minute, for two tabs refreshing at once; after "
        "that, presenting it signs the device out everywhere it is held. Access "
        "tokens are rejected here, and refresh tokens as bearer credentials."
    ),
    tags=["Auth"],
)
def refresh(payload: RefreshRequest, db: DbSession) -> TokenPair:
    """Exchange a refresh token for a new pair.

    Parameters
    ----------
    payload : RefreshRequest
        The latest refresh token this device holds.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    TokenPair
        A new access token and the refresh token replacing the one presented.

    Raises
    ------
    fastapi.HTTPException
        With status 401 when the token is malformed, expired, an access token,
        names a sign-in that has ended, or is a replaced token presented after
        its minute — in which case its sign-in is ended too.
    """
    tokens = refresh_session(db, payload.refresh_token)
    # Committed either way: a refused token may have just ended its session.
    db.commit()
    if tokens is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token"
        )
    return TokenPair(**tokens)


@router.get(
    "/me",
    response_model=MeOut,
    operation_id="getCurrentUser",
    summary="Get my account",
    description=(
        "Return the signed-in account, without any password material, together "
        "with the password rules its own forms have to obey."
    ),
    tags=["Account"],
)
def read_me(user: CurrentUser) -> MeOut:
    """Return the authenticated user's own account and the password policy.

    The policy travels with the account so that a form can reject a too-short
    password before spending a round trip on it, without hardcoding a limit that
    the deployment is free to change.

    Parameters
    ----------
    user : User
        The authenticated user.

    Returns
    -------
    MeOut
        The account, serialised without password material, plus
        ``password_min_length``.
    """
    return MeOut(
        **UserOut.model_validate(user).model_dump(),
        password_min_length=get_settings().password_min_length,
        totp_enabled=user.totp_confirmed_at is not None,
        session_idle_seconds=int(get_settings().refresh_ttl.total_seconds()),
        session_lifetime_seconds=int(get_settings().session_max.total_seconds()),
    )


@router.put(
    "/me/password",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="changeMyPassword",
    summary="Change my password",
    description=(
        "Change the signed-in account's own password. Requires the current "
        "password, and is open to every user regardless of permission flags."
    ),
    tags=["Account"],
)
def change_own_password(
    payload: PasswordChange, user: CurrentUser, session: CurrentSession, db: DbSession
) -> None:
    """Change the authenticated user's own password.

    Open to every user regardless of their permission flags, and always
    requiring the current password — an administrator resetting someone else's
    password uses the user-management route instead.

    Parameters
    ----------
    payload : PasswordChange
        The current and replacement passwords.
    user : User
        The authenticated user.
    session : LoginSession
        The sign-in asking, which stays signed in.
    db : sqlalchemy.orm.Session
        Active database session.

    Raises
    ------
    fastapi.HTTPException
        With status 403 when `current_password` does not match.
    """
    throttle = _budget_for(user.username)
    if not verify_password(payload.current_password, user.password_hash):
        throttle.record_failure(user.username)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Current password is wrong"
        )
    user.password_hash = hash_password(payload.new_password)
    # Every other device signs in again with the new one, which is the point of
    # changing a leaked password. The one that changed it has just proved it.
    end_sessions(db, user.id, keep=session.id)
    db.commit()


@router.get(
    "/me/preferences",
    response_model=Preferences,
    operation_id="getMyPreferences",
    summary="Get my saved view state",
    description=(
        "Return the stored UI preferences document, or an empty object when "
        "nothing has been saved. The backend does not interpret its contents."
    ),
    tags=["Account"],
)
def read_preferences(user: CurrentUser) -> Preferences:
    """Return the authenticated user's stored UI state.

    Parameters
    ----------
    user : User
        The authenticated user.

    Returns
    -------
    Preferences
        The stored document, or an empty one when nothing has been saved. A
        document that fails to parse is treated as absent rather than raising,
        so a bad write can never lock the user out of their own settings.
    """
    if not user.preferences:
        return Preferences()
    try:
        return Preferences(**json.loads(user.preferences))
    except ValueError, TypeError:
        return Preferences()


@router.put(
    "/me/preferences",
    response_model=Preferences,
    operation_id="setMyPreferences",
    summary="Save my view state",
    description="Replace the stored UI preferences document.",
    tags=["Account"],
)
def write_preferences(
    payload: Preferences, user: CurrentUser, db: DbSession
) -> Preferences:
    """Replace the authenticated user's stored UI state.

    Open to every user regardless of their permission flags. The document is
    stored verbatim; the backend attaches no meaning to its contents.

    Parameters
    ----------
    payload : Preferences
        The document to store, replacing any previous one.
    user : User
        The authenticated user.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    Preferences
        The document as stored.
    """
    user.preferences = payload.model_dump_json()
    db.commit()
    return payload


@router.put(
    "/me/default-catalogue",
    response_model=UserOut,
    operation_id="setMyDefaultCatalogue",
    summary="Choose my catalogue",
    description="Pick which catalogue the signed-in account answers each day.",
    tags=["Account"],
)
def change_own_default_catalogue(
    payload: DefaultCatalogueChange, user: CurrentUser, db: DbSession
) -> User:
    """Choose which catalogue the authenticated user answers by default.

    Open to every user regardless of their permission flags.

    Parameters
    ----------
    payload : DefaultCatalogueChange
        The catalogue to switch to.
    user : User
        The authenticated user.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    User
        The updated user.

    Raises
    ------
    fastapi.HTTPException
        With status 404 when the catalogue does not exist or is not theirs.
    """
    catalogue = db.get(Catalogue, payload.catalogue_id)
    # Ownership, not merely existence: a catalogue belongs to somebody, and
    # answering out of another account's questions is not a thing to offer even
    # to the person asking for it.
    if catalogue is None or catalogue.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Catalogue not found"
        )
    user.default_catalogue_id = payload.catalogue_id
    db.commit()
    db.refresh(user)
    return user


@router.post(
    "/me/totp",
    response_model=TotpEnrolment,
    operation_id="beginTotpEnrolment",
    summary="Begin enrolling a second factor",
    description=(
        "Generate a shared secret and the URI an authenticator app scans. "
        "Nothing is demanded at login until the enrolment is confirmed, so "
        "abandoning this page cannot lock anybody out. Calling it again "
        "replaces an unconfirmed secret."
    ),
    tags=["Account"],
)
def begin_totp(user: CurrentUser, db: DbSession) -> TotpEnrolment:
    """Start enrolling a second factor for the signed-in account.

    Parameters
    ----------
    user : models.User
        The signed-in account.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    TotpEnrolment
        The secret and the provisioning URI.

    Raises
    ------
    fastapi.HTTPException
        With status 409 when a confirmed second factor is already in force.
        Replacing one without proving possession of the current device would
        make the whole thing a formality.
    """
    if user.totp_confirmed_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A second factor is already enrolled. Remove it first.",
        )

    secret = new_totp_secret()
    user.totp_secret = seal_totp_secret(secret)
    # Cleared with the secret: the spent steps belong to the old one, and a
    # high-water mark left over from it would refuse the first code of the new.
    user.totp_last_step = None
    db.commit()
    return TotpEnrolment(secret=secret, otpauth_uri=totp_uri(secret, user.username))


@router.post(
    "/me/totp/confirm",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="confirmTotpEnrolment",
    summary="Finish enrolling a second factor",
    description=(
        "Prove the authenticator holds the secret. Only after this is a code "
        "demanded at login."
    ),
    tags=["Account"],
)
def confirm_totp(payload: TotpCode, user: CurrentUser, db: DbSession) -> None:
    """Complete enrolment by proving a code.

    Parameters
    ----------
    payload : TotpCode
        The digits from the authenticator app.
    user : models.User
        The signed-in account.
    db : sqlalchemy.orm.Session
        Active database session.

    Raises
    ------
    fastapi.HTTPException
        With status 400 when enrolment has not begun or the code is wrong.
    """
    secret = open_totp_secret(user.totp_secret)
    step = verify_totp(secret, payload.code, user.totp_last_step) if secret else None
    if step is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="That code is not right. Check the clock on your phone.",
        )

    user.totp_last_step = step
    user.totp_confirmed_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()


@router.delete(
    "/me/totp",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="disableTotp",
    summary="Remove my second factor",
    description=(
        "Turn off the second factor, proving possession of the enrolled "
        "device first. Every session signs out, including this one."
    ),
    tags=["Account"],
)
def disable_totp(payload: TotpCode, user: CurrentUser, db: DbSession) -> None:
    """Remove the signed-in account's second factor.

    Parameters
    ----------
    payload : TotpCode
        A current code from the enrolled authenticator.
    user : models.User
        The signed-in account.
    db : sqlalchemy.orm.Session
        Active database session.

    Raises
    ------
    fastapi.HTTPException
        With status 400 when nothing is enrolled or the code is wrong.
    """
    secret = open_totp_secret(user.totp_secret)
    if user.totp_confirmed_at is None or secret is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No second factor is enrolled.",
        )
    throttle = _budget_for(user.username)
    if verify_totp(secret, payload.code, user.totp_last_step) is None:
        throttle.record_failure(user.username)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="That code is not right.",
        )

    clear_totp(db, user)
    db.commit()


@router.get(
    "/me/sessions",
    response_model=list[LoginSessionOut],
    operation_id="listMySessions",
    summary="List my signed-in devices",
    description=(
        "Every device signed in to this account and not yet expired: the one "
        "asking first, then by when each last renewed its tokens."
    ),
    tags=["Account"],
)
def list_my_sessions(
    user: CurrentUser, session: CurrentSession, db: DbSession
) -> list[LoginSessionOut]:
    """List the account's live sign-ins, this device first.

    Parameters
    ----------
    user : User
        The authenticated user.
    session : LoginSession
        The sign-in asking, marked `current`.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    list of LoginSessionOut
        The devices, this one first, then latest refresh first.
    """
    rows = live_sessions(db, user.id)
    rows.sort(key=lambda row: row.id != session.id)
    return [
        LoginSessionOut(
            id=row.id,
            label=row.label,
            created_at=row.created_at,
            refreshed_at=row.refreshed_at,
            current=row.id == session.id,
        )
        for row in rows
    ]


@router.delete(
    "/me/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="endMySession",
    summary="Sign a device out",
    description=(
        "End one of this account's sign-ins. The device is refused at its next "
        "request, and its notifications stop. Ending the asker's own is how "
        "signing out tells the server."
    ),
    tags=["Account"],
)
def end_my_session(session_id: int, user: CurrentUser, db: DbSession) -> Response:
    """End one of the account's sign-ins.

    Parameters
    ----------
    session_id : int
        The sign-in to end.
    user : User
        The authenticated user.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    fastapi.Response
        Empty, with status 204.

    Raises
    ------
    fastapi.HTTPException
        With status 404 when the session is unknown, has ended, or belongs to
        another account.
    """
    target = next(
        (row for row in live_sessions(db, user.id) if row.id == session_id), None
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    db.delete(target)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
