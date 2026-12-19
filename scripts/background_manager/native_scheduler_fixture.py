"""Hosted-only native scheduler entry point for direct and cooperative acceptance."""
import os
from pathlib import Path
import sys
from scheduler_lock import Busy, exec_claimed, claim


def cooperative(directory,expected):
    import signal
    import time
    from scheduler_cooperative_tail import run_loop
    stopping=False
    def request_stop(signum,frame):
        nonlocal stopping
        stopping=True
    signal.signal(signal.SIGTERM,request_stop)
    signal.signal(signal.SIGINT,request_stop)
    fd=claim(directory,expected)
    try:
        os.set_inheritable(fd,False)
        from frappe.utils import scheduler as native
        def wait(seconds):
            end=time.monotonic()+seconds
            while not stopping:
                remaining=end-time.monotonic()
                if remaining<=0:
                    return
                time.sleep(min(.1,remaining))
        run_loop(native,lambda:stopping,wait,busy_error=Busy)
    finally:
        os.close(fd)

if __name__ == '__main__':
    if (os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.environ.get('GITHUB_REPOSITORY') != 'ccpcerp/ccpc-frappe-deployment'
            or os.environ.get('GITHUB_REF') != 'refs/heads/review/production-background-processing-2026-12-11'
            or os.environ.get('CI')
            or Path.cwd() != Path(os.environ['BENCH_DIR']).resolve() / 'sites'
            or Path(os.environ['CCPC_NATIVE_LOCK_DIR']) != Path(os.environ['RUNNER_TEMP']) / 'ccpc-native-singleton-view'):
        raise RuntimeError('Wrong hosted scope')
    if sys.argv[1:] not in ([],['cooperative']):
        raise RuntimeError('Wrong hosted fixture mode')
    directory=os.environ['CCPC_NATIVE_LOCK_DIR']
    expected=tuple(map(int,os.environ['CCPC_NATIVE_LOCK_ID'].split()))
    try:
        if sys.argv[1:]==['cooperative']:
            cooperative(directory,expected)
        else:
            exec_claimed(directory,expected,
                         [sys.executable,'-B','-m','frappe.utils.bench_helper','frappe','schedule'])
    except Busy:
        print('Shared scheduler singleton already held', flush=True)
        sys.exit(73)
