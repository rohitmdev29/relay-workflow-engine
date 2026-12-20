from pathlib import Path
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from app.core.config import settings

class Base(DeclarativeBase):
    pass

db_url = make_url(settings.database_url)
if db_url.get_backend_name() == 'sqlite' and db_url.database not in (None, ':memory:'):
    Path(db_url.database).parent.mkdir(parents=True, exist_ok=True)
connect_args = {'check_same_thread': False, 'timeout': 30} if db_url.get_backend_name() == 'sqlite' else {}
engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args=connect_args)

if engine.dialect.name == 'sqlite':
    @event.listens_for(engine, 'connect')
    def _sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.execute('PRAGMA busy_timeout=30000')
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA synchronous=NORMAL')
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
