from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from database import get_db
from models import LoginSession, User
from security import authenticate

_bearer = HTTPBearer(auto_error=False)

CREDENTIALS_ERROR = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)
"""The single response used for every authentication failure.

Deliberately uniform so that a caller cannot tell a missing token from an
expired one, or a valid user from an unknown one.
"""


def get_current_session(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> LoginSession:
    """Resolve the sign-in behind the request's bearer token.

    The session row is read on every request, so ending a sign-in — from the
    devices list, by a password change, by an admin — takes effect at that
    device's next request, even though the tokens themselves are stateless.

    Parameters
    ----------
    credentials : fastapi.security.HTTPAuthorizationCredentials or None
        Parsed ``Authorization`` header, if present.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    LoginSession
        The live sign-in the token belongs to.

    Raises
    ------
    fastapi.HTTPException
        With status 401 if the token is absent, malformed, expired, of the
        wrong type, or names a sign-in that has ended or was never recorded.
    """
    if credentials is None or not credentials.credentials:
        raise CREDENTIALS_ERROR
    session = authenticate(db, credentials.credentials)
    if session is None:
        raise CREDENTIALS_ERROR
    return session


def get_current_user(
    session: Annotated[LoginSession, Depends(get_current_session)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Resolve the user behind the request's bearer token.

    Parameters
    ----------
    session : LoginSession
        The live sign-in the token belongs to.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    User
        The authenticated user.

    Raises
    ------
    fastapi.HTTPException
        With status 401 if the account no longer exists.
    """
    user = db.get(User, session.user_id)
    if user is None:
        raise CREDENTIALS_ERROR
    return user


CurrentSession = Annotated[LoginSession, Depends(get_current_session)]
"""Dependency yielding the sign-in that made the request."""

CurrentUser = Annotated[User, Depends(get_current_user)]
"""Dependency yielding the authenticated user."""

DbSession = Annotated[Session, Depends(get_db)]
"""Dependency yielding a request-scoped database session."""


def require_admin(user: CurrentUser) -> User:
    """Require the user-management permission.

    Parameters
    ----------
    user : User
        The authenticated user.

    Returns
    -------
    User
        The same user, once the flag is confirmed.

    Raises
    ------
    fastapi.HTTPException
        With status 403 when the user does not hold `is_admin`.
    """
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Admin permission required"
        )
    return user


AdminUser = Annotated[User, Depends(require_admin)]
"""Dependency yielding the authenticated user, if they may manage users."""
