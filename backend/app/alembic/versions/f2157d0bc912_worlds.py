"""Installable worlds, immutable versions and version-scoped documents."""
from alembic import op
import sqlalchemy as sa
from backend.app.db.types import UTCDateTime

revision = "f2157d0bc912"
down_revision = "e4b8a13d7720"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("worlds",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("manifest_id", sa.String(128), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("source_type", sa.String(16), nullable=False),
        sa.Column("repository_url", sa.String(512)),
        sa.Column("is_official", sa.Boolean(), nullable=False),
        sa.Column("active_version_id", sa.String(32)),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("source_type IN ('github', 'local')", name="ck_world_source"),
    )
    op.create_table("world_versions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("world_id", sa.String(32), sa.ForeignKey("worlds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.String(128), nullable=False),
        sa.Column("commit_sha", sa.String(40)),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("assets_path", sa.String(512), nullable=False),
        sa.Column("installed_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("world_id", "version", "commit_sha", name="uq_world_tag_commit"),
    )
    op.create_index("ix_world_version_world", "world_versions", ["world_id"])
    op.create_table("archive_documents",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("world_version_id", sa.String(32), sa.ForeignKey("world_versions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("entity_id", sa.String(128), nullable=False),
        sa.Column("path", sa.String(1024), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("frontmatter", sa.JSON(), nullable=False),
        sa.UniqueConstraint("world_version_id", "path", name="uq_archive_path"),
        sa.UniqueConstraint("world_version_id", "entity_id", name="uq_archive_entity"),
    )
    op.create_index("ix_archive_documents_world_version_id", "archive_documents", ["world_version_id"])
    with op.batch_alter_table("worlds") as batch:
        batch.create_foreign_key("fk_world_active_version", "world_versions", ["active_version_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_table("archive_documents")
    with op.batch_alter_table("worlds") as batch:
        batch.drop_constraint("fk_world_active_version", type_="foreignkey")
    op.drop_table("world_versions")
    op.drop_table("worlds")
