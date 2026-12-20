from datetime import datetime, timezone
import hmac, secrets
from fastapi import APIRouter, Depends, HTTPException, Header
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.database import get_db
from app.core.security import current_user, require_role, verify_password, create_access_token, hash_password
from app.models import User, Workflow
from app.schemas.api import UserCreate, Token, WorkflowCreate, WorkflowOut, ApprovalDecision
from relay.sqlalchemy_db import Database as EngineDatabase
from relay import store as engine_store, queue as engine_queue, definition as engine_definition
from relay.engine import runs as engine_runs

router = APIRouter(prefix='/api/v1')

@router.post('/auth/bootstrap', response_model=Token)
def bootstrap_admin(payload: UserCreate, setup_key: str = Header(default='', alias='X-Setup-Key'), db: Session = Depends(get_db)):
    if not settings.bootstrap_admin_key or not hmac.compare_digest(setup_key, settings.bootstrap_admin_key):
        raise HTTPException(403, 'Bootstrap is disabled or setup key is invalid')
    if db.scalar(select(User.id).limit(1)):
        raise HTTPException(409, 'An account already exists; bootstrap is closed')
    user = User(email=payload.email.lower(), password_hash=hash_password(payload.password), role='admin')
    db.add(user); db.commit(); db.refresh(user)
    return Token(access_token=create_access_token(user))

@router.post('/auth/token', response_model=Token)
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == form.username.lower()))
    if not user or not user.is_active or not verify_password(form.password, user.password_hash):
        raise HTTPException(401, 'Incorrect email or password')
    return Token(access_token=create_access_token(user))

@router.post('/users', status_code=201)
def create_user(payload: UserCreate, db: Session = Depends(get_db), admin: User = Depends(require_role('admin'))):
    if db.scalar(select(User).where(User.email == payload.email.lower())):
        raise HTTPException(409, 'Email already registered')
    user = User(email=payload.email.lower(), password_hash=hash_password(payload.password), role=payload.role)
    db.add(user); db.commit(); db.refresh(user)
    return {'id': user.id, 'email': user.email, 'role': user.role}

@router.get('/users/me')
def me(user: User = Depends(current_user)):
    return {'id': user.id, 'email': user.email, 'role': user.role}

@router.post('/workflows', response_model=WorkflowOut, status_code=201)
def create_workflow(payload: WorkflowCreate, db: Session = Depends(get_db), user: User = Depends(require_role('editor'))):
    normalized, problems = engine_definition.normalize(payload.definition)
    report = engine_definition.validate(payload.definition)
    if report['errors']:
        raise HTTPException(422, detail={'code': 'VALIDATION_FAILED', 'errors': report['errors']})
    wf = Workflow(name=payload.name, description=payload.description, definition=normalized, owner_id=user.id)
    db.add(wf); db.commit(); db.refresh(wf)
    engine_db = EngineDatabase(settings.database_url)
    try:
        with engine_db.tx() as conn:
            engine_store.insert_workflow(conn, id=wf.id, name=wf.name, description=wf.description,
                                         definition=wf.definition, webhook_secret=secrets.token_urlsafe(32))
            engine_store.update_workflow(conn, wf.id, version=wf.version)
    except Exception:
        db.delete(wf); db.commit()
        raise
    return wf

@router.post('/workflows/{workflow_id}/publish')
def publish_workflow(workflow_id: str, db: Session = Depends(get_db), user: User = Depends(require_role('editor'))):
    wf = db.get(Workflow, workflow_id)
    if not wf or (user.role != 'admin' and wf.owner_id != user.id): raise HTTPException(404, 'Workflow not found')
    report = engine_definition.validate(wf.definition)
    if report['errors']:
        raise HTTPException(422, detail={'code': 'VALIDATION_FAILED', 'errors': report['errors'], 'warnings': report['warnings']})
    wf.status = 'published'; wf.version += 1; db.commit()
    engine_db = EngineDatabase(settings.database_url)
    with engine_db.tx() as conn:
        engine_store.update_workflow(conn, wf.id, status='published', version=wf.version)
    return {'id': wf.id, 'status': wf.status, 'version': wf.version}

@router.post('/workflows/{workflow_id}/webhook-secret/rotate')
def rotate_webhook_secret(workflow_id: str, db: Session = Depends(get_db), user: User = Depends(require_role('editor'))):
    wf = db.get(Workflow, workflow_id)
    if not wf or (user.role != 'admin' and wf.owner_id != user.id):
        raise HTTPException(404, 'Workflow not found')
    secret = secrets.token_urlsafe(40)
    engine_db = EngineDatabase(settings.database_url)
    with engine_db.tx() as conn:
        engine_store.update_workflow(conn, workflow_id, webhook_secret=secret)
    return {'workflow_id': workflow_id, 'webhook_secret': secret, 'warning': 'Store this secret now; it is not returned by workflow read endpoints.'}

@router.get('/workflows', response_model=list[WorkflowOut])
def list_workflows(db: Session = Depends(get_db), user: User = Depends(current_user)):
    stmt = select(Workflow).order_by(Workflow.created_at.desc())
    if user.role != 'admin': stmt = stmt.where(Workflow.owner_id == user.id)
    return list(db.scalars(stmt.limit(100)))

@router.get('/workflows/{workflow_id}', response_model=WorkflowOut)
def get_workflow(workflow_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    wf = db.get(Workflow, workflow_id)
    if not wf or (user.role != 'admin' and wf.owner_id != user.id): raise HTTPException(404, 'Workflow not found')
    return wf

@router.post('/workflows/{workflow_id}/runs', status_code=202)
def enqueue_run(workflow_id: str, input_data: dict, idempotency_key: str | None = Header(default=None, alias='Idempotency-Key'), db: Session = Depends(get_db), user: User = Depends(require_role('operator'))):
    wf = db.get(Workflow, workflow_id)
    if not wf or (user.role != 'admin' and wf.owner_id != user.id): raise HTTPException(404, 'Workflow not found')
    if wf.status != 'published': raise HTTPException(409, 'Workflow must be published before running')
    engine_db = EngineDatabase(settings.database_url)
    from relay.config import Settings as RelaySettings
    relay_settings = RelaySettings.from_env()
    snapshot = dict(wf.definition)
    limits = dict(snapshot.get('limits') or {})
    limits['max_steps'] = max(1, min(int(limits.get('max_steps', relay_settings.default_max_steps)), relay_settings.hard_max_steps))
    snapshot['limits'] = limits
    idem = idempotency_key.strip() if idempotency_key else None
    if idem and (len(idem) > 255 or any(ord(ch) < 32 for ch in idem)):
        raise HTTPException(422, 'Invalid Idempotency-Key')
    with engine_db.tx() as conn:
        existing = engine_store.find_run_by_idempotency(conn, wf.id, idem) if idem else None
        if existing:
            return {'id': existing['id'], 'status': existing['status'], 'workflow_id': wf.id, 'deduplicated': True}
        run = engine_store.insert_run(conn, workflow_id=wf.id, trigger_type='manual',
                                      trigger={'type': 'manual', 'body': input_data, 'headers': {}}, snapshot=snapshot, idempotency_key=idem)
        engine_queue.enqueue(conn, run['id'])
    return {'id': run['id'], 'status': run['status'], 'workflow_id': wf.id}

@router.get('/runs/{run_id}')
def get_run(run_id: str, user: User = Depends(current_user)):
    engine_db = EngineDatabase(settings.database_url)
    conn = engine_db.conn()
    run = engine_store.get_run(conn, run_id)
    if not run:
        raise HTTPException(404, 'Run not found')
    run['steps'] = engine_store.list_steps(conn, run_id)
    run['approvals'] = engine_store.list_approvals(conn, run_id=run_id)
    # Enforce workflow ownership before exposing trigger payloads and execution traces.
    from app.core.database import SessionLocal
    with SessionLocal() as session:
        wf = session.get(Workflow, run['workflow_id'])
        if not wf or (user.role != 'admin' and wf.owner_id != user.id):
            raise HTTPException(404, 'Run not found')
    return run

@router.get('/workflows/{workflow_id}/runs')
def list_workflow_runs(workflow_id: str, limit: int = 50, db: Session = Depends(get_db), user: User = Depends(current_user)):
    wf = db.get(Workflow, workflow_id)
    if not wf or (user.role != 'admin' and wf.owner_id != user.id):
        raise HTTPException(404, 'Workflow not found')
    engine_db = EngineDatabase(settings.database_url)
    return engine_store.list_runs(engine_db.conn(), workflow_id=workflow_id, limit=max(1, min(limit, 100)))

@router.post('/runs/{run_id}/cancel')
def cancel_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(require_role('operator'))):
    engine_db = EngineDatabase(settings.database_url)
    run = engine_store.get_run(engine_db.conn(), run_id)
    if not run:
        raise HTTPException(404, 'Run not found')
    wf = db.get(Workflow, run['workflow_id'])
    if not wf or (user.role != 'admin' and wf.owner_id != user.id):
        raise HTTPException(404, 'Run not found')
    try:
        return engine_runs.cancel_run(engine_db, run_id)
    except Exception as exc:
        from relay.errors import NotFound
        if isinstance(exc, NotFound): raise HTTPException(404, str(exc))
        raise

@router.post('/hooks/{workflow_id}', status_code=202)
def webhook_trigger(workflow_id: str, payload: dict,
                    secret: str = Header(default='', alias='X-Relay-Secret'),
                    idempotency_key: str | None = Header(default=None, alias='Idempotency-Key')):
    engine_db = EngineDatabase(settings.database_url)
    workflow = engine_store.get_workflow(engine_db.conn(), workflow_id)
    if not workflow or workflow['status'] != 'published':
        raise HTTPException(404, 'Workflow not found')
    expected = workflow.get('webhook_secret') or ''
    if not expected or not hmac.compare_digest(secret, expected):
        raise HTTPException(401, 'Invalid webhook secret')
    if idempotency_key and (len(idempotency_key) > 255 or any(ord(ch) < 32 for ch in idempotency_key)):
        raise HTTPException(422, 'Invalid Idempotency-Key')
    from relay.config import Settings as RelaySettings
    run, created = engine_runs.start_run(engine_db, RelaySettings.from_env(), workflow,
        trigger_type='webhook', body=payload, headers={}, idempotency_key=idempotency_key)
    return {'run_id': run['id'], 'status': run['status'], 'deduplicated': not created}

@router.get('/approvals')
def list_approvals(run_id: str | None = None, status: str | None = None,
                   user: User = Depends(current_user)):
    engine_db = EngineDatabase(settings.database_url)
    rows = engine_store.list_approvals(engine_db.conn(), status=status, run_id=run_id)
    from app.core.database import SessionLocal
    visible = []
    with SessionLocal() as session:
        for row in rows:
            run = engine_store.get_run(engine_db.conn(), row['run_id'])
            wf = session.get(Workflow, run['workflow_id']) if run else None
            if wf and (user.role == 'admin' or wf.owner_id == user.id):
                visible.append(row)
    return visible

@router.post('/approvals/{approval_id}/decision')
def decide_approval(approval_id: str, payload: ApprovalDecision,
                    db: Session = Depends(get_db), user: User = Depends(require_role('admin'))):
    engine_db = EngineDatabase(settings.database_url)
    approval = engine_store.get_approval(engine_db.conn(), approval_id)
    if not approval:
        raise HTTPException(404, 'Approval not found')
    expected = approval.get('action_fingerprint')
    if expected and (not payload.action_fingerprint or not hmac.compare_digest(expected, payload.action_fingerprint)):
        raise HTTPException(409, 'Approval fingerprint does not match the exact authorized action')
    if not expected and payload.action_fingerprint is not None:
        raise HTTPException(409, 'This approval is not bound to a sensitive action fingerprint')
    from relay.engine import runs as run_service
    try:
        result = run_service.decide_approval(engine_db, approval_id,
            'approve' if payload.decision == 'approved' else 'reject', user.email, payload.comment)
    except Exception as exc:
        from relay.errors import Conflict, NotFound
        if isinstance(exc, NotFound): raise HTTPException(404, str(exc))
        if isinstance(exc, Conflict): raise HTTPException(409, str(exc))
        raise
    return result
