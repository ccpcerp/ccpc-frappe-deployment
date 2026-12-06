"""Actual SMB publication interruption at two precise durable boundaries.

Hosted fixture only. Fork inherits the isolated mount/network namespaces and
fixture-only NasMount constants. SIGKILL only the exact forked publisher.
Parent owns mount cleanup after verifying exact recorded kernel identity.
Never resume or delete either failed remote set.
"""
import os
import signal
import stat
import time
from pathlib import Path
from unittest.mock import patch
from backup_set import verify
from capture_local import produce
import nas_mount
import publish_nas

def exercise(root,site,target,remote,server_root,adapter,mount):
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert remote=="//127.0.0.1/fixture"
    assert Path("/proc/self/ns/net").readlink()!=Path("/proc/1/ns/net").readlink()
    for phase in ("after-first-copy","after-rename"):
        local,receipt=produce(root/"sets",site,target,"daily",{"target":target},
                              lambda:None,lambda p:p.write_bytes(b"fixture interruption SQL"),verify)
        partial=server_root/(".partial-"+local.name)
        final=server_root/local.name
        assert not partial.exists() and not final.exists()
        readfd,writefd=os.pipe()
        pid=os.fork()
        if pid==0:
            os.close(readfd)
            try:
                original_copy=publish_nas.copy_file
                original_rename=publish_nas.rename_noreplace
                def pause():
                    # Send exact mountpoint and identity before waiting.
                    import json
                    record=json.dumps({"point":str(adapter.point),"identity":adapter.identity}).encode()+b"\n"
                    os.write(writefd,record)
                    while True: signal.pause()
                def copy(src,dst):
                    original_copy(src,dst)
                    if phase=="after-first-copy": pause()
                def rename(src,dst):
                    original_rename(src,dst)
                    if phase=="after-rename": pause()
                with patch.object(publish_nas,"copy_file",copy),patch.object(publish_nas,"rename_noreplace",rename):
                    publish_nas.publish(local,receipt,mount,adapter.assert_mount)
                os._exit(9)
            except BaseException:
                os._exit(10)
        os.close(writefd)
        point=None
        try:
            import select,json
            ready,_,_=select.select([readfd],[],[],20)
            assert ready,"Publisher boundary timeout"
            raw=os.read(readfd,4096)
            assert raw.endswith(b"\n"),"Publisher failed before boundary"
            record=json.loads(raw)
            point=Path(record["point"])
            assert point.parent==root/"mounts" and point.name.startswith("nas-backup-")
            assert tuple(record["identity"])==nas_mount.mount_identity(nas_mount.records(),point,"rw")
            os.kill(pid,signal.SIGKILL)
            _,status=os.waitpid(pid,0)
            pid=None
            assert os.WIFSIGNALED(status) and os.WTERMSIG(status)==signal.SIGKILL
            # Exact fixture mount survived publisher death. No lazy unmount,
            # no unrelated mounts, no mutation of remote backup contents.
            assert tuple(record["identity"])==nas_mount.mount_identity(nas_mount.records(),point,"rw")
            nas_mount.run(("umount",str(point)))
            assert not any(r["source"]==remote for r in nas_mount.records())
            point=None
            if phase=="after-first-copy":
                assert partial.is_dir() and not final.exists()
                assert len(list(partial.iterdir()))==1
                assert not (partial/"COMPLETE").exists()
            else:
                assert final.is_dir() and not partial.exists()
                assert verify(final,target)==receipt
            before={p.name:(p.stat().st_size,p.stat().st_mtime_ns) for p in (partial if partial.exists() else final).iterdir()}
            try:
                publish_nas.publish(local,receipt,mount,adapter.assert_mount)
            except RuntimeError as e:
                assert "already present" in str(e),str(e)
            else:
                raise AssertionError("Interrupted publication automatically replayed")
            after={p.name:(p.stat().st_size,p.stat().st_mtime_ns) for p in (partial if partial.exists() else final).iterdir()}
            assert before==after and verify(local,target)==receipt
            print("PASS: Actual SMB publisher SIGKILL "+phase+"; original local and remote state preserved, replay denied",flush=True)
        finally:
            os.close(readfd)
            if pid is not None:
                os.kill(pid,signal.SIGKILL)
                os.waitpid(pid,0)
            # On uncertain evidence leave fixture namespace to disappear
            # on process exit rather than unmount an unverified target.
