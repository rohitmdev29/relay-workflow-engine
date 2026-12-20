"""Compatibility adapter exposing the original executor repository API on SQLAlchemy.

The workflow executor still uses small SQL statements and transaction scopes, but
all persistence is now routed through SQLAlchemy Core and Alembic-managed tables.
Works with SQLite for local development and PostgreSQL for concurrent workers.
"""
from __future__ import annotations
import re
from contextlib import contextmanager
from sqlalchemy import text
from sqlalchemy.engine import Connection, make_url
from app.core.database import engine

_TABLES = ('workflows','runs','steps','approvals','jobs')

class Result:
    def __init__(self, result): self._r = result; self.rowcount = result.rowcount
    def fetchone(self):
        row = self._r.fetchone()
        return row._mapping if row is not None else None
    def fetchall(self): return [r._mapping for r in self._r.fetchall()]
    def __iter__(self):
        for row in self._r:
            yield row._mapping

class ConnectionAdapter:
    def __init__(self, conn: Connection): self.conn = conn
    def __del__(self):
        try:
            if self.conn and not self.conn.closed:
                self.conn.close()
        except Exception:
            pass
    def execute(self, sql, params=()):
        sql = str(sql)
        for name in _TABLES:
            sql = re.sub(rf'(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])', f'engine_{name}', sql)
        # Legacy repository SQL uses SQLite qmark placeholders. Convert safely to
        # SQLAlchemy named binds; values are never interpolated into SQL text.
        if isinstance(params, dict):
            bound = params
        else:
            values = list(params or ())
            parts = sql.split('?')
            if len(parts) - 1 != len(values):
                raise ValueError('SQL parameter count does not match placeholders')
            sql = ''.join(part + (f':p{i}' if i < len(values) else '') for i, part in enumerate(parts))
            bound = {f'p{i}': v for i, v in enumerate(values)}
        return Result(self.conn.execute(text(sql), bound))

class Database:
    def __init__(self, database_url: str | None = None):
        self.engine = engine
        if database_url and make_url(database_url) != engine.url:
            raise RuntimeError('Database URL mismatch: configure DATABASE_URL before starting API/worker')
        self.dialect = self.engine.dialect.name
    def conn(self):
        # Each adapter owns one short-lived SQLAlchemy connection and closes it
        # when the repository call releases the adapter.
        return ConnectionAdapter(self.engine.connect())
    @contextmanager
    def tx(self):
        with self.engine.connect() as conn:
            if self.dialect == 'sqlite':
                conn.exec_driver_sql('BEGIN IMMEDIATE')
                tx = conn.get_transaction()
                try:
                    yield ConnectionAdapter(conn)
                    tx.commit()
                except BaseException:
                    tx.rollback(); raise
            else:
                with conn.begin():
                    yield ConnectionAdapter(conn)
    def close(self):
        return None
