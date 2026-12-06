"""Keep the world directory on the local user profile."""
from alembic import op
import sqlalchemy as sa

revision = "a6c2d10e9f31"
down_revision = "f2157d0bc912"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("world_storage_path", sa.String(2048), nullable=True))


def downgrade():
    with op.batch_alter_table("users") as batch:
        batch.drop_column("world_storage_path")
