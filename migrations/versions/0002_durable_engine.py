"""Move the complete Relay executor schema under SQLAlchemy/Alembic ownership."""
from alembic import op
from app.core.database import Base
import app.models  # noqa: F401 - register all tables
revision = '0002_durable_engine'
down_revision = '0001_initial'
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    tables = [t for name, t in Base.metadata.tables.items() if name.startswith('engine_')]
    Base.metadata.create_all(bind=bind, tables=tables, checkfirst=True)

def downgrade():
    bind = op.get_bind()
    tables = [t for name, t in Base.metadata.tables.items() if name.startswith('engine_')]
    Base.metadata.drop_all(bind=bind, tables=list(reversed(tables)), checkfirst=True)
