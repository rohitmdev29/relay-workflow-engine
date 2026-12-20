"""Worker loop: claim -> heartbeat -> execute. Run N of these for horizontal scale."""
from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time

from .. import queue, store
from ..ai.provider import make_provider
from ..config import Settings
from ..world import WorldClient
from .executor import FaultInjector, RunExecutor

log = logging.getLogger("relay.worker")


class Worker:
    def __init__(self, db, settings, executor, worker_id: str | None = None):
        self.db, self.settings, self.executor = db, settings, executor
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"

    def run_once(self) -> bool:
        job = queue.claim(self.db, self.worker_id, self.settings.lease_seconds,
                          self.settings.max_recoveries, store.fail_poisoned_run)
        if job is None:
            return False
        stop = threading.Event()
        beat = threading.Thread(target=self._heartbeat, args=(job, stop), daemon=True)
        beat.start()
        try:
            self.executor.process(job)
        finally:
            stop.set()
            beat.join(timeout=2)
        return True

    def _heartbeat(self, job, stop: threading.Event) -> None:
        interval = max(0.05, self.settings.lease_seconds / 3)
        while not stop.wait(interval):
            try:
                if not queue.renew(self.db, job, self.settings.lease_seconds):
                    return
            except Exception:  # noqa: BLE001
                log.exception("heartbeat failed")

    def run_forever(self, stop: threading.Event) -> None:
        log.info("worker %s started", self.worker_id)
        while not stop.is_set():
            try:
                if not self.run_once():
                    stop.wait(self.settings.poll_interval)
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
                stop.wait(1.0)

    def drain(self, timeout: float = 15.0, until=None) -> None:
        """Test helper: process jobs until `until()` is true or nothing is pending."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if until and until():
                return
            if not self.run_once():
                if not queue.depth(self.db.conn()).get("queued") and not queue.depth(self.db.conn()).get("leased"):
                    return
                time.sleep(0.02)


def build_worker(settings: Settings | None = None, **overrides) -> Worker:
    settings = settings or Settings.from_env()
    if overrides.get("db") is not None:
        db = overrides["db"]
    else:
        from ..sqlalchemy_db import Database as SQLAlchemyDatabase
        from app.core.config import settings as api_settings
        db = SQLAlchemyDatabase(api_settings.database_url)
    world = overrides.get("world") or WorldClient(settings.world_url, settings.world_timeout)
    ai = overrides.get("ai") or make_provider(settings)
    faults = overrides.get("faults") or FaultInjector(settings.fault_inject, marker=settings.db_path + ".fault_fired")
    return Worker(db, settings, RunExecutor(db, settings, world, ai, faults))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    worker = build_worker()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    worker.run_forever(stop)


if __name__ == "__main__":
    main()
