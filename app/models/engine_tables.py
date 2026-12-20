"""SQLAlchemy Core schema for the durable Relay execution engine.

The engine tables are prefixed to keep API identity/authorization records separate
from the historical SQLite schema while both share one SQLAlchemy-managed database.
"""
from sqlalchemy import (MetaData, Table, Column, String, Text, Integer, Float,
                        ForeignKey, UniqueConstraint, Index, text as sqltext)
from app.core.database import Base

m = Base.metadata

def table(name, *cols, **kw):
    return Table('engine_' + name, m, *cols, **kw)

workflows = table('workflows',
    Column('id', String(80), primary_key=True), Column('name', String(200), nullable=False),
    Column('description', Text, nullable=False, default=''), Column('status', String(20), nullable=False),
    Column('definition', Text, nullable=False), Column('webhook_secret', String(128), nullable=False),
    Column('version', Integer, nullable=False, default=0, server_default=sqltext('0')), Column('created_at', String(40), nullable=False),
    Column('updated_at', String(40), nullable=False), Column('published_at', String(40)))
runs = table('runs',
    Column('id', String(80), primary_key=True), Column('workflow_id', String(80), ForeignKey('engine_workflows.id'), nullable=False),
    Column('status', String(30), nullable=False), Column('trigger_type', String(40), nullable=False),
    Column('trigger', Text, nullable=False), Column('snapshot', Text, nullable=False), Column('idempotency_key', String(255)),
    Column('current_node', String(200)), Column('step_count', Integer, nullable=False, default=0, server_default=sqltext('0')),
    Column('error', Text), Column('error_code', String(80)), Column('cancel_requested', Integer, nullable=False, default=0, server_default=sqltext('0')),
    Column('created_at', String(40), nullable=False), Column('started_at', String(40)), Column('finished_at', String(40)))
steps = table('steps',
    Column('id', String(80), primary_key=True), Column('run_id', String(80), ForeignKey('engine_runs.id'), nullable=False),
    Column('seq', Integer, nullable=False), Column('node_id', String(200), nullable=False), Column('node_type', String(80), nullable=False),
    Column('status', String(30), nullable=False), Column('attempts', Integer, nullable=False, default=0, server_default=sqltext('0')),
    Column('resolved_input', Text), Column('output', Text), Column('error', Text), Column('error_code', String(80)),
    Column('next_node', String(200)), Column('wake_at', Float), Column('wake_reason', String(30)), Column('idempotency_key', String(255)),
    Column('prompt_tokens', Integer, nullable=False, default=0, server_default=sqltext('0')), Column('completion_tokens', Integer, nullable=False, default=0, server_default=sqltext('0')),
    Column('attempt_log', Text, nullable=False, default='[]', server_default=sqltext("'[]'")), Column('flags', Text, nullable=False, default='[]', server_default=sqltext("'[]'")),
    Column('started_at', String(40)), Column('finished_at', String(40)), Column('duration_ms', Integer),
    UniqueConstraint('run_id','seq', name='uq_engine_steps_run_seq'))
approvals = table('approvals',
    Column('id', String(80), primary_key=True), Column('run_id', String(80), ForeignKey('engine_runs.id'), nullable=False),
    Column('step_id', String(80), ForeignKey('engine_steps.id'), nullable=False, unique=True), Column('node_id', String(200), nullable=False),
    Column('status', String(30), nullable=False), Column('title', Text), Column('context', Text),
    Column('requested_at', String(40), nullable=False), Column('decided_at', String(40)), Column('decided_by', String(200)),
    Column('comment', Text), Column('action_fingerprint', String(64)),
    Column('consumed_by_step_id', String(80), ForeignKey('engine_steps.id')), Column('consumed_at', String(40)))
jobs = table('jobs',
    Column('id', String(80), primary_key=True), Column('run_id', String(80), ForeignKey('engine_runs.id'), nullable=False),
    Column('status', String(20), nullable=False), Column('available_at', Float, nullable=False), Column('lease_token', String(64)),
    Column('lease_expires_at', Float), Column('leased_by', String(200)), Column('recoveries', Integer, nullable=False, default=0, server_default=sqltext('0')),
    Column('created_at', Float, nullable=False), Column('updated_at', Float, nullable=False))
Index('ix_engine_runs_workflow_created', runs.c.workflow_id, runs.c.created_at)
Index('ix_engine_jobs_claim', jobs.c.status, jobs.c.available_at)
Index('ix_engine_approvals_status', approvals.c.status, approvals.c.requested_at)
Index('ux_engine_runs_idem', runs.c.workflow_id, runs.c.idempotency_key, unique=True, sqlite_where=runs.c.idempotency_key.is_not(None), postgresql_where=runs.c.idempotency_key.is_not(None))
Index('ux_engine_jobs_active', jobs.c.run_id, unique=True, sqlite_where=jobs.c.status.in_(['queued','leased']), postgresql_where=jobs.c.status.in_(['queued','leased']))
