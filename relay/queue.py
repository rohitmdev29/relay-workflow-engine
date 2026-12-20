"""Durable job queue backed by the `jobs` table.

Semantics
- enqueue: at most one live (queued|leased) job per run.
- claim:   atomically leases the next due job. A leased job whose lease has
           expired is re-claimable - this is how a crashed worker's run is
           recovered. Each such re-claim bumps `recoveries`; a run that keeps
           killing workers is declared poisoned instead of looping forever.
- Every state-changing call is *fenced* by the lease token: a worker that lost
  its lease (GC pause, network partition, slow step) cannot write anything.
"""
from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from typing import Callable

from .errors import LeaseLost
from .util import new_id, now


@dataclass
class Job:
    id: str
    run_id: str
    token: str
    recoveries: int


def enqueue(conn: sqlite3.Connection, run_id: str, *, delay: float = 0.0) -> bool:
    ts = now()
    result = conn.execute(
        "INSERT INTO jobs(id, run_id, status, available_at, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (new_id("job"), run_id, "queued", ts + delay, ts, ts),
    )
    return result.rowcount == 1  # false when a live job already exists for this run


def claim(db, worker_id: str, lease_seconds: float, max_recoveries: int,
          on_poisoned: Callable[[sqlite3.Connection, str], None]) -> Job | None:
    with db.tx() as conn:
        ts = now()
        while True:
            claim_sql = (
                "SELECT * FROM jobs WHERE (status='queued' AND available_at<=?) "
                "OR (status='leased' AND lease_expires_at<?) "
                "ORDER BY available_at LIMIT 1"
            )
            # PostgreSQL workers lock-and-skip each other; SQLite uses BEGIN IMMEDIATE.
            if getattr(db, "dialect", "sqlite") == "postgresql":
                claim_sql += " FOR UPDATE SKIP LOCKED"
            row = conn.execute(claim_sql, (ts, ts)).fetchone()
            if row is None:
                return None
            recovering = row["status"] == "leased"
            recoveries = row["recoveries"] + (1 if recovering else 0)
            if recovering and recoveries > max_recoveries:
                conn.execute("UPDATE jobs SET status='dead', updated_at=? WHERE id=?", (ts, row["id"]))
                on_poisoned(conn, row["run_id"])
                continue
            token = uuid.uuid4().hex
            conn.execute(
                "UPDATE jobs SET status='leased', lease_token=?, lease_expires_at=?, "
                "leased_by=?, recoveries=?, updated_at=? WHERE id=?",
                (token, ts + lease_seconds, worker_id, recoveries, ts, row["id"]))
            return Job(row["id"], row["run_id"], token, recoveries)


def renew(db, job: Job, lease_seconds: float) -> bool:
    with db.tx() as conn:
        cur = conn.execute(
            "UPDATE jobs SET lease_expires_at=?, updated_at=? "
            "WHERE id=? AND lease_token=? AND status='leased'",
            (now() + lease_seconds, now(), job.id, job.token))
        return cur.rowcount == 1


def assert_owner(conn: sqlite3.Connection, job: Job) -> None:
    row = conn.execute("SELECT status, lease_token FROM jobs WHERE id=?", (job.id,)).fetchone()
    if row is None or row["status"] != "leased" or row["lease_token"] != job.token:
        raise LeaseLost(f"job {job.id} is no longer leased by this worker")


def complete(conn: sqlite3.Connection, job: Job) -> None:
    conn.execute("UPDATE jobs SET status='done', lease_token=NULL, updated_at=? "
                 "WHERE id=? AND lease_token=?", (now(), job.id, job.token))


def reschedule(conn: sqlite3.Connection, job: Job, available_at: float) -> None:
    """Release the lease and make the job due again at `available_at`."""
    conn.execute(
        "UPDATE jobs SET status='queued', available_at=?, lease_token=NULL, "
        "lease_expires_at=NULL, recoveries=0, updated_at=? WHERE id=? AND lease_token=?",
        (available_at, now(), job.id, job.token))


def depth(conn: sqlite3.Connection) -> dict:
    rows = conn.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}
