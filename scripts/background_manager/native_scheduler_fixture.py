"""Hosted-only native scheduler entry point for inherited-lock acceptance."""
import os
from pathlib import Path
import sys
from scheduler_lock import Busy, exec_claimed

if __name__ == '__main__':
    if (os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.environ.get('GITHUB_REPOSITORY') != 'ccpcerp/ccpc-frappe-deployment'
            or os.environ.get('GITHUB_REF') != 'refs/heads/review/production-background-processing-2026-12-11'
            or os.environ.get('CI')
            or Path.cwd() != Path(os.environ['BENCH_DIR']).resolve() / 'sites'
            or Path(os.environ['CCPC_NATIVE_LOCK_DIR']) != Path(os.environ['RUNNER_TEMP']) / 'ccpc-native-singleton-view'):
        raise RuntimeError('Wrong hosted scope')
    try:
        exec_claimed(os.environ['CCPC_NATIVE_LOCK_DIR'],
                     tuple(map(int, os.environ['CCPC_NATIVE_LOCK_ID'].split())),
                     [sys.executable, '-B', '-m', 'frappe.utils.bench_helper', 'frappe', 'schedule'])
    except Busy:
        print('Shared scheduler singleton already held', flush=True)
        sys.exit(73)
