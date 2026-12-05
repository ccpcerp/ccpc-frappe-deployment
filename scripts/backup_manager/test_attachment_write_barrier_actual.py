"""Hosted runner only; actual kernel filesystem write exclusion on tmpfs.

Must run as root in a NEW PRIVATE mount namespace. No host/production
storage or real attachments; no network. All mount mutations confined to
fresh temp fixture paths. This tests superblock semantics, not production
ext4/XFS mount configuration or adoption.
"""
import errno
import os
from pathlib import Path
import subprocess
import tempfile
from attachment_write_barrier import verify_readonly,BoundaryError


def device(p):
    d=p.stat().st_dev
    return "%d:%d"%(os.major(d),os.minor(d))


def run(*a):
    subprocess.run(a,check=True,timeout=15,capture_output=True)


def denied(p):
    try:
        p.write_bytes(b"must not write")
    except OSError as e:
        assert e.errno==errno.EROFS, "Not a kernel read-only rejection"
    else:
        raise AssertionError("Write unexpectedly allowed")


def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    assert Path("/proc/self/ns/mnt").readlink()!=Path("/proc/1/ns/mnt").readlink()
    # unshare --propagation private must leave no shared propagation group.
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        fields=row.split()
        assert not any(x.startswith("shared:") for x in fields[6:fields.index("-")])
    with tempfile.TemporaryDirectory(prefix="ccpc-fs-ci-") as tmp:
        parent=Path(tmp)
        root=parent/"dataset"
        alias=parent/"alias"
        root.mkdir()
        alias.mkdir()
        mounted=False
        bound=False
        try:
            run("mount","-t","tmpfs","-o","size=8m,nosuid,nodev,noexec","tmpfs",str(root))
            mounted=True
            (root/"attachment").write_bytes(b"synthetic original")
            run("mount","--bind",str(root),str(alias))
            bound=True
            d,protected=device(root),device(parent)
            run("mount","-o","remount,bind,ro",str(alias))
            try:
                verify_readonly(alias,d,protected,synthetic=True)
            except BoundaryError:
                pass
            else:
                raise AssertionError("Read-only bind accepted")
            (root/"writer").write_bytes(b"still writable")
            print("PASS: Read-only bind alone rejected; alternate path still writes",flush=True)
            run("mount","-o","remount,bind,rw",str(alias))
            run("mount","-o","remount,ro",str(root))
            verify_readonly(root,d,protected,synthetic=True)
            denied(root/"attachment")
            denied(alias/"attachment")
            denied(root/"new")
            denied(alias/"new")
            assert (root/"attachment").read_bytes()==b"synthetic original"
            print("PASS: Whole filesystem read-only blocks actual writes through both aliases; readable capture",flush=True)
            run("mount","-o","remount,rw",str(root))
            (alias/"attachment").write_bytes(b"resumed")
            assert (root/"attachment").read_bytes()==b"resumed"
            print("PASS: Explicit read-write remount restored writes",flush=True)
        finally:
            if bound:
                run("umount",str(alias))
            if mounted:
                run("umount",str(root))


if __name__=="__main__":
    main()
