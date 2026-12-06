"""Installed lore packages. Document identity is scoped to an installed version."""
from uuid import uuid4
from sqlalchemy import Column, String, Text, ForeignKey, JSON, UniqueConstraint, CheckConstraint, Index, Boolean
from backend.app.db.base import Base
from backend.app.db.types import UTCDateTime
from backend.app.utils.time import utc_now


def identifier():
    return uuid4().hex


class World(Base):
    __tablename__ = "worlds"
    __table_args__ = (CheckConstraint("source_type IN ('github', 'local')", name="ck_world_source"),)

    id = Column(String(32), primary_key=True, default=identifier)
    manifest_id = Column(String(128), nullable=False)
    title = Column(String(256), nullable=False)
    source_type = Column(String(16), nullable=False)
    repository_url = Column(String(512), nullable=True)
    is_official = Column(Boolean, nullable=False, default=False)
    active_version_id = Column(String(32), ForeignKey("world_versions.id", ondelete="SET NULL",
                                                      use_alter=True, name="fk_world_active_version"), nullable=True)
    created_at = Column(UTCDateTime(), nullable=False, default=utc_now)


class WorldVersion(Base):
    __tablename__ = "world_versions"
    __table_args__ = (
        UniqueConstraint("world_id", "version", "commit_sha", name="uq_world_tag_commit"),
        Index("ix_world_version_world", "world_id"),
    )

    id = Column(String(32), primary_key=True, default=identifier)
    world_id = Column(String(32), ForeignKey("worlds.id", ondelete="CASCADE"), nullable=False)
    version = Column(String(128), nullable=False)
    commit_sha = Column(String(40), nullable=True)
    checksum = Column(String(64), nullable=False)
    manifest = Column(JSON, nullable=False)
    assets_path = Column(String(512), nullable=False)
    installed_at = Column(UTCDateTime(), nullable=False, default=utc_now)


class ArchiveDocument(Base):
    __tablename__ = "archive_documents"
    __table_args__ = (
        UniqueConstraint("world_version_id", "path", name="uq_archive_path"),
        UniqueConstraint("world_version_id", "entity_id", name="uq_archive_entity"),
    )

    id = Column(String(32), primary_key=True, default=identifier)
    world_version_id = Column(String(32), ForeignKey("world_versions.id", ondelete="CASCADE"), nullable=False, index=True)
    entity_id = Column(String(128), nullable=False)
    path = Column(String(1024), nullable=False)
    title = Column(String(256), nullable=False)
    content = Column(Text, nullable=False)
    frontmatter = Column(JSON, nullable=False)
