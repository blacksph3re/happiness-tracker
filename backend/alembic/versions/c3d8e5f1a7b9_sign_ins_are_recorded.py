"""Sign-ins are recorded: one row per device, and ``token_version`` retires.

Revision ID: c3d8e5f1a7b9
Revises: 9e4b1d7c3a52
Create Date: 2026-12-18

Every token now names a ``login_sessions`` row, and a request is accepted only
while that row lives, so ending one sign-in is deleting one row. Ending all of
an account's sign-ins is deleting all of them, which is what
``users.token_version`` did by being bumped; it has no other use and is
dropped. Tokens issued before this carry no session, so every device signs in
once after the deploy.

``push_subscriptions.session_id`` ties a browser's notifications to the sign-in
that registered it, so ending that sign-in stops them. Existing subscriptions
read NULL until their browser re-registers on its next launch.

Both changes are **in place**: ``token_version`` carries no index or
constraint, and ``session_id`` is a nullable column with no default, which
SQLite adds with its foreign key when the DDL is written out (as
``pomodoros.todo_id`` was). ``users`` above all is what nearly every table
points at. ``tests/test_migrations.py`` measures both, and the rows. The
downgrade rebuilds ``push_subscriptions``, since SQLite will not drop a column
that a foreign key uses.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3d8e5f1a7b9"
down_revision: str | Sequence[str] | None = "9e4b1d7c3a52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create ``login_sessions``, link subscriptions to it, drop the version."""
    op.create_table(
        "login_sessions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("label", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("refreshed_at", sa.DateTime(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        # Ids are never reused: a token names its session by id.
        sqlite_autoincrement=True,
    )
    op.create_index("ix_login_sessions_user", "login_sessions", ["user_id"])
    # Hand-written, as for `pomodoros.todo_id`: `op.add_column` would add the
    # foreign key as a separate ALTER, which SQLite cannot do, and a batch would
    # rebuild the table to get it. SQLite's own ADD COLUMN takes the REFERENCES
    # clause directly, because a NULL default leaves no row to violate it.
    op.execute(
        "ALTER TABLE push_subscriptions ADD COLUMN session_id INTEGER"
        " REFERENCES login_sessions(id) ON DELETE CASCADE"
    )
    op.drop_column("users", "token_version")


def downgrade() -> None:
    """Restore the version (every account at 0) and drop the sign-ins."""
    op.add_column(
        "users",
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
    )
    with op.batch_alter_table("push_subscriptions") as batch:
        batch.drop_column("session_id")
    op.drop_index("ix_login_sessions_user", table_name="login_sessions")
    op.drop_table("login_sessions")
