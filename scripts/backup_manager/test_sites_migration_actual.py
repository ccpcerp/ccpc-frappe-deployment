"""Actual isolated ext4 storage-switch component; synthetic hold/anchor custody."""
import os
import subprocess
import select
import sys
import tempfile
from pathlib import Path
import installation_history as history
from sites_migration import execute
from sites_reversal import reverse
from capture_local import syncdir
from sites_storage_review import dev, original_evidence, compare, review_digest


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, timeout=60).stdout.decode().strip()


def denied(fn, message):
    try:
        fn()
    except RuntimeError as e:
        assert message in str(e), str(e)
    else:
        raise AssertionError("Unsafe migration accepted")


def verify_process_views(root, sites, retained, device, protected):
    # Actual private child mount namespace. It emulates the exact mount view
    # contract, not Docker/containerd startup. No host mount propagation.
    from storage_identity import process_identity, verify_container_sites
    dest = root / "container-sites"
    dest.mkdir()
    code = """import subprocess,sys
src,dest,sites=sys.argv[1:]
subprocess.run(("mount","--bind",src,dest),check=True,timeout=15)
subprocess.run(("umount",sites),check=True,timeout=15)
print("READY",flush=True)
sys.stdin.read()
"""
    for source, good in ((retained, False), (sites, True)):
        with subprocess.Popen(("unshare","--mount","--propagation","private",
                               sys.executable,"-B","-c",code,str(source),
                               str(dest),str(sites)),stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as child:
            try:
                assert select.select([child.stdout],[],[],20)[0], "Namespace ready timeout"
                assert child.stdout.readline().strip() == "READY"
                ident = process_identity(child.pid)
                assert ident[3] != process_identity(os.getpid())[3]
                def check():
                    return verify_container_sites(sites,device,protected,dest,(ident,))
                if good:
                    assert check()[0][0] == ident
                    denied(lambda: verify_container_sites(sites,device,protected,dest,
                           ((ident[0],ident[1]+1,ident[2],ident[3]),)),
                           "Container process or namespace changed")
                else:
                    denied(check,"Wrong container sites filesystem")
            finally:
                child.stdin.close()
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
                assert child.returncode == 0
    print("PASS: Actual separate mount namespace rejects retained original and verifies dedicated sites inode",flush=True)


def exercise(failure, reversal_failure=False, first_write=None, nas_root=None):
    with tempfile.TemporaryDirectory(prefix="ccpc-migration-ci-") as temp:
        root = Path(temp)
        sites = root / "sites"
        sites.mkdir()
        work = root / "private"
        work.mkdir(mode=0o700)
        anchors = root / "anchors"
        anchors.mkdir(mode=0o700)
        lock = root / "maintenance.lock"
        lock.touch(mode=0o600)
        f = sites / "attachment"
        f.write_bytes(b"synthetic migration attachment")
        f.chmod(0o640)
        os.chown(f, 1000, 1000)
        os.setxattr(f, "user.ccpc", b"fixture")
        os.link(f, sites / "hardlink")
        (sites / "assets").symlink_to("/synthetic/assets")
        for p in (f, sites / "assets", sites):
            os.utime(p, ns=(1700000000123456789, 1700000000123456789),
                     follow_symlinks=False)
        baseline = original_evidence(sites)
        image = root / "fresh.img"
        with image.open("xb") as out:
            out.truncate(64 * 1024**2)
        run("mkfs.ext4", "-q", "-F", str(image))
        loop = Path(run("losetup", "--find", "--show", str(image)))
        try:
            fsid = run("blkid", "-p", "-s", "UUID", "-o", "value", str(loop))
            s = loop.stat()
            device = "%d:%d" % (os.major(s.st_rdev), os.minor(s.st_rdev))
            plan = dict(schema=1, sites=str(sites), retained=str(work / "original"),
                        original=baseline, device=device, protected=dev(sites))
            hs = dict(schema=1, journal=str(work / "journal"), lock=str(lock),
                      plan=review_digest(plan), attempt="b"*64)
            scope = dict(schema=1, block=str(loop), fs_uuid=fsid,
                         stage=str(work / "stage"), history=hs,
                         history_pin=review_digest(hs))
            pin = review_digest(scope)

            def held():
                # Fixture-only: no application/ingress or remote writer.
                if failure == "after-rename" and (work / "original").exists():
                    raise RuntimeError("fixture held check lost after rename")

            def block_check(block, d, u):
                assert block == loop and d == device and u == fsid
                assert run("losetup", "--noheadings", "--output", "BACK-FILE",
                           str(loop)) == str(image)

            def ack(anchor):
                if failure == "anchor" and anchor["seq"] == 3:
                    return {}
                p = anchors / ("%03d" % anchor["seq"])
                with p.open("xb") as f:
                    f.write(history.encode(anchor))
                    f.flush()
                    os.fsync(f.fileno())
                syncdir(anchors)
                return dict(anchor)

            if nas_root is not None:
                assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
                assert first_write=="success" and not failure and not reversal_failure
                anchors=nas_root/("install-"+scope["history_pin"])
            def anchor_path(seq):
                return anchors/(history.name(seq) if nas_root is not None else "%03d"%seq)
            def invoke(p=pin):
                return execute(scope,p,plan,verify_held=held,verify_block=block_check,
                               **({"nas_custody":True} if nas_root is not None else {"acknowledge":ack}))

            denied(lambda: invoke("0"*64), "Migration scope mismatch")
            assert not (work / "journal").exists()
            if failure:
                denied(invoke, "Independent anchor" if failure == "anchor"
                       else "fixture held check lost")
                assert history.scan(work / "journal", scope["history_pin"])["seq"] == 3
                if failure == "anchor":
                    assert original_evidence(sites) == baseline
                    assert not (work / "original").exists()
                    assert not (anchors / "003").exists()
                else:
                    assert not sites.exists()
                    assert original_evidence(work / "original") == baseline
                    assert (anchors / "003").exists()
                # Neither rerun may progress or restore the original.
                denied(invoke, "Prior migration attempt" if failure == "anchor"
                       else "fixture held check lost")
                print("PASS: Storage switch failure preserved at " + failure, flush=True)
            else:
                result = invoke()
                assert result["status"] == "MOUNTED_VERIFIED_HELD"
                assert not result["admission_authorized"] and not result["deployment_authorized"]
                assert result["anchor"]["seq"] == 4
                assert anchor_path(4).read_bytes() == history.encode(result["anchor"])
                assert compare(work / "original", sites)["verified"]
                assert original_evidence(work / "original") == baseline
                denied(invoke, "Prior migration attempt")
                print("PASS: Actual ext4 guarded copy, durable phase anchors and retained-original path switch", flush=True)
                if not reversal_failure and not first_write:
                    verify_process_views(root, sites, work / "original", device, plan["protected"])
                latest = result["anchor"]
                if first_write:
                    auth=dict(schema=1,history=scope["history_pin"],
                              latest=latest,attempt="d"*64)
                    written=sites/"first-write"
                    def read_latest():
                        return __import__("json").loads((anchors/("005" if (anchors/"005").exists() else "004")).read_bytes())
                    def pre():
                        held()
                        block_check(loop,device,fsid)
                        from sites_storage_review import verify_mount
                        verify_mount(sites,device,plan["protected"],"rw")
                        assert compare(work/"original",sites)["verified"]
                        assert not written.exists()
                    def start():
                        assert anchor_path(5).is_file() and (work/"journal"/"005.json").is_file()
                        if nas_root is not None:
                            assert anchor_path(5).read_bytes()==(history.encode(
                                history.scan(work/"journal",scope["history_pin"])))
                        code="import pathlib,sys; pathlib.Path(sys.argv[1]).write_bytes(b'first synthetic application write')"
                        run(sys.executable,"-B","-c",code,str(written))
                    def started():
                        assert written.read_bytes()==b"first synthetic application write"
                    def no_failure():
                        raise AssertionError("Unexpected fixture hold callback")
                    def authorize():
                        return history.first_write(hs,scope["history_pin"],auth,review_digest(auth),
                            verify_pre_start=pre,start_apps=start,verify_started=started,
                            hold_on_failure=no_failure,
                            **({"nas_custody":True} if nas_root is not None else
                               {"read_anchor":read_latest,
                                "acknowledge":ack if first_write=="success" else lambda a:a}))
                    if first_write=="success":
                        receipt=authorize()
                        assert receipt["anchor"]["seq"]==5 and not receipt["public_authorized"]
                        assert written.exists()
                    else:
                        denied(authorize,"Independent latest anchor mismatch")
                        assert not written.exists() and not (anchors/"005").exists()
                        assert compare(work/"original",sites)["verified"]
                    assert history.scan(work/"journal",scope["history_pin"])["seq"]==5
                    denied(authorize,"anchor mismatch")
                    rs=dict(schema=1,migration=pin,latest=latest,
                            attempt=str(history.reversal_paths(work/"journal")[0]),
                            placeholder=str(history.reversal_paths(work/"journal")[1]))
                    denied(lambda: reverse(rs,review_digest(rs),scope,pin,plan,latest,
                           verify_held=held,verify_block=block_check,acknowledge=lambda a:a),
                           "anchor mismatch")
                    assert original_evidence(work/"original")==baseline
                    print("PASS: Actual ext4 first-write gate "+first_write+"; phase5 denies stale reversal and replay",flush=True)
                    if nas_root is not None:
                        assert sorted(p.name for p in anchors.iterdir())==[history.name(i) for i in range(1,6)]
                        print("PASS: Actual ext4 migration and first write with encrypted private NAS custody phases1-5",flush=True)
                    return
                attempt, placeholder = history.reversal_paths(work / "journal")
                rs = dict(schema=1, migration=pin, latest=latest,
                          attempt=str(attempt), placeholder=str(placeholder))
                bad = dict(rs, attempt=str(work / "arbitrary"))
                denied(lambda: reverse(bad, review_digest(bad), scope, pin, plan, latest,
                                       verify_held=held, verify_block=block_check,
                                       acknowledge=lambda receipt: receipt),
                       "fixed custody paths")
                rp = review_digest(rs)

                def reverse_ack(receipt):
                    q = anchors / "reversal.json"
                    with q.open("xb") as out:
                        out.write(history.encode(receipt))
                        out.flush()
                        os.fsync(out.fileno())
                    syncdir(anchors)
                    return dict(receipt)

                def reverse_now(ack=reverse_ack, anchor=latest):
                    return reverse(rs, rp, scope, pin, plan, anchor,
                                   verify_held=held, verify_block=block_check,
                                   acknowledge=ack)

                denied(lambda: reverse_now(anchor=dict(latest, seq=5)),
                       "Reversal requires exact pre-admission")
                # Deliberate synthetic data drift denies reversal before any
                # attempt journal or path change. Restore exact bytes/mtime
                # solely to continue this isolated test.
                copied = sites / "attachment"
                original = copied.read_bytes()
                st = copied.stat()
                copied.write_bytes(b"new writes")
                denied(reverse_now, "Sites copy differs")
                assert not attempt.exists()
                copied.write_bytes(original)
                os.utime(copied, ns=(st.st_atime_ns, st.st_mtime_ns))
                assert compare(work / "original", sites)["verified"]
                if reversal_failure:
                    def bad_ack(receipt):
                        receipt["phase"] = "WRONG"
                        return receipt
                    denied(lambda: reverse_now(ack=bad_ack), "Reversal anchor not acknowledged")
                    assert (attempt / "001-attempted.json").is_file()
                    assert not placeholder.exists()
                    assert compare(work / "original", sites)["verified"]
                    denied(lambda: history.advance(hs, scope["history_pin"], latest,
                                                  "ADMISSION_ATTEMPTED"), "Prior reversal")
                    denied(reverse_now, "Prior reversal")
                    print("PASS: Actual rejected reversal acknowledgment preserves mount and blocks admission/replay", flush=True)
                    return
                reversed_result = reverse_now()
                assert reversed_result["status"] == "ORIGINAL_RESTORED_HELD"
                assert reversed_result["dedicated_filesystem_retained"]
                assert not reversed_result["admission_authorized"]
                assert original_evidence(sites) == baseline
                assert not (work / "original").exists()
                assert placeholder.is_dir()
                denied(lambda: history.advance(hs, scope["history_pin"], latest,
                                              "ADMISSION_ATTEMPTED"), "Prior reversal")
                denied(reverse_now, "Prior reversal attempt")
                # Read-only remount of disposable copied data verifies it
                # was preserved independently of the restored original.
                run("mount", "-t", "ext4", "-o", "ro,nosuid,nodev",
                    str(loop), str(work / "stage"))
                assert compare(sites, work / "stage")["verified"]
                run("umount", str(work / "stage"))
                print("PASS: Actual explicit pre-admission reversal; changed data, advanced anchor and replay denied; migrated data preserved", flush=True)
        finally:
            # Only the disposable fixture's own exact loop mount and image.
            from sites_migration import mounts
            for m in mounts():
                if m.point in (sites, work / "stage") and m.device == device:
                    run("umount", str(m.point))
            run("losetup", "-d", str(loop))


if __name__ == "__main__":
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.geteuid() == 0
    assert Path("/proc/self/ns/mnt").readlink() != Path("/proc/1/ns/mnt").readlink()
    assert not any("shared:" in x or "master:" in x for x in
                   Path("/proc/self/mountinfo").read_text().splitlines())
    for failure in (None, "anchor", "after-rename"):
        exercise(failure)
    exercise(None, reversal_failure=True)
    exercise(None, first_write="success")
    exercise(None, first_write="missing-readback")
