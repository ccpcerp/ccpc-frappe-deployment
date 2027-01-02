"""Review-only host-backed singleton claim. No live controller or enrollment.

Trusted controller must authenticate the expected directory and file identity,
bind the exact directory read-only into every candidate, and exclude other
scheduler launch paths. Never recreate, rename or unlink an enrolled lock.
Linux flock is held across direct exec by the inherited file description;
the target must retain it for its complete scheduler lifetime.
"""
import fcntl
import os
import stat


class Busy(RuntimeError):
    pass


def claim(directory, expected):
    if (type(expected) is not tuple or len(expected) != 4
            or any(type(v) is not int or v <= 0 for v in expected)):
        raise ValueError('Invalid expected lock identity')
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    try:
        d = os.fstat(dfd)
        if ((d.st_dev, d.st_ino) != expected[:2] or d.st_uid != 0
                or d.st_gid != 0 or stat.S_IMODE(d.st_mode) != 0o755
                or not os.fstatvfs(dfd).f_flag & os.ST_RDONLY):
            raise RuntimeError('Wrong or writable lock directory')
        fd = os.open('scheduler.lock', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dfd)
        f = os.fstat(fd)
        if ((f.st_dev, f.st_ino) != expected[2:] or not stat.S_ISREG(f.st_mode)
                or f.st_uid != 0 or f.st_gid != 0 or f.st_nlink != 1
                or stat.S_IMODE(f.st_mode) != 0o444):
            raise RuntimeError('Wrong lock file identity')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy('Scheduler singleton already held') from exc
        current = os.stat('scheduler.lock', dir_fd=dfd, follow_symlinks=False)
        visible = os.stat(directory, follow_symlinks=False)
        if ((current.st_dev,current.st_ino) != expected[2:]
                or (visible.st_dev,visible.st_ino) != expected[:2]):
            raise RuntimeError('Lock identity changed during claim')
        os.set_inheritable(fd, True)
        out, fd = fd, None
        return out
    finally:
        if fd is not None:
            os.close(fd)
        os.close(dfd)


def exec_claimed(directory, expected, argv):
    """Direct exec only; no launch via shell or parent that can outlive lock."""
    fd = claim(directory, expected)
    try:
        os.execv(argv[0], argv)
    finally:
        os.close(fd)
