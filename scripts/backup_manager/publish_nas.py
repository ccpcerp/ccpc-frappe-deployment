"""Verified publication to a separately mounted backup share, library only.

Mount adapter is deliberately not supplied: it must enforce a private mount
namespace, exact CIFS source, credentials custody, unique mount lifetime,
approved remote directory, sole writer and separate RO remount. Never fall
back to a local directory. No pruning or overwrite, including on failure.
"""
import ctypes
import os
from pathlib import Path
import re
import shutil
import stat

from backup_set import FILES, verify
from capture_local import private_dir, syncdir


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def rename_noreplace(source, dest):
    # No fallback to ordinary rename (which could replace an existing set).
    libc = ctypes.CDLL(None, use_errno=True)
    fn = libc.renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(-100, os.fsencode(source), -100, os.fsencode(dest), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, "Atomic no-replace NAS publication failed")


def copy_file(src, dst):
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as inp:
        need(stat.S_ISREG(os.fstat(inp.fileno()).st_mode), "Nonregular source")
        with dst.open("xb") as out:
            shutil.copyfileobj(inp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())


def publish(local, receipt, mount, assert_mount):
    """Caller holds shared operational lock and provides reviewed mount adapter.

    mount(mode) -> context manager yielding the approved remote backup root.
      Must successfully unmount on exit; separate RW/RO lifetimes, no aliases,
      no mount propagation, no other writer, no local fallback.
    assert_mount(root, mode) -> mount identity; rechecks source/type/options,
      approved path and active mount ownership, raises on mismatch.
    Return receipt only after a fresh RO mount and verified unmount.
    """
    local = Path(local)
    private_dir(local.parent)
    private_dir(local)
    target = receipt["target"]
    first = verify(local, target, receipt["manifest"])
    need(first == receipt, "Local receipt mismatch")
    run = receipt["run_id"]
    need(re.fullmatch("[0-9a-f]{32}", run) and local.name == run,
         "Local set path mismatch")
    members = sorted(FILES) + ["manifest.json", "COMPLETE"]

    with mount("rw") as root:
        root = Path(root)
        identity = assert_mount(root, "rw")
        need(identity is not None and stat.S_ISDIR(root.lstat().st_mode)
             and local.stat().st_dev != root.stat().st_dev,
             "NAS mount or independence not established")

        def guard():
            need(assert_mount(root, "rw") == identity, "RW mount identity changed")

        guard()
        final = root / run
        partial = root / (".partial-" + run)
        need(not os.path.lexists(final) and not os.path.lexists(partial),
             "NAS run already present; preserve state")
        partial.mkdir(mode=0o700)
        syncdir(root)
        for name in members:
            guard()
            copy_file(local / name, partial / name)
        guard()
        need(verify(partial, target, first["manifest"]) == first,
             "NAS staging verification failed")
        need(verify(local, target, first["manifest"]) == first,
             "Local set changed during publication")
        syncdir(partial)
        guard()
        rename_noreplace(partial, final)
        syncdir(root)
        guard()
        need(verify(final, target, first["manifest"]) == first,
             "Published NAS set mismatch")

    with mount("ro") as root:
        root = Path(root)
        identity = assert_mount(root, "ro")
        need(identity is not None and stat.S_ISDIR(root.lstat().st_mode)
             and local.stat().st_dev != root.stat().st_dev,
             "RO mount or independence not established")
        need(verify(root / run, target, first["manifest"]) == first,
             "Independent NAS readback mismatch")
        need(assert_mount(root, "ro") == identity, "RO mount identity changed")
    return first
