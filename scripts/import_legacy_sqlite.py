"""Import the original Relay SQLite engine tables into the SQLAlchemy schema.

Usage: python scripts/import_legacy_sqlite.py path\to\relay.db
Run `alembic upgrade head` first. The importer is idempotent by primary key.
"""
import argparse, json, sqlite3
from sqlalchemy import select
from app.core.database import engine, SessionLocal
from app.models import User, Workflow
from app.models import engine_tables as t

TABLES = {
    'workflows': t.workflows,
    'runs': t.runs,
    'steps': t.steps,
    'approvals': t.approvals,
    'jobs': t.jobs,
}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('source', help='Path to the original Relay SQLite database')
    args = parser.parse_args()
    src = sqlite3.connect(args.source); src.row_factory = sqlite3.Row
    with src:
        check = src.execute('PRAGMA integrity_check').fetchone()[0]
        if check != 'ok': raise SystemExit(f'Source integrity check failed: {check}')
        with engine.begin() as dst:
            totals = {}
            for old_name, table in TABLES.items():
                try: rows = [dict(row) for row in src.execute(f'SELECT * FROM {old_name}')]
                except sqlite3.OperationalError: rows = []
                copied = 0
                for row in rows:
                    if old_name == 'approvals':
                        row.setdefault('consumed_by_step_id', None); row.setdefault('consumed_at', None)
                    key = row.get('id')
                    if key is not None and dst.execute(select(table.c.id).where(table.c.id == key)).first():
                        continue
                    dst.execute(table.insert().values(**{k:v for k,v in row.items() if k in table.c}))
                    copied += 1
                totals[old_name] = copied
    src.close()
    # Attach imported engine workflows to the first bootstrapped administrator so
    # they become visible through the ownership-aware FastAPI workflow endpoints.
    synced = 0
    with SessionLocal.begin() as session:
        owner = session.scalar(select(User).order_by(User.created_at).limit(1))
        if owner:
            with engine.connect() as conn:
                rows = conn.execute(select(t.workflows)).mappings().all()
            for row in rows:
                if session.get(Workflow, row['id']):
                    continue
                definition = row['definition']
                if isinstance(definition, str): definition = json.loads(definition)
                session.add(Workflow(id=row['id'], name=row['name'], description=row['description'],
                    status=row['status'], definition=definition, version=row['version'], owner_id=owner.id))
                synced += 1
        else:
            print('No user exists yet. Bootstrap an admin, then re-run this importer to expose imported workflows in the API.')
    for name, count in totals.items(): print(f'{name}: imported {count}')
    print(f'API workflow records linked to first admin: {synced}')
    print('Import complete. Existing primary keys were skipped.')

if __name__ == '__main__': main()
