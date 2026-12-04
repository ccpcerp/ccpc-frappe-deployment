"""Read-only production backup preflight inventory; never holds or starts services.
NAS is mounted RO in a private namespace; no NAS files are written.
Results are point-in-time evidence, not permission for maintenance.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

STAGE = Path("/home/ccpcadmin/.ccpc-active-probe-9002d46")
PIN = "06328786282628afb5649b7e2647a531d92c4b66"
EXPECTED = "e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb"


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def load():
    p = STAGE / "test_actual_nas.py"
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_size < 65536, "Invalid source")
        data = f.read(65536)
    need(hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == PIN,
         "Source mismatch")
    env = {"__name__": "preflight_library", "__file__": str(p)}
    exec(compile(data, str(p), "exec"), env)
    return env["load"]()


def tree_size(root):
    root = Path(root)
    base = root.lstat()
    need(stat.S_ISDIR(base.st_mode) and root.resolve() == root, "Unsafe inventory root")
    totals = [0, 0, 0]
    def fail(exc):
        raise exc
    for folder, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        for name in dirs + files:
            s = (Path(folder) / name).lstat()
            need(s.st_dev == base.st_dev and not stat.S_ISLNK(s.st_mode)
                 and (stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)),
                 "Unexpected tree entry")
            if stat.S_ISREG(s.st_mode):
                totals[0] += s.st_size
                totals[1] += 1
            else:
                totals[2] += 1
    return totals


def capacity(path):
    s = os.statvfs(path)
    return s.f_bavail * s.f_frsize, s.f_favail


def signals(target, record):
    for name in target.APPS:
        cid = record["services"][name]["id"]
        obj = json.loads(target.docker("inspect", cid))[0]
        target.identity(obj, name, cid)
        pid = obj["State"]["Pid"]
        need(type(pid) is int and pid > 1, "Invalid running process")
        status = dict(line.split(":", 1) for line in Path("/proc/%d/status" % pid).read_text().splitlines() if ":" in line)
        need(status["NSpid"].split()[-1] == "1", "Unexpected PID namespace")
        masks = {k: int(status[k].strip(), 16) for k in ("SigCgt", "SigIgn", "SigBlk")}
        def disposition(n):
            bit = 1 << (n-1)
            return ",".join(k for k,v in masks.items() if v & bit) or "default"
        again = json.loads(target.docker("inspect", cid))[0]
        target.identity(again, name, cid)
        need(again["State"]["Pid"] == pid and again["State"]["StartedAt"] == obj["State"]["StartedAt"],
             "Process changed during signal inventory")
        print("SIGNALS:", name, "TERM=" + disposition(15), "INT=" + disposition(2),
              "QUIT=" + disposition(3), flush=True)


def writer_snapshot(roots, allowed):
    # Point-in-time writable descriptors visible through host paths.
    # Container namespace aliases, mmap, future opens and remote writers
    # are not excluded by this diagnostic.
    hits = set()
    incomplete = 0
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal() or int(proc.name) in allowed:
            continue
        try:
            for fd in (proc / "fd").iterdir():
                try:
                    link = os.readlink(fd)
                    if not link.startswith("/"):
                        continue
                    p = Path(link.removesuffix(" (deleted)"))
                    if not any(p == root or root in p.parents for root in roots):
                        continue
                    flags = next(l.split()[1] for l in (proc / "fdinfo" / fd.name).read_text().splitlines()
                                 if l.startswith("flags:"))
                    if int(flags, 8) & os.O_ACCMODE in (os.O_WRONLY, os.O_RDWR):
                        hits.add(int(proc.name))
                except (FileNotFoundError, ProcessLookupError):
                    continue
                except (PermissionError, StopIteration):
                    incomplete += 1
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            incomplete += 1
    return len(hits), incomplete


def main():
    need(sys.argv[1:] == ["READ-ONLY-PREFLIGHT"], "Read-only mode required")
    os.umask(0o077)
    sc, nas, pub, backup = load()
    t = sc.target
    print("PASS: Exact staged GitHub source chain", flush=True)
    nas.NasMount.preflight()
    with sc.exclusive_lock(sc.LOCK):
        record = sc.load_record()
        need(sc.record_id(record) == EXPECTED and t.probe() == record,
             "Enrolled target changed")
        print("PASS: Enrolled identity and existing lock", flush=True)
        signals(t, record)
        ids = {n: v["id"] for n,v in record["services"].items()}
        allowed = set()
        for cid in ids.values():
            lines = t.docker("top", cid, "-eo", "pid").splitlines()
            need(lines and lines[0].strip() == "PID", "Unexpected process inventory")
            allowed.update(int(l.strip()) for l in lines[1:])
        roots = [Path(p) for p in record["volumes"].values()]
        hits, incomplete = writer_snapshot(roots, allowed)
        print("HOST FD SNAPSHOT: outside active container PID set writable host-path processes=%d inaccessible=%d" %
              (hits, incomplete), flush=True)
        site = Path(record["volumes"]["sites"]) / t.SITE
        db = tree_size(record["volumes"]["db-data"])
        public = tree_size(site / "public/files")
        private = tree_size(site / "private/files")
        # Planning allowance only, not a rigorous SQL expansion bound.
        estimate = max(2 * 1024**3, 4 * db[0] + 2 * (public[0] + private[0])
                       + 4096 * (public[1] + public[2] + private[1] + private[2]))
        free, inodes = capacity(t.RUN)
        print("CAPACITY BYTES: db-tree=%d attachment-files=%d planning-allowance=%d local-available=%d local-inodes=%d" %
              (db[0], public[0]+private[0], estimate, free, inodes), flush=True)
        print("LOCAL CAPACITY:", "PASS planning allowance" if free >= estimate and inodes >= 128 else "HOLD below allowance")
        m = nas.NasMount()
        with m.mount("ro") as root:
            remote, remote_inodes = capacity(root)
            print("NAS CAPACITY BYTES: available=%d reported-inodes=%d" % (remote, remote_inodes), flush=True)
            print("NAS CAPACITY:", "PASS planning allowance" if remote >= estimate else "HOLD below allowance")
        print("PASS: NAS read-only mount disconnected", flush=True)
        # Inventory only; no claim that arbitrary historic journals are resolved.
        dirs = [p for p in t.RUN.iterdir() if p.is_dir() and not p.is_symlink()]
        journals = [p for p in dirs if "journal" in p.name.lower()]
        partial = [p for p in dirs if p.name.startswith(".partial-")]
        print("RUN ROOT INVENTORY: journal-named-directories=%d partial-named-directories=%d" %
              (len(journals), len(partial)), flush=True)
        sc.ping("172.22.0.7", 8080)
        sc.ping("127.0.0.1", 8080)
        need(t.probe() == record, "Target changed during preflight")
        print("PASS: Direct candidate and loopback HTTP ping; identity unchanged", flush=True)
        print("HOLD: Snapshot only; no service actions, DB writes, NAS writes or backup")
        print("REVIEW: Signal handling, capacity, journals, public HTTPS/login and writer exclusion before maintenance")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("STOP: Read-only preflight incomplete:", type(exc).__name__,
              str(exc) if isinstance(exc, RuntimeError) else "", flush=True)
        raise SystemExit(1)
