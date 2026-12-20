"""SQLAlchemy-aware backup/restore and durable-run retention operations.

SQLite uses its online backup API. PostgreSQL uses pg_dump/pg_restore (must be on PATH).
"""
from __future__ import annotations
import argparse, os, shutil, sqlite3, subprocess
from pathlib import Path
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, delete
from sqlalchemy.engine import make_url
from app.core.config import settings
from app.core.database import engine
from app.models import engine_tables as t

TERMINAL = ('succeeded', 'failed', 'cancelled')

def backup_database(destination: str) -> None:
    path = Path(destination); path.parent.mkdir(parents=True, exist_ok=True)
    url = make_url(settings.database_url)
    if url.get_backend_name() == 'sqlite':
        source = url.database or ':memory:'
        if source == ':memory:':
            raise RuntimeError('Cannot back up an in-memory SQLite database')
        tmp = str(path) + '.tmp'
        if os.path.exists(tmp): os.remove(tmp)
        src = sqlite3.connect(source, timeout=30)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            check = dst.execute('PRAGMA integrity_check').fetchone()[0]
            if check != 'ok': raise RuntimeError(f'Backup integrity check failed: {check}')
            dst.commit()
        finally:
            dst.close(); src.close()
        os.replace(tmp, path)
        return
    if url.get_backend_name() == 'postgresql':
        if not shutil.which('pg_dump'):
            raise RuntimeError('pg_dump is required and must be available on PATH')
        subprocess.run(['pg_dump', '--format=custom', '--file', str(path), settings.database_url], check=True)
        return
    raise RuntimeError(f'Unsupported database backend: {url.get_backend_name()}')

def restore_database(source: str, target_url: str) -> None:
    src = Path(source)
    if not src.is_file(): raise FileNotFoundError(source)
    target = make_url(target_url)
    if target.get_backend_name() == 'sqlite':
        destination = target.database
        if not destination or destination == ':memory:': raise RuntimeError('Restore requires a file-backed SQLite target')
        if os.path.abspath(source) == os.path.abspath(destination): raise ValueError('Restore target must differ from backup source')
        check = sqlite3.connect(source, timeout=30)
        try:
            integrity = check.execute('PRAGMA integrity_check').fetchone()[0]
            if integrity != 'ok': raise RuntimeError(f'Backup integrity check failed: {integrity}')
            Path(destination).parent.mkdir(parents=True, exist_ok=True)
            tmp = destination + '.restore.tmp'
            if os.path.exists(tmp): os.remove(tmp)
            dst = sqlite3.connect(tmp)
            try: check.backup(dst)
            finally: dst.close()
            os.replace(tmp, destination)
        finally: check.close()
        return
    if target.get_backend_name() == 'postgresql':
        if not shutil.which('pg_restore'): raise RuntimeError('pg_restore is required and must be available on PATH')
        subprocess.run(['pg_restore', '--clean', '--if-exists', '--no-owner', '--dbname', target_url, source], check=True)
        return
    raise RuntimeError(f'Unsupported database backend: {target.get_backend_name()}')

def prune_terminal_runs(days: int) -> int:
    if days < 1: raise ValueError('retention days must be at least 1')
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    with engine.begin() as conn:
        ids = list(conn.execute(select(t.runs.c.id).where(t.runs.c.status.in_(TERMINAL),
                                                         t.runs.c.finished_at.is_not(None),
                                                         t.runs.c.finished_at < cutoff)).scalars())
        if not ids: return 0
        conn.execute(delete(t.jobs).where(t.jobs.c.run_id.in_(ids)))
        conn.execute(delete(t.approvals).where(t.approvals.c.run_id.in_(ids)))
        conn.execute(delete(t.steps).where(t.steps.c.run_id.in_(ids)))
        conn.execute(delete(t.runs).where(t.runs.c.id.in_(ids)))
        return len(ids)

def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m app.maintenance')
    sub = parser.add_subparsers(dest='command', required=True)
    b = sub.add_parser('backup'); b.add_argument('destination')
    r = sub.add_parser('restore'); r.add_argument('source'); r.add_argument('--target-url', required=True)
    p = sub.add_parser('prune'); p.add_argument('--days', type=int, default=90)
    args = parser.parse_args(argv)
    if args.command == 'backup': backup_database(args.destination); print(f'Backup written: {args.destination}')
    elif args.command == 'restore': restore_database(args.source, args.target_url); print('Restore completed; run Alembic migrations before serving traffic.')
    else: print(f'Deleted {prune_terminal_runs(args.days)} terminal runs older than {args.days} days')

if __name__ == '__main__': main()
