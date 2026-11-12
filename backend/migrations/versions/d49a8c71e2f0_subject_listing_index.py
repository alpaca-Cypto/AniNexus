"""Index subject category, content visibility, and score ordering.

Revision ID: d49a8c71e2f0
Revises: 7f4a19c02c31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d49a8c71e2f0"
down_revision: str | None = "7f4a19c02c31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "ix_subject_source_type_nsfw_score"
MIXED_INDEX_NAME = "ix_subject_type_nsfw_score_popularity"
TITLE_INDEX_NAME = "ft_subject_title_ngram"
PLATFORM_INDEX_NAME = "ix_subject_type_nsfw_platform_source"
DATE_INDEX_NAME = "ix_subject_type_nsfw_date_score"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "is_nsfw" not in {column["name"] for column in inspector.get_columns("subjects")}:
        op.add_column(
            "subjects",
            sa.Column(
                "is_nsfw",
                sa.Boolean(),
                sa.Computed(
                    "CASE WHEN JSON_EXTRACT(metadata_json, '$.nsfw') = true "
                    "THEN 1 ELSE 0 END",
                    persisted=False,
                ),
                nullable=False,
            ),
        )
    if INDEX_NAME not in {index["name"] for index in inspector.get_indexes("subjects")}:
        op.create_index(
            INDEX_NAME,
            "subjects",
            [
                sa.column("source"),
                sa.column("subject_type"),
                sa.column("is_nsfw"),
                sa.column("score").desc(),
                sa.column("popularity"),
                sa.column("id"),
            ],
        )
    if MIXED_INDEX_NAME not in {index["name"] for index in inspector.get_indexes("subjects")}:
        op.create_index(
            MIXED_INDEX_NAME,
            "subjects",
            [
                sa.column("subject_type"),
                sa.column("is_nsfw"),
                sa.column("score").desc(),
                sa.column("popularity"),
                sa.column("id"),
            ],
        )
    if TITLE_INDEX_NAME not in {index["name"] for index in inspector.get_indexes("subjects")}:
        op.create_index(
            TITLE_INDEX_NAME,
            "subjects",
            ["name", "name_cn", "title_english", "title_japanese"],
            mysql_prefix="FULLTEXT",
            mysql_with_parser="ngram",
        )
    if PLATFORM_INDEX_NAME not in {index["name"] for index in inspector.get_indexes("subjects")}:
        op.create_index(
            PLATFORM_INDEX_NAME,
            "subjects",
            ["subject_type", "is_nsfw", "platform", "source"],
        )
    if DATE_INDEX_NAME not in {index["name"] for index in inspector.get_indexes("subjects")}:
        op.create_index(
            DATE_INDEX_NAME,
            "subjects",
            [
                sa.column("subject_type"),
                sa.column("is_nsfw"),
                sa.column("date").desc(),
                sa.column("score").desc(),
                sa.column("id"),
            ],
        )


def downgrade() -> None:
    op.drop_index(DATE_INDEX_NAME, table_name="subjects")
    op.drop_index(PLATFORM_INDEX_NAME, table_name="subjects")
    op.drop_index(TITLE_INDEX_NAME, table_name="subjects")
    op.drop_index(MIXED_INDEX_NAME, table_name="subjects")
    op.drop_index(INDEX_NAME, table_name="subjects")
    op.drop_column("subjects", "is_nsfw")
