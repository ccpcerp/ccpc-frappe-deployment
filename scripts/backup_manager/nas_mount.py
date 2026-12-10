"""Production CIFS mount adapter for publish_nas; library only, no CLI.

Invoke only in a reviewed, separately private mount namespace, under the
shared maintenance lock and approved publication scope. No creation of NAS
roots, no deletion, no fallback or credential output. Actual CIFS semantics
must be established by a separately scoped test.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile

SHARE = "//192.168.50.132/ccpcerp-prod_backups"
CREDENTIALS = Path("/etc/ccpc-prod-nas/credentials")
ROOT_CLASS = "daily"
RUN = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def mount_records(text):
    records = []
    for line in text.splitlines():
        left, right = line.split(" - ", 1)
        fields, fs = left.split(), right.split()
        need(len(fields) >= 6 and len(fs) == 3, "Unexpected mountinfo format")
        records.append(dict(id=fields[0], device=fields[2], root=fields[3],
                            path=fields[4], options=set(fields[5].split(",")),
                            propagation=fields[6:], fstype=fs[0], source=fs[1],
                            super_options=set(fs[2].split(","))))
    return records


def records():
    return mount_records(Path("/proc/self/mountinfo").read_text())


def mount_identity(rows, point, mode):
    need(mode in ("ro", "rw"), "Invalid mount mode")
    matches = [r for r in rows if r["path"] == str(point)]
    need(len(matches) == 1, "Expected exactly one dedicated mount")
    m = matches[0]
    need(m["fstype"] == "cifs" and m["source"] == SHARE and m["root"] == "/"
         and {mode, "nosuid", "nodev", "noexec"} <= m["options"]
         and ("ro" if mode == "rw" else "rw") not in m["options"]
         and not any(x.startswith(("shared:", "master:", "propagate_from:"))
                     for x in m["propagation"])
         and len([r for r in rows if r["source"] == SHARE]) == 1,
         "Wrong NAS mount source, mode or propagation")
    need("seal" in m["super_options"], "SMB encryption not established")
    return (m["id"], m["device"], m["source"], mode)


def run(args):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
    need(p.returncode == 0, "NAS mount or unmount command failed")


class NasMount:
    root_class = ROOT_CLASS

    def __init__(self):
        self.point = None
        self.mode = None
        self.identity = None

    @staticmethod
    def preflight():
        need(os.geteuid() == 0 and os.environ.get("SUDO_USER") == "ccpcadmin"
             and socket.gethostname().split(".")[0] == "ccpcerp-prod",
             "Wrong production host/operator")
        need(os.readlink("/proc/self/ns/mnt") != os.readlink("/proc/1/ns/mnt"),
             "Separate mount namespace required")
        rows = records()
        need(not any(any(x.startswith(("shared:", "master:", "propagate_from:"))
                         for x in r["propagation"]) for r in rows),
             "Mount namespace is not private")
        need(not any(r["source"] == SHARE for r in rows), "NAS already mounted")
        for path, mode, kind in ((RUN.parent, 0o700, stat.S_ISDIR),
                                 (RUN, 0o700, stat.S_ISDIR),
                                 (CREDENTIALS.parent, 0o700, stat.S_ISDIR),
                                 (CREDENTIALS, 0o600, stat.S_ISREG)):
            s = path.lstat()
            need(kind(s.st_mode) and s.st_uid == 0 and stat.S_IMODE(s.st_mode) == mode
                 and path.resolve() == path, "Unsafe NAS credential or private path")

    def assert_mount(self, root, mode):
        need(self.point is not None and mode == self.mode
             and self.root_class in (ROOT_CLASS, "installation-anchors")
             and Path(root) == self.point / self.root_class, "Unexpected NAS root")
        current = mount_identity(records(), self.point, mode)
        need(current == self.identity, "NAS mount identity changed")
        s = Path(root).lstat()
        need(stat.S_ISDIR(s.st_mode) and Path(root).resolve() == Path(root)
             and s.st_dev == self.point.stat().st_dev, "Unsafe NAS class directory")
        return current

    @contextmanager
    def mount(self, mode):
        need(mode in ("rw", "ro") and self.point is None, "Invalid mount lifecycle")
        self.preflight()
        point = Path(tempfile.mkdtemp(prefix="nas-backup-", dir=RUN))
        self.point, self.mode = point, mode
        try:
            # No fallback to weaker SMB or unencrypted transport.
            options = ("credentials=" + str(CREDENTIALS)
                       + ",vers=3.1.1,sec=ntlmssp,seal,cache=none,"
                       + mode + ",nosuid,nodev,noexec,dir_mode=0700,file_mode=0600")
            run(("mount", "-t", "cifs", SHARE, str(point), "-o", options))
            self.identity = mount_identity(records(), point, mode)
            root = point / self.root_class
            self.assert_mount(root, mode)
            yield root
        finally:
            # Never unmount a different source or an unverified stacked mount.
            rows = records()
            matches = [r for r in rows if r["path"] == str(point)]
            if matches:
                need(self.identity is not None
                     and mount_identity(rows, point, mode) == self.identity,
                     "NAS mount uncertain; preserve namespace state for diagnosis")
                run(("umount", str(point)))
                need(not any(r["path"] == str(point) for r in records()),
                     "NAS unmount not confirmed")
            # Preserve private empty mountpoint as evidence; no deletion.
            self.point, self.mode, self.identity = None, None, None


class InstallationNasMount(NasMount):
    """Separate pre-existing anchor root; never create it or mix with daily sets."""
    root_class = "installation-anchors"
