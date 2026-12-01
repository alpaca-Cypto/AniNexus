"""Persist assistant threads and index completed turns.

Revision ID: 16e81ce71eac
Revises: d49a8c71e2f0
"""

import sqlalchemy as sa
from alembic import op

revision = "16e81ce71eac"
down_revision = "d49a8c71e2f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    tables = set(sa.inspect(connection).get_table_names())
    sql_id = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    if "chat_threads" not in tables:
        op.create_table(
            "chat_threads",
            sa.Column("user_id", sa.BigInteger(), primary_key=True),
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("title", sa.String(100)),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
    if "chat_turn_index" not in tables:
        op.create_table(
            "chat_turn_index",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("user_id", sa.BigInteger(), nullable=False),
            sa.Column("thread_id", sa.String(64), nullable=False),
            sa.Column("user_message_id", sql_id, nullable=False, unique=True),
            sa.Column("assistant_message_id", sql_id, nullable=False, unique=True),
            sa.Column("vector", sa.JSON(none_as_null=True)),
            sa.Column("details", sa.JSON()),
        )
        op.create_index("ix_chat_turn_owner_thread", "chat_turn_index", ["user_id", "thread_id"])
    connection.execute(sa.text(
        "INSERT INTO chat_threads (user_id, id, updated_at) "
        "SELECT m.user_id, m.thread_id, MAX(m.created_at) FROM chat_messages m "
        "WHERE NOT EXISTS (SELECT 1 FROM chat_threads t "
        "WHERE t.user_id = m.user_id AND t.id = m.thread_id) "
        "GROUP BY m.user_id, m.thread_id"
    ))


def downgrade() -> None:
    op.drop_table("chat_turn_index")
    op.drop_table("chat_threads")
