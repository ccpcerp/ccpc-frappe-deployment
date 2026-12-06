"""Actual disposable ext4 copy, mount, RO and pre-admission reversal in CI.
Only a newly created regular image in private tmp; no LVM or existing device.
No Docker, actual production data, fstab or host namespace changes.
"""
import errno
import os
from pathlib import Path
import subprocess
import tempfile
from boot_evidence import verify_boot_mount
from filesystem_release import observe as observe_release,verify as verify_release
from boot_identity import digest
from writer_observation import verify as verify_writers,observe as observe_writers
from sites_storage_review import (compare,dev,snapshot,verify_mount,rollback_decision,
    installation_review,original_evidence,review_digest,INSTALL_PHASES)

def run(*args):
    return subprocess.run(args,check=True,capture_output=True,timeout=30).stdout

def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    assert Path("/proc/self/ns/mnt").readlink()!=Path("/proc/1/ns/mnt").readlink()
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        f=row.split()
        assert not any(x.startswith("shared:") for x in f[6:f.index("-")])
    with tempfile.TemporaryDirectory(prefix="ccpc-sites-ext4-ci-") as tmp:
        p=Path(tmp); source=p/"sites"; source.mkdir()
        private=p/"rollback"; private.mkdir(mode=0o700)
        old=private/"original"; staging=p/"stage"; staging.mkdir()
        (source/"ccpcerp.local/public/files").mkdir(parents=True)
        f=source/"ccpcerp.local/public/files/attachment"
        f.write_bytes(b"synthetic attachment")
        f.chmod(0o640)
        os.chown(f,1000,1000)
        os.setxattr(f,"user.ccpc",b"fixture")
        os.link(f,source/"hardlink")
        (source/"assets").symlink_to("/home/frappe/frappe-bench/apps/assets")
        (source/"common_site_config.json").write_text('{"fixture":true}')
        # Explicit sub-second mtime on files, directories and symlinks.
        for name in (".","assets","hardlink","ccpcerp.local"):
            os.utime(source/name,ns=(1700000000123456789,1700000000123456789),follow_symlinks=False)
        before=snapshot(source)
        original=original_evidence(source)
        image=p/"fresh.img"
        with image.open("xb") as out: out.truncate(64*1024**2)
        run("mkfs.ext4","-q","-F",str(image))
        uuid=run("blkid","-p","-s","UUID","-o","value",str(image)).decode().strip()
        assert uuid
        def verify_image_mount(point,mode):
            loop=run("findmnt","-n","--mountpoint",str(point),"-o","SOURCE").decode().strip()
            assert loop.startswith("/dev/loop")
            backing=run("losetup","--noheadings","--output","BACK-FILE",loop).decode().strip()
            assert backing==str(image)
            assert run("blkid","-p","-s","UUID","-o","value",loop).decode().strip()==uuid
            d=dev(point)
            verify_mount(point,d,protected,mode)
            return d
        protected=dev(source)
        protected_paths=(Path("/"),p)
        def reject(check):
            try:
                check()
            except RuntimeError:
                return
            raise AssertionError("Unsafe boot mount accepted")
        run("mount","-t","ext4","-o","loop,nosuid,nodev",str(image),str(staging))
        mounted=staging
        try:
            d=verify_image_mount(staging,"rw")
            plan=dict(schema=1,sites=str(source),retained=str(old),original=original,
                      device=d,protected=protected)
            pin=review_digest(plan)
            def review(n):
                phases=list(INSTALL_PHASES[:n])
                return installation_review(plan,pin,phases,review_digest({"plan":pin,"phases":phases}),
                        all_apps_held=True,new_writes_excluded=True)
            assert review(1)["action"]=="REVIEW_ORIGINAL_PATH_RESUME"
            # Only the empty mkfs-created directory in this fresh fixture.
            (staging/"lost+found").rmdir()
            run("rsync","-aHAX","--numeric-ids","--modify-window=-1",str(source)+"/",str(staging)+"/")
            try:
                assert compare(source,staging)["verified"]
            except Exception:
                # Synthetic names/attribute categories only; never real data.
                a,ah=snapshot(source); b,bh=snapshot(staging)
                print("FIXTURE DIFF:", "missing", sorted(set(a)-set(b)), "extra", sorted(set(b)-set(a)),
                      "different", [(k,[i for i,(x,y) in enumerate(zip(a[k][1],b[k][1])) if x!=y])
                                    for k in sorted(a.keys()&b.keys()) if a[k]!=b[k]],
                      "hardlinks_equal",ah==bh,flush=True)
                raise
            os.setxattr(staging/"hardlink","user.ccpc",b"changed")
            try:
                compare(source,staging)
            except RuntimeError:
                pass
            else:
                raise AssertionError("Changed metadata accepted")
            os.setxattr(staging/"hardlink","user.ccpc",b"fixture")
            assert compare(source,staging)["verified"]
            print("PASS: Actual ext4 copy verified bytes, permissions, ownership, links and xattrs",flush=True)
            # Private fixture only; real switch requires reviewed writer hold.
            run("umount",str(staging)); mounted=None
            source.rename(old)
            source.mkdir(mode=0o000)
            try:
                verify_mount(source,d,protected,"rw")
            except RuntimeError:
                pass
            else:
                raise AssertionError("Underlying fallback accepted")
            run("mount","-t","ext4","-o","loop,nosuid,nodev",str(image),str(source))
            mounted=source
            d=verify_image_mount(source,"rw")
            assert compare(old,source)["verified"]
            loop=run("findmnt","-n","--mountpoint",str(source),"-o","SOURCE").decode().strip()
            assert verify_boot_mount(source,loop,protected_paths,uuid)==d
            # A real host-root child shares the enrolled mount namespace.
            import sys
            from storage_identity import process_identity, verify_host_namespaces
            identity=process_identity(os.getpid())
            assert verify_host_namespaces(source,d,protected,(identity,))
            scope=observe_release(source,p,"ext4",[list(identity)],"rw")
            release_pin=digest(scope)
            assert verify_release(scope,release_pin)["readwrite_observed"]
            stale=(identity[0],identity[1]+1,*identity[2:])
            reject(lambda:verify_host_namespaces(source,d,protected,(stale,)))
            # Child has a separate private mount namespace with sites absent.
            code=("import subprocess,sys; subprocess.run(['umount',sys.argv[1]],"
                  "check=True); print('READY',flush=True); sys.stdin.read()")
            child=subprocess.Popen(("unshare","--mount","--propagation","private",
                                    sys.executable,"-B","-c",code,str(source)),
                                   stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                   text=True)
            try:
                import select
                assert select.select([child.stdout],[],[],10)[0], "Child readiness timeout"
                assert child.stdout.readline().strip()=="READY"
                reject(lambda:verify_host_namespaces(source,d,protected,
                                                    (process_identity(child.pid),)))
                assert verify_host_namespaces(source,d,protected,(identity,))
                reject(lambda:observe_release(source,p,"ext4",
                          [list(process_identity(child.pid))],"rw"))
            finally:
                child.communicate(timeout=10)
                assert child.returncode==0
            print("PASS: Actual namespace mount accepted; stale PID receipt and private missing mount rejected",flush=True)
            wrong="00000000-0000-0000-0000-000000000000"
            assert wrong!=uuid
            reject(lambda:verify_boot_mount(source,loop,protected_paths,wrong))
            reject(lambda:verify_boot_mount(source,loop,protected_paths+(source,),uuid))
            run("mount","-o","remount,ro",str(source))
            reject(lambda:verify_boot_mount(source,loop,protected_paths,uuid))
            verify_image_mount(source,"ro")
            assert verify_release(scope,release_pin,"ro")["readonly_observed"]
            reject(lambda:verify_release(scope,release_pin))
            try:
                (source/"common_site_config.json").write_bytes(b"bad")
            except OSError as e:
                assert e.errno==errno.EROFS
            else:
                raise AssertionError("RO write allowed")
            run("mount","-o","remount,rw",str(source))
            verify_image_mount(source,"rw")
            assert verify_boot_mount(source,loop,protected_paths,uuid)==d
            print("PASS: Actual boot verifier accepted ext4 block UUID, rejected wrong UUID, shared device and RO mount",flush=True)
            assert snapshot(source)==before
            assert verify_release(scope,release_pin)["readwrite_observed"]
            # Actual enrolled child: read-only, writable, and shared writable
            # mapping after closing its original descriptor. All disposable.
            import select
            writer_file=source/"writer-fixture"
            writer_file.write_bytes(b"x"*4096)
            # libc mmap retains no duplicate descriptor (unlike Python mmap).
            code=("import os,sys,ctypes; mode=sys.argv[1]; "
                  "fd=os.open(sys.argv[2],os.O_RDONLY if mode=='read' else os.O_RDWR); "
                  "lib=ctypes.CDLL(None,use_errno=True); "
                  "lib.mmap.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_long]; "
                  "lib.mmap.restype=ctypes.c_void_p; "
                  "mapping=lib.mmap(None,4096,3,1,fd,0) if mode=='map' else None; "
                  "assert mode!='map' or mapping not in (None,ctypes.c_void_p(-1).value); "
                  "os.close(fd) if mode=='map' else None; "
                  "print('READY',flush=True); sys.stdin.read()")
            for mode in ("read","write","map"):
                worker=subprocess.Popen((sys.executable,"-B","-c",code,mode,str(writer_file)),
                      stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
                try:
                    assert select.select([worker.stdout],[],[],10)[0]
                    assert worker.stdout.readline().strip()=="READY"
                    writer_scope=dict(schema=1,filesystem=release_pin,
                                       processes=[list(process_identity(worker.pid))])
                    writer_pin=digest(writer_scope)
                    import time
                    target=tuple(map(int,d.split(":")))
                    observed=observe_writers(writer_scope["processes"],target,time.monotonic()+5)
                    fd_count=sum(fd for _,threads in observed for _,fd,maps in threads)
                    map_count=sum(maps for _,threads in observed for _,fd,maps in threads)
                    if mode=="map":
                        assert fd_count==0 and map_count>0, "Mapping-only fixture not isolated"
                    elif mode=="write":
                        assert fd_count>0 and map_count==0
                    else:
                        assert fd_count==map_count==0
                    if mode=="read":
                        checked=verify_writers(writer_scope,writer_pin,scope,release_pin)
                        assert checked["writable_handles_absent_in_observations"]
                        assert not checked["writers_independently_excluded"]
                    else:
                        try:
                            verify_writers(writer_scope,writer_pin,scope,release_pin)
                        except RuntimeError as e:
                            assert str(e)=="Writable descriptor or shared writable mapping present",str(e)
                        else:
                            raise AssertionError("Live writer accepted")
                finally:
                    worker.communicate(timeout=10)
                    assert worker.returncode==0
            writer_file.unlink()
            # Restore original directory mtime before later tree comparison.
            os.utime(source,ns=(1700000000123456789,1700000000123456789))
            assert snapshot(source)==before
            print("PASS: Actual read-only handle accepted; writable descriptor and mapping-only writer independently denied",flush=True)
            # Same filesystem/contents but an alternate mount instance.
            # Keep the original mounted so the kernel cannot reuse its ID.
            alias=p/"replacement"; alias.mkdir()
            run("mount","--bind",str(source),str(alias))
            try:
                reject(lambda:verify_release(scope,release_pin))
            finally:
                run("umount",str(alias))
            assert verify_release(scope,release_pin)["readwrite_observed"]
            # Pin a wrong mount ID even though all other evidence matches.
            wrong_scope=dict(scope,mount=[scope["mount"][0]+1,scope["mount"][1]])
            reject(lambda:verify_release(wrong_scope,digest(wrong_scope)))
            print("PASS: Independent ext4 release scope, RO denial, alias and wrong mount ID rejection",flush=True)
            print("PASS: Dedicated ext4 mount at exact sites path, missing mount rejected, RO write blocked",flush=True)
            decision=rollback_decision(phase="MOUNTED_VERIFIED",original_verified=True,mount_verified=True,
                         all_apps_held=True,admission_attempted=False,new_writes_excluded=True)
            assert decision["action"]=="REVIEW_PRE_ADMISSION_REVERSAL"
            assert review(3)["action"]=="INSPECT_ACTUAL_MOUNT_AND_PATHS"
            checked=review(4)
            assert checked["original_bytes_verified"] and checked["mount_verified"] and not checked["authorized"]
            assert review(5)["action"]=="HOLD_RECONCILE_CURRENT_DATA_NO_STALE_ROLLBACK"
            (source/"common_site_config.json").write_bytes(b"changed")
            reject(lambda:review(4))
            # Restore the synthetic file's original bytes and metadata before reversal.
            run("rsync","-aHAX","--numeric-ids","--modify-window=-1",str(old)+"/",str(source)+"/")
            assert review(4)["action"]=="REVIEW_PRE_ADMISSION_REVERSAL"
            print("PASS: Exact original inode and tree, mounted copy and phase-bound reversal; changed copy and post-admission rollback denied",flush=True)
            run("umount",str(source));mounted=None
            source.rmdir()
            old.rename(source)
            assert snapshot(source)==before
            print("PASS: Pre-admission reversal restored original tree; new filesystem image retained in fixture",flush=True)
        finally:
            if mounted is not None:
                run("umount",str(mounted))

if __name__=="__main__": main()
