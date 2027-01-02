"""Review-only single TERM guard for ordinary RQ workers, no live commands.

Caller holds authenticated maintenance lock; adapter must check exact container,
start epoch, PID/handler and independent RQ observations. No auto recovery.
An intent is consumed even if signal delivery is uncertain. Never retry TERM.
"""
import json
import math
import os
import re
import stat
import time


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def drain_once(directory, role, cid, epoch, observe, send_term, verify_quiet,
               *, timeout=60, interval=0.2):
    """One attempt per private operation directory and exact worker epoch.

    observe() returns authenticated {id, epoch, running, warm_handler,
    exit_code, oom}. send_term(cid, epoch) must revalidate and send exactly
    one TERM (no retries, no signal to a process group, no docker stop).
    verify_quiet(cid, epoch) must independently prove deregistration and no
    residual worker writers; queue recovery remains a separate capture gate.
    All adapter calls must be independently bounded; the warm handler must
    be established by actual RQ readiness, not merely a caught signal bit.
    A receipt is NOT a recovery authorization or proof of job commit.
    """
    require(role in ('queue-short', 'queue-long') and isinstance(cid, str)
            and re.fullmatch('[0-9a-f]{64}', cid) and isinstance(epoch, str)
            and 0 < len(epoch) <= 128, 'Invalid worker identity')
    require(type(timeout) in (int, float) and math.isfinite(timeout)
            and 0 < timeout <= 3600 and type(interval) in (int, float)
            and math.isfinite(interval) and 0 < interval <= timeout,
            'Invalid drain deadline')
    require(os.path.isabs(directory) and os.path.realpath(directory) == directory,
            'Noncanonical journal directory')
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        require(st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700,
                'Unsafe journal directory')

        def anchor():
            now = os.stat(directory, follow_symlinks=False)
            require((now.st_dev, now.st_ino) == (st.st_dev, st.st_ino)
                    and stat.S_ISDIR(now.st_mode) and now.st_uid == st.st_uid
                    and stat.S_IMODE(now.st_mode) == 0o700
                    and os.path.realpath(directory) == directory,
                    'Journal directory changed')

        def mark(suffix):
            anchor()
            name = role + '.' + suffix
            try:
                out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              0o600, dir_fd=fd)
            except FileExistsError as exc:
                raise RuntimeError('Prior drain evidence exists; reconcile, do not retry') from exc
            with os.fdopen(out, 'w') as f:
                json.dump({'role': role, 'id': cid, 'epoch': epoch}, f, sort_keys=True)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            os.fsync(fd)
            anchor()

        def checked():
            anchor()
            o = observe()
            require(o['id'] == cid and o['epoch'] == epoch and type(o['running']) is bool
                    and o['oom'] is False, 'Worker identity/state drift')
            return o

        for suffix in ('term-intent', 'drained'):
            try:
                os.stat(role + '.' + suffix, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise RuntimeError('Prior drain evidence exists; reconcile, do not retry')
        initial = checked()
        require(initial['running'] is True and initial['warm_handler'] is True,
                'Warm shutdown handler not established')
        # O_EXCL and fsync BEFORE the external action. An incomplete intent is
        # still consumed, even when no signal was sent. Never delete it to retry.
        mark('term-intent')
        before = checked()
        require(before['running'] is True and before['warm_handler'] is True,
                'Worker changed before signal')
        deadline = time.monotonic() + timeout
        send_term(cid, epoch)
        while True:
            require(time.monotonic() < deadline, 'Drain deadline; preserve intent, no second TERM')
            o = checked()
            if not o['running']:
                require(type(o['exit_code']) is int and o['exit_code'] == 0,
                        'Not a clean worker exit; reconcile, do not retry')
                require(verify_quiet(cid, epoch) is True, 'Independent quiet proof missing')
                require(time.monotonic() < deadline, 'Drain proof deadline exceeded')
                require(checked() == o, 'Worker changed after quiet proof')
                mark('drained')
                return True
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
    finally:
        os.close(fd)
