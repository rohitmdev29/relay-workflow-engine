"""Adopt the workflow table from the previous FastAPI/SQLAlchemy preview release.

Earlier preview builds used `workflows` for API definitions. The current design
keeps API ownership metadata in `api_workflows` and engine snapshots in
`engine_workflows`. Preserve existing API workflow records by renaming the table.
"""
from alembic import op
from sqlalchemy import inspect
revision = '0003_legacy_workflow_table_rename'
down_revision = '0002_durable_engine'
branch_labels = None
depends_on = None

def upgrade():
    names = set(inspect(op.get_bind()).get_table_names())
    if 'api_workflows' not in names and 'workflows' in names:
        op.rename_table('workflows', 'api_workflows')

def downgrade():
    names = set(inspect(op.get_bind()).get_table_names())
    if 'workflows' not in names and 'api_workflows' in names:
        op.rename_table('api_workflows', 'workflows')
