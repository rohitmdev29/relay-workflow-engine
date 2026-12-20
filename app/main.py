from fastapi import FastAPI
from fastapi.responses import FileResponse
from pathlib import Path
from fastapi.middleware.cors import CORSMiddleware
from app.api.routes import router
from app.core.config import settings
import app.models  # register metadata

if settings.environment.lower() == 'production':
    if len(settings.jwt_secret) < 32 or settings.jwt_secret.startswith(('CHANGE-ME', 'replace-')):
        raise RuntimeError('Set a strong JWT_SECRET (at least 32 characters) in production')
    if not settings.bootstrap_admin_key or settings.bootstrap_admin_key.startswith('replace-'):
        raise RuntimeError('Set BOOTSTRAP_ADMIN_KEY before production startup')

app = FastAPI(title=settings.app_name, version='3.0.0', description='Durable workflow orchestration API')
origins = [x.strip() for x in settings.cors_origins.split(',') if x.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True, allow_methods=['GET','POST','PUT','PATCH','DELETE'], allow_headers=['Authorization','Content-Type','X-Setup-Key','X-Relay-Secret','Idempotency-Key'])
app.include_router(router)

@app.get('/console', include_in_schema=False)
def console():
    return FileResponse(Path(__file__).parent / 'static' / 'console.html')

@app.get('/health')
def health(): return {'status': 'ok', 'service': 'relay-fastapi'}

# Schema is managed exclusively by Alembic; do not use create_all in the app.
