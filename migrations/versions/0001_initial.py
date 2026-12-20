"""Initial SQLAlchemy schema."""
from alembic import op
import sqlalchemy as sa
revision = '0001_initial'
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('users', sa.Column('id', sa.String(36), primary_key=True), sa.Column('email', sa.String(320), nullable=False), sa.Column('password_hash', sa.String(255), nullable=False), sa.Column('role', sa.String(20), nullable=False), sa.Column('is_active', sa.Boolean(), nullable=False), sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))
    op.create_index('ix_users_email', 'users', ['email'], unique=True)
    op.create_table('api_workflows', sa.Column('id', sa.String(36), primary_key=True), sa.Column('name', sa.String(200), nullable=False), sa.Column('description', sa.Text(), nullable=False), sa.Column('status', sa.String(20), nullable=False), sa.Column('definition', sa.JSON(), nullable=False), sa.Column('version', sa.Integer(), nullable=False), sa.Column('owner_id', sa.String(36), sa.ForeignKey('users.id'), nullable=False), sa.Column('created_at', sa.DateTime(timezone=True), nullable=False), sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False))
    op.create_index('ix_api_workflows_owner_id', 'api_workflows', ['owner_id']); op.create_index('ix_api_workflows_status', 'api_workflows', ['status'])

def downgrade():
    op.drop_table('api_workflows')
    op.drop_index('ix_users_email', table_name='users')
    op.drop_table('users')
