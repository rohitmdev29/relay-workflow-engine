"""CLI entry point for the FastAPI service and durable worker."""
from __future__ import annotations
import argparse
import uvicorn

def main():
    parser = argparse.ArgumentParser(prog='python -m relay')
    parser.add_argument('command', choices=['serve', 'worker'], nargs='?', default='serve')
    parser.add_argument('--host', default=None)
    parser.add_argument('--port', type=int, default=None)
    args = parser.parse_args()
    if args.command == 'serve':
        from app.core.config import settings
        uvicorn.run('app.main:app', host=args.host or '127.0.0.1', port=args.port or 8080, reload=False)
    else:
        from app.worker import main as worker_main
        worker_main()

if __name__ == '__main__': main()
