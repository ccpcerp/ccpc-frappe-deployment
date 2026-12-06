"""Hosted private namespace: combined actual DB + filesystem capture proof.
Only synthetic data, network-none MariaDB, temporary tmpfs. App lifecycle and
NAS are synthetic adapters; no live ERPNext or production operation.
"""
import os
import errno
import shutil
import tempfile
from datetime import date
from pathlib import Path
from backup_set import verify, verify_pair
from capture_local import produce
from attachment_write_barrier import verify_readonly
from recurring_capture import execute
from test_recurring_capture import Adapter, IDS, TARGET
import re
import subprocess
import time
from db_write_barrier import GlobalReadLock, BarrierError
from fixture_db_ready import await_fixture
from barrier_release import verify_db_release
from boot_identity import digest,profile
from boot_evidence import kernel_boot_id
from runtime_inspector import docker_rows
from filesystem_release import observe as observe_release,verify as verify_release
from storage_identity import process_identity


def call(*a,timeout=20,check=True):
    return subprocess.run(a,capture_output=True,timeout=timeout,check=check)


def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.environ["GITHUB_RUN_ID"].isdigit()
    assert os.geteuid()==0 and Path("/proc/self/ns/mnt").readlink()!=Path("/proc/1/ns/mnt").readlink()
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        f=row.split()
        assert not any(x.startswith("shared:") for x in f[6:f.index("-")])
    name="ccpc-integrated-ci-"+os.environ["GITHUB_RUN_ID"]
    base=("docker","--host","unix:///var/run/docker.sock")
    cid=call(*base,"run","-d","--restart=no","--network","none","--name",name,"--label","ccpc.fixture=db-write-barrier",
             "--tmpfs","/var/lib/mysql","-e","MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1","mariadb:11.8",
             timeout=120).stdout.decode().strip()
    assert re.fullmatch("[0-9a-f]{64}",cid)
    import json
    o=json.loads(call(*base,"inspect",cid).stdout)[0]
    assert o["Id"]==cid and o["Name"]=="/"+name and o["Config"]["Labels"]["ccpc.fixture"]=="db-write-barrier"
    assert o["HostConfig"]["NetworkMode"]=="none" and not o["HostConfig"].get("PortBindings")
    assert all(m["Type"]=="tmpfs" for m in o["Mounts"])
    client=base+("exec","-i",cid,"mariadb","--protocol=socket","-uroot","--skip-reconnect",
                 "--batch","--skip-column-names","--unbuffered")
    def sql(statement,check=True):
        return call(*client,"-e",statement,check=check,timeout=15)
    version=await_fixture(call,base,cid,sql)
    print("Synthetic MariaDB image:",o["Image"],"version:",version,flush=True)
    sql("CREATE DATABASE ccpc_fixture; CREATE TABLE ccpc_fixture.proof (id INT PRIMARY KEY); INSERT INTO ccpc_fixture.proof VALUES(1)")
    with tempfile.TemporaryDirectory(prefix="ccpc-combined-ci-") as tmp:
        parent=Path(tmp)
        dataset=parent/"dataset"
        dataset.mkdir()
        call("mount","-t","tmpfs","-o","size=8m,nosuid,nodev,noexec","tmpfs",str(dataset))
        try:
            def device(p):
                d=p.stat().st_dev
                return "%d:%d"%(os.major(d),os.minor(d))
            d,protected=device(dataset),device(parent)
            file_scope=observe_release(dataset,parent,"tmpfs",[list(process_identity(os.getpid()))],"rw",synthetic=True)
            file_pin=digest(file_scope)
            site=dataset/"ccpcerp.local"
            for folder in ("public","private"):
                p=site/folder/"files"
                p.mkdir(parents=True)
                (p/"proof.txt").write_bytes(("synthetic "+folder).encode())
            (site/"site_config.json").write_text('{"encryption_key":"fixture-only"}')
            (dataset/"common_site_config.json").write_text("{}")
            runs=parent/"runs"
            runs.mkdir(mode=0o700)
            maintenance=parent/"lock"
            maintenance.touch(mode=0o600)
            copy_root=parent/"synthetic-copy"
            copy_root.mkdir(mode=0o700)

            class RealBarriers(Adapter):
                def __init__(self):
                    super().__init__()
                    self.session=GlobalReadLock(client)
                def acquire_db(self):
                    self.session.acquire()
                    self.db=True
                    current=docker_rows("container",(cid,))[cid]
                    state=current["State"]
                    self.release_scope=dict(schema=1,container=cid,profile=profile(current,cid,True),
                       boot_id=kernel_boot_id(),pid=state["Pid"],started_at=state["StartedAt"],
                       connection_id=self.session.connection_id)
                    self.release_pin=digest(self.release_scope)
                    try:
                        verify_db_release(self.release_scope,self.release_pin)
                    except RuntimeError as e:
                        assert str(e)=="Exact DB lock session still present", str(e)
                    else:
                        raise AssertionError("Active lock session accepted as released")
                def check_db(self):
                    self.session.check()
                def acquire_files(self):
                    call("mount","-o","remount,ro",str(dataset))
                    self.files=True
                    self.check_files()
                def check_files(self):
                    verify_readonly(dataset,d,protected,synthetic=True)
                    assert verify_release(file_scope,file_pin,"ro",synthetic=True)["readonly_observed"]
                def release_files(self):
                    self.check_files()
                    call("mount","-o","remount,rw",str(dataset))
                    self.files=False
                def check_files_released(self):
                    assert verify_release(file_scope,file_pin,synthetic=True)["readwrite_observed"]
                    # Actual write, not just command success; only synthetic fixture.
                    (dataset/"rw-proof").write_bytes(b"writable")
                def release_db(self):
                    if self.session.held:
                        self.session.release()
                    else:
                        self.session.abort()
                    self.db=False
                def check_db_released(self):
                    assert self.session.connection_id is not None
                    observed=verify_db_release(self.release_scope,self.release_pin)
                    assert observed["specific_session_absent"] and not observed["all_barriers_clear"]
                    sql("SET SESSION lock_wait_timeout=1; UPDATE ccpc_fixture.proof SET id=id WHERE id=1")

            def capture(root,quiet):
                quiet()
                blocked=sql("SET SESSION lock_wait_timeout=1; INSERT INTO ccpc_fixture.proof VALUES(999)",False)
                assert blocked.returncode!=0 and b"ERROR 1205" in blocked.stderr
                try:
                    (site/"public/files/proof.txt").write_bytes(b"bad")
                except OSError as e:
                    assert e.errno==errno.EROFS
                else:
                    raise AssertionError("Filesystem writer admitted")
                def dump(path):
                    r=call(*base,"exec",cid,"mariadb-dump","--protocol=socket","-uroot","--skip-lock-tables",
                           "--quick","--routines","--events","--triggers","--databases","ccpc_fixture",timeout=15)
                    assert b"INSERT INTO" in r.stdout
                    path.write_bytes(r.stdout)
                return produce(root,site,TARGET,"daily",{"target":TARGET,"fixture":True},quiet,dump,verify)

            published=[]
            def publish(path,receipt):
                assert adapter.ingress and not adapter.db and not adapter.files
                dest=copy_root/path.name
                shutil.copytree(path,dest)
                result=verify_pair(path,dest,TARGET)
                published.append(dest)
                return result

            adapter=RealBarriers()
            result=execute(IDS,TARGET,date(2026,12,5),maintenance,runs,adapter,capture,publish)
            assert result["status"]=="COMPLETE" and len(published)==1
            import gzip
            import tarfile
            with gzip.open(published[0]/"database.sql.gz","rb") as f:
                assert b"INSERT INTO" in f.read()
            for folder in ("public","private"):
                with tarfile.open(published[0]/(folder+"-files.tar")) as f:
                    assert f.extractfile("files/proof.txt").read()==("synthetic "+folder).encode()
            print("PASS: Actual simultaneous DB/files write exclusion, native dump, both attachment archives and verified five-artifact set; releases before synthetic public resume and copy",flush=True)

            from test_restore_capture_actual import exercise as restore_copy
            restore_copy(call,base,cid,o["Image"],published[0],verify(published[0],TARGET),parent/"restored-fixture")
            assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"1"
            adapter=RealBarriers()
            def interrupted(root,quiet):
                # Produce an apparently complete set, then destroy the exact
                # synthetic lock session before the coordinator final check.
                pair=capture(root,quiet)
                sql("KILL CONNECTION "+str(adapter.session.connection_id))
                return pair
            result=execute(IDS,TARGET,date(2026,12,6),maintenance,runs,adapter,interrupted,publish)
            assert result["status"]=="CAPTURE_FAILED_PUBLIC_RESUMED" and result["alert_required"]
            assert adapter.ingress and len(published)==1
            failed=runs/"daily-2026-12-06"
            assert not (failed/"local-verified.json").exists()
            assert len(list((failed/"candidate-quarantine").iterdir()))==1
            assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"1"
            print("PASS: Actual lost DB lock after complete artifact creation rejected candidate; independently proven releases allowed synthetic service recovery; no second copy",flush=True)
            quiet=verify_db_release(adapter.release_scope,adapter.release_pin,quiet=True)
            assert quiet["strict_quiet_observed"] and not quiet["writers_independently_excluded"]
            # A different live lock session must not be mistaken for complete quiet.
            with GlobalReadLock(client):
                assert verify_db_release(adapter.release_scope,adapter.release_pin)["specific_session_absent"]
                try:
                    verify_db_release(adapter.release_scope,adapter.release_pin,quiet=True)
                except RuntimeError as e:
                    assert str(e)=="Other database sessions present", str(e)
                else:
                    raise AssertionError("Unrelated session accepted as quiet")
            assert verify_db_release(adapter.release_scope,adapter.release_pin,quiet=True)["strict_quiet_observed"]
            print("PASS: Independent exact DB epoch and PROCESS privilege, active lock rejection, release and other-session quiet denial",flush=True)
        finally:
            # Dedicated disposable CI mount only; no host remount.
            call("umount",str(dataset))
    # Explicit TERM only to this exact disposable fixture; hosted VM is ephemeral.
    call(*base,"kill","--signal=TERM",cid)
    end=time.monotonic()+30
    while time.monotonic()<end:
        s=json.loads(call(*base,"inspect",cid).stdout)[0]["State"]
        if not s["Running"]:
            assert not s["OOMKilled"] and s["ExitCode"] in (0,143)
            print("PASS: Synthetic database stopped",flush=True)
            return
        time.sleep(1)
    raise RuntimeError("Synthetic database exit timeout")


if __name__=="__main__":
    main()
