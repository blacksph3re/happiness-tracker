from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from deps import AdminUser, DbSession
from models import Catalogue, User
from schemas import PasswordReset, UserCreate, UserOut, UserUpdate
from security import clear_totp, end_sessions, hash_password
from services import build_from_template, ensure_system_lists
from templates import CATALOGUE_TEMPLATES

router = APIRouter(prefix="/users", tags=["Users"])


def _get_user(db: DbSession, user_id: int) -> User:
    """Load a user or raise a 404.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session.
    user_id : int
        Identifier of the user to load.

    Returns
    -------
    User
        The requested user.

    Raises
    ------
    fastapi.HTTPException
        With status 404 when no such user exists.
    """
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    return user


def _check_catalogue(db: DbSession, catalogue_id: int | None, user_id: int) -> None:
    """Validate that a referenced catalogue exists and belongs to that account.

    Catalogues are owned now, so pointing somebody's default at another
    account's questions is not a thing an administrator may do either.

    Parameters
    ----------
    db : sqlalchemy.orm.Session
        Active database session.
    catalogue_id : int or None
        Catalogue to check. ``None`` is accepted and means "no default".
    user_id : int
        The account whose default this would become.

    Raises
    ------
    fastapi.HTTPException
        With status 404 when the catalogue does not exist or is not theirs.
    """
    if catalogue_id is None:
        return
    catalogue = db.get(Catalogue, catalogue_id)
    if catalogue is None or catalogue.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Catalogue not found"
        )


@router.get(
    "",
    response_model=list[UserOut],
    operation_id="listUsers",
    summary="List accounts",
    description="List every account. Requires the user-management permission.",
)
def list_users(admin: AdminUser, db: DbSession) -> list[User]:
    """List every account.

    Parameters
    ----------
    admin : User
        The authenticated administrator.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    list of User
        All users, ordered by name.
    """
    return list(db.execute(select(User).order_by(User.username)).scalars().all())


@router.post(
    "",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createUser",
    summary="Create an account",
    description="Create a new account with its permission flags.",
)
def create_user(payload: UserCreate, admin: AdminUser, db: DbSession) -> User:
    """Create a new account.

    Parameters
    ----------
    payload : UserCreate
        The account to create.
    admin : User
        The authenticated administrator.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    User
        The created user.

    Raises
    ------
    fastapi.HTTPException
        With status 409 when the username is taken, or 422 when the named
        starter set does not exist.
    """
    template = CATALOGUE_TEMPLATES.get(payload.template)
    if template is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"No starter set called {payload.template!r}",
        )
    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        is_admin=payload.is_admin,
    )
    db.add(user)
    try:
        # Flushed rather than committed: the catalogue below needs the account's
        # id to belong to, and a failure anywhere in the pair should leave
        # neither behind.
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Username already taken"
        ) from None

    catalogue = build_from_template(db, template, user.id)
    user.default_catalogue_id = catalogue.id
    # The inbox and the archive are real rows, so an account is built them here
    # beside its starter catalogue. `bootstrap` calls the same helper at every
    # startup, which is what gives an account created before todos existed its
    # two lists without a migration having to have reached it.
    ensure_system_lists(db, user.id)
    db.commit()
    db.refresh(user)
    return user


@router.put(
    "/{user_id}",
    response_model=UserOut,
    operation_id="updateUser",
    summary="Change an account",
    description=(
        "Change another account's permission flags or default catalogue. An "
        "administrator cannot remove their own user-management permission."
    ),
)
def update_user(
    user_id: int, payload: UserUpdate, admin: AdminUser, db: DbSession
) -> User:
    """Change another account's permission flags or default catalogue.

    Parameters
    ----------
    user_id : int
        The account to change.
    payload : UserUpdate
        Fields to apply. Omitted fields are left alone.
    admin : User
        The authenticated administrator.
    db : sqlalchemy.orm.Session
        Active database session.

    Returns
    -------
    User
        The updated user.

    Raises
    ------
    fastapi.HTTPException
        With status 404 when the user or referenced catalogue does not exist.
    """
    user = _get_user(db, user_id)
    if payload.is_admin is False and user.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot remove your own admin permission",
        )
    if payload.is_admin is not None:
        user.is_admin = payload.is_admin
    if payload.default_catalogue_id is not None:
        _check_catalogue(db, payload.default_catalogue_id, user.id)
        user.default_catalogue_id = payload.default_catalogue_id
    db.commit()
    db.refresh(user)
    return user


@router.put(
    "/{user_id}/password",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="resetUserPassword",
    summary="Reset an account password",
    description="Set another account's password without knowing the old one.",
)
def reset_password(
    user_id: int, payload: PasswordReset, admin: AdminUser, db: DbSession
) -> None:
    """Set another account's password without knowing the old one.

    Parameters
    ----------
    user_id : int
        The account whose password is replaced.
    payload : PasswordReset
        The replacement password.
    admin : User
        The authenticated administrator.
    db : sqlalchemy.orm.Session
        Active database session.

    Raises
    ------
    fastapi.HTTPException
        With status 404 when the user does not exist.
    """
    user = _get_user(db, user_id)
    user.password_hash = hash_password(payload.new_password)
    # A reset exists to lock someone out; leaving their sign-ins alive would not.
    end_sessions(db, user.id)
    db.commit()


@router.delete(
    "/{user_id}/totp",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="clearUserTotp",
    summary="Remove someone's second factor",
    description=(
        "Strip the second factor from an account that has lost the device "
        "holding it. There is no self-service recovery, so this is the whole "
        "of it - and it is the one path that bypasses the second factor, "
        "which is why it is gated on managing users. Signs the account out "
        "everywhere, so it cannot be done to somebody silently."
    ),
)
def clear_user_totp(user_id: int, admin: AdminUser, db: DbSession) -> None:
    """Remove another account's second factor.

    Parameters
    ----------
    user_id : int
        The account to clear.
    admin : User
        The authenticated administrator.
    db : sqlalchemy.orm.Session
        Active database session.

    Raises
    ------
    fastapi.HTTPException
        With status 404 when the user does not exist.
    """
    clear_totp(db, _get_user(db, user_id))
    db.commit()


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteUser",
    summary="Delete an account",
    description="Delete an account and every answer it recorded.",
)
def delete_user(user_id: int, admin: AdminUser, db: DbSession) -> None:
    """Delete an account and every answer it recorded.

    Parameters
    ----------
    user_id : int
        The account to delete.
    admin : User
        The authenticated administrator.
    db : sqlalchemy.orm.Session
        Active database session.

    Raises
    ------
    fastapi.HTTPException
        With status 404 when the user does not exist, or 409 when an
        administrator tries to delete their own account.
    """
    user = _get_user(db, user_id)
    if user.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot delete your own account",
        )
    db.delete(user)
    db.commit()
