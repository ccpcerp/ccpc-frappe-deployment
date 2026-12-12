"""Synthetic hosted CI jobs only; never import or run on a live bench."""
import os
from pathlib import Path
import sys
import time


def mark(path):
    with Path(path).open('x') as f:
        f.write('once\n')


def gated_job(root):
    root = Path(root)
    mark(root / 'started')
    deadline = time.monotonic() + 25
    while not (root / 'release').exists():
        if time.monotonic() >= deadline:
            raise TimeoutError('synthetic release missing')
        time.sleep(.02)
    mark(root / 'completed')
    return 'complete'


def simple_job(path):
    mark(path)
    return 'complete'


def failing_job(path):
    mark(path)
    raise RuntimeError('intentional synthetic failure')


def connection():
    from redis import Redis
    if (os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.environ.get('GITHUB_REPOSITORY') != 'ccpcerp/ccpc-frappe-deployment'
            or os.environ.get('GITHUB_REF') != 'refs/heads/review/production-background-processing-2026-12-11'):
        raise RuntimeError('Hosted fixture scope only')
    port = int(os.environ['CCPC_CI_REDIS_PORT'])
    if not 1024 <= port <= 65535:
        raise RuntimeError('Invalid fixture Redis port')
    # Explicit service endpoint only; no inherited Redis configuration.
    return Redis(host='127.0.0.1', port=port, db=0, socket_connect_timeout=3)


if __name__ == '__main__':
    from rq import Queue, Worker
    conn = connection()
    Worker([Queue(q, connection=conn) for q in sys.argv[2:]],
           name=sys.argv[1], connection=conn).work(with_scheduler=False)
