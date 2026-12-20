"""Dedicated SQLAlchemy-backed Relay worker entry point."""
import logging, signal, threading
from relay.engine.worker import build_worker

def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(levelname)s %(message)s')
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    worker = build_worker()
    worker.run_forever(stop)

if __name__ == '__main__':
    main()
