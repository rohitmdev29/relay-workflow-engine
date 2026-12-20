"""Legacy SQLite DB-API maintenance helpers retained for legacy adapter tests.
Production operations are implemented in app.maintenance using SQLAlchemy.
"""
from __future__ import annotations
import argparse
import os
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Settings
from .db import Database


def backup(source: str, destination: str) -> None:
    src = sqlite3.connect(source, timeout=30)
    try:
        dst_path = Path(destination)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(dst_path) + ".tmp"
        if os.path.exists(tmp): os.remove(tmp)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok": raise ValueError(f"Backup integrity check failed: {integrity}")
            dst.commit()
        finally:
            dst.close()
        os.replace(tmp, dst_path)
    finally:
        src.close()


def restore(source: str, destination: str) -> None:
    """Restore into a new/replacement DB using SQLite backup API; never overwrite source."""
    if os.path.abspath(source) == os.path.abspath(destination):
        raise ValueError("Restore destination must differ from backup source")
    src = sqlite3.connect(source, timeout=30)
    try:
        check = src.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok": raise ValueError(f"Backup integrity check failed: {check}")
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        tmp = destination + ".restore.tmp"
        if os.path.exists(tmp): os.remove(tmp)
        dst = sqlite3.connect(tmp)
        try: src.backup(dst)
        finally: dst.close()
        os.replace(tmp, destination)
    finally: src.close()


def prune(db_path: str, retention_days: int) -> int:
    if retention_days < 1: raise ValueError("retention_days must be at least 1")
    db = Database(db_path)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    with db.tx() as c:
        ids = [r[0] for r in c.execute(
            "SELECT id FROM runs WHERE status IN ('succeeded','failed','cancelled') AND finished_at IS NOT NULL AND finished_at < ?", (cutoff,))]
        for rid in ids:
            c.execute("DELETE FROM jobs WHERE run_id=?", (rid,))
            c.execute("DELETE FROM approvals WHERE run_id=?", (rid,))
            c.execute("DELETE FROM steps WHERE run_id=?", (rid,))
            c.execute("DELETE FROM runs WHERE id=?", (rid,))
        c.execute("PRAGMA optimize")
    return len(ids)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m relay.maintenance")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup"); b.add_argument("destination")
    r = sub.add_parser("restore"); r.add_argument("source"); r.add_argument("destination")
    p = sub.add_parser("prune"); p.add_argument("--days", type=int, default=Settings.from_env().retention_days)
    args = parser.parse_args(argv)
    db_path = Settings.from_env().db_path
    if args.command == "backup": backup(db_path, args.destination); print(f"Backup written: {args.destination}")
    elif args.command == "restore": restore(args.source, args.destination); print(f"Restored database: {args.destination}")
    elif args.command == "prune": print(f"Deleted {prune(db_path, args.days)} terminal runs older than {args.days} days")

if __name__ == "__main__": main()
