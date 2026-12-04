"""Approved one-shot daily-root initialization and fresh synthetic NAS test.
Reuses exact prior staged test as a library, never repeats its old attempt.
"""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile

STAGE = Path("/home/ccpcadmin/.ccpc-active-probe-9002d46")
OLD_SHA = "06328786282628afb5649b7e2647a531d92c4b66"
APPROVAL = "INITIALIZE-DAILY-AND-SYNTHETIC-TEST-ONLY"
OLD_NAME = ".ccpc-nas-compat-20261204-7a05"
NEW_NAME = ".ccpc-nas-compat-20261204-7a05b"


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def load_prior():
    path = STAGE / "test_actual_nas.py"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_size < 65536, "Invalid prior source")
        data = f.read(65536)
    sha = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    need(sha == OLD_SHA, "Prior test source mismatch")
    env = {"__name__": "prior_nas_test", "__file__": str(path)}
    exec(compile(data, str(path), "exec"), env)
    need(env["TEST_NAME"] == OLD_NAME, "Unexpected prior attempt")
    return env


def wrap_load(load):
    def wrapped():
        sc, nas, pub, backup = load()
        old = nas.RUN / OLD_NAME
        sc.target.private_dir(nas.RUN.parent)
        sc.target.private_dir(nas.RUN)
        sc.target.private_dir(old)
        need(not os.path.lexists(old / "PASS"), "Previous attempt already passed")
        data = sc.target.trusted_file(old / "SYNTHETIC-NOT-A-BACKUP.txt")
        need(data == b"CCPC synthetic NAS capability test. No ERPNext records. Not a backup.\n",
             "Unexpected prior attempt evidence")
        base = nas.NasMount

        class InitializeDaily(base):
            @contextmanager
            def mount(self, mode):
                if mode == "ro":
                    with super().mount(mode) as root:
                        yield root
                    return
                need(mode == "rw" and self.point is None, "Unexpected mount lifecycle")
                self.preflight()
                point = Path(tempfile.mkdtemp(prefix="nas-backup-", dir=nas.RUN))
                self.point, self.mode = point, mode
                try:
                    options = ("credentials=" + str(nas.CREDENTIALS)
                               + ",vers=3.1.1,sec=ntlmssp,seal,cache=none,"
                               + "rw,nosuid,nodev,noexec,dir_mode=0700,file_mode=0600")
                    nas.run(("mount", "-t", "cifs", nas.SHARE, str(point), "-o", options))
                    self.identity = nas.mount_identity(nas.records(), point, "rw")
                    rows = [r for r in nas.records() if r["id"] == self.identity[0]]
                    need(len(rows) == 1 and "vers=3.1.1" in rows[0]["super_options"],
                         "SMB 3.1.1 not established")
                    s = point.lstat()
                    need(stat.S_ISDIR(s.st_mode) and point.resolve() == point
                         and s.st_dev != nas.RUN.stat().st_dev, "Unsafe NAS share root")
                    need(nas.mount_identity(nas.records(), point, "rw") == self.identity,
                         "RW mount changed before initialization")
                    root = point / "daily"
                    need(nas.ROOT_CLASS == "daily" and not os.path.lexists(root),
                         "Daily root already present; preserve and review")
                    root.mkdir(mode=0o700)
                    self.assert_mount(root, "rw")
                    pub.syncdir(point)
                    print("PASS: Only NAS daily root created and synchronized", flush=True)
                    yield root
                finally:
                    rows = nas.records()
                    matches = [r for r in rows if r["path"] == str(point)]
                    if matches:
                        need(self.identity is not None
                             and nas.mount_identity(rows, point, "rw") == self.identity,
                             "NAS mount uncertain; no unrelated unmount")
                        nas.run(("umount", str(point)))
                        need(not any(r["path"] == str(point) for r in nas.records()),
                             "NAS unmount not confirmed")
                    self.point, self.mode, self.identity = None, None, None

        nas.NasMount = InitializeDaily
        return sc, nas, pub, backup
    return wrapped


def main():
    need(sys.argv[1:] == [APPROVAL], "Separate directory initialization approval required")
    need(os.geteuid() == 0 and os.environ.get("SUDO_USER") == "ccpcadmin", "Wrong operator")
    os.umask(0o077)
    env = load_prior()
    env["TEST_NAME"] = NEW_NAME
    env["APPROVAL"] = APPROVAL
    env["load"] = wrap_load(env["load"])
    print("PASS: Exact prior test source verified; fresh attempt only", flush=True)
    env["main"]()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("STOP: Preserve daily root and all attempt evidence; no retry:",
              type(exc).__name__, str(exc) if isinstance(exc, RuntimeError) else "",
              flush=True)
        raise SystemExit(1)
