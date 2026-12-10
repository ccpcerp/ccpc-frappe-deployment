"""First active-target backup orchestration. Library only; no live adapter or CLI.

The adapter must hold the reviewed shared maintenance lock throughout and
independently prove live identity, routes, writer exclusion and health.
No automatic rollback, forced termination, stale target or failure retry.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import time

from capture_local import private_dir, syncdir

APPS = ("backend", "websocket", "frontend")
DATA = ("db", "redis-cache", "redis-queue")
SOCKET = "ccpc-erpnext-upstream.socket"
PROXY = "ccpc-erpnext-upstream.service"
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def validate_ids(ids):
    require(set(ids) == set(APPS + DATA)
            and len(set(ids.values())) == 6
            and all(isinstance(x, str) and re.fullmatch("[0-9a-f]{64}", x)
                    for x in ids.values()), "Invalid six active identities")


def signal_plan(ids, service):
    validate_ids(ids)
    require(service in APPS, "Not an active application service")
    # Send TERM only. Never docker stop's automatic SIGKILL fallback.
    return DOCKER + ("kill", "--signal=TERM", ids[service])


def start_plan(ids, service):
    validate_ids(ids)
    require(service in APPS, "Not an active application service")
    return DOCKER + ("start", ids[service])


@contextmanager
def exclusive_lock(path):
    """Existing root-private lock, never create/replace/unlink it."""
    path = Path(path)
    private_dir(path.parent)
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid()
                and not s.st_mode & 0o077 and s.st_nlink == 1,
                "Unsafe maintenance lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        now = path.lstat()
        require((s.st_dev, s.st_ino) == (now.st_dev, now.st_ino),
                "Maintenance lock replaced")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def journal_guard(root, *, write):
    """Cooperative short-lived lock on the existing journal parent inode.

    Separate from the maintenance operation lock, which may be held for the
    entire backup. Never hold this guard across external service or network
    operations. The admission reader must obtain a fresh complete snapshot,
    or deny; contention timeout is not permission to reuse old evidence.
    Requires local Linux filesystem flock semantics and cooperating writers.
    """
    with _directory_guard(root,write=write,timeout=.5):
        yield


@contextmanager
def transition_guard(root, *, timeout=10):
    """Serialize a supervisor decision/stop and a new reopen marker.

    Use the enrolled binding root, NOT its boots/daily journal parents.
    The coordinator holds this only for the durable marker; never through
    systemctl start or an admission check that might depend on the gate.
    Supervisor holds it across its bounded checker and stop observation.
    Both sides must cooperate; no protection against unrelated writers.
    """
    require(0<timeout<=10,"Invalid transition guard deadline")
    with _directory_guard(root,write=True,timeout=timeout):
        yield


@contextmanager
def _directory_guard(root, *, write, timeout):
    require(type(write) is bool,"Invalid journal guard mode")
    root=Path(root)
    require(root.is_absolute() and root.resolve()==root,"Unsafe journal guard path")
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        st=os.fstat(fd)
        require(stat.S_ISDIR(st.st_mode) and st.st_uid==os.geteuid()
                and stat.S_IMODE(st.st_mode)==0o700,"Unsafe journal guard directory")
        identity=(st.st_dev,st.st_ino)
        def check():
            now=root.lstat()
            require((now.st_dev,now.st_ino)==identity and stat.S_ISDIR(now.st_mode)
                    and now.st_uid==os.geteuid() and stat.S_IMODE(now.st_mode)==0o700
                    and root.resolve()==root,"Journal guard directory changed")
        deadline=time.monotonic()+timeout
        op=(fcntl.LOCK_EX if write else fcntl.LOCK_SH)|fcntl.LOCK_NB
        while True:
            require(time.monotonic()<deadline,"Journal guard contention timeout")
            try:
                fcntl.flock(fd,op)
                break
            except BlockingIOError:
                time.sleep(.01)
        require(time.monotonic()<deadline,"Journal guard contention timeout")
        check()
        yield
        check()
    finally:
        os.close(fd)


class Journal:
    """Exclusive root-private directory; immutable per-phase records."""
    def __init__(self, directory):
        self.directory = Path(directory)
        private_dir(self.directory.parent)
        self.directory.mkdir(mode=0o700)
        syncdir(self.directory.parent)
        self.seq = 0

    def mark(self, phase):
        require(re.fullmatch("[A-Z0-9_-]+", phase), "Invalid phase")
        with journal_guard(self.directory.parent,write=True):
            self.seq += 1
            p = self.directory / ("%03d-%s" % (self.seq, phase))
            with os.fdopen(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                   0o600), "wb") as f:
                f.write(b"\n")
                f.flush()
                os.fsync(f.fileno())
            syncdir(self.directory)


def execute(ids, lock_path, journal_path, adapter, capture, publish):
    """Contract: adapter methods raise on any mismatch; commands are bounded.

    preflight(ids): prove admitted live target, durable record, current routes,
      all six services, no alternate writers, storage budget, no unresolved run.
    close_ingress(): close correct socket AND service; verify no public/direct
      route, drain or account for admitted requests before TERM.
    assert_held(ids, stopped): recheck ingress closed, identities, exact app
      state, data/Redis health, no other attachment writers. When all apps are
      stopped, also prove no DB writers/events/clients except the scoped probe.
    stop_app(command, cid): validate legacy TERM intent; reviewed adapter chooses
      exact authorized stop method, bounded poll, acceptable exit;
      timeout or signal failure raises (no automatic escalation).
    start_app(command, cid): existing container only, wait readiness.
    assert_ready(ids): held ingress, all exact services, DB/site config and
      scheduler policy, static frontend address, internal HTTP readiness.
    open_ingress(): open only verified candidate proxy; if ambiguous, close.
    assert_public(ids): verify candidate-only routing and public health.
    hold_on_failure(): bounded close of candidate ingress only after identity
      proof; never start/stop unrelated objects; if uncertain, raise.
    capture(check_quiet): return independently verified local set and receipt.
    publish(local, receipt): after resumption; failure leaves local set intact.

    All live adapters and operator approval gates require separate review.
    A failure after hold starts leaves ingress held for reviewed recovery.
    A publication failure must NOT interrupt already resumed production.
    """
    validate_ids(ids)
    with exclusive_lock(lock_path):
        adapter.preflight(ids)
        journal = Journal(journal_path)
        journal.mark("PREFLIGHT_PASS")
        journal.mark("HOLD_ATTEMPTED")
        try:
            adapter.close_ingress()
            stopped = ()
            adapter.assert_held(ids, stopped)
            journal.mark("INGRESS_HELD")
            for service in reversed(APPS):
                journal.mark("STOP_" + service.upper() + "_ATTEMPTED")
                adapter.stop_app(signal_plan(ids, service), ids[service])
                stopped += (service,)
                adapter.assert_held(ids, stopped)
                journal.mark("STOP_" + service.upper() + "_PASS")

            def quiet():
                adapter.assert_held(ids, stopped)

            local, receipt = capture(quiet)
            quiet()
            journal.mark("LOCAL_CAPTURE_PASS")
            for service in APPS:
                journal.mark("START_" + service.upper() + "_ATTEMPTED")
                adapter.start_app(start_plan(ids, service), ids[service])
                stopped = tuple(s for s in stopped if s != service)
                adapter.assert_held(ids, stopped)
                journal.mark("START_" + service.upper() + "_PASS")
            adapter.assert_ready(ids)
            journal.mark("CANDIDATE_READY")
            journal.mark("REOPEN_ATTEMPTED")
            adapter.open_ingress()
            adapter.assert_public(ids)
            journal.mark("PUBLIC_RESUMED")
        except BaseException:
            # Preserve partial journal and local set. If even the hold fails,
            # report that separately; do not claim ingress is safely closed.
            try:
                adapter.hold_on_failure()
                journal.mark("FAILURE_INGRESS_HELD")
            except BaseException:
                journal.mark("FAILURE_INGRESS_UNVERIFIED")
            raise
        journal.mark("NAS_ATTEMPTED")
        try:
            result = publish(local, receipt)
        except BaseException:
            journal.mark("NAS_FAILED_LOCAL_PRESERVED")
            raise
        journal.mark("NAS_VERIFIED")
        return result
