"""Real Docker restart and epoch rejection on disposable hosted runner.

Uses already pulled MariaDB image only as a tiny shell-process fixture.
No MariaDB business data, published ports, privileged containers or server access.
"""
import json
import os
import subprocess
import time
import uuid
import tempfile
from pathlib import Path
from runtime_binding import Binding, make_enrollment, enroll
from boot_identity import digest
from boot_review import execute as boot_execute
from hold_resume import exclusive_lock
from boot_identity import profiles,verify_permanent,data_epoch,verify_epoch
from boot_evidence import kernel_boot_id
from hold_resume import APPS,DATA,DOCKER

def call(*args):
    return subprocess.run(DOCKER+args,check=True,capture_output=True,timeout=30).stdout.decode().strip()

def reject(fn):
    try:
        fn()
    except RuntimeError:
        return
    raise AssertionError("Unsafe identity accepted")

def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    prefix="ccpc-epoch-ci-"+uuid.uuid4().hex
    ids={}
    image=json.loads(call("image","inspect","mariadb:11.8"))[0]["Id"]
    def inspect():
        return {n:json.loads(call("inspect",cid))[0] for n,cid in ids.items()}
    def states(value):
        return {n:value for n in ids}
    def stopped(cid):
        deadline=time.monotonic()+10
        while True:
            state=json.loads(call("inspect",cid))[0]["State"]
            if not state["Running"]:
                assert not state["OOMKilled"] and state["ExitCode"]==0, "Fixture did not exit cleanly"
                return
            assert time.monotonic()<deadline, "Fixture TERM timeout"
            time.sleep(0.1)
    temporary=tempfile.TemporaryDirectory(prefix="ccpc-bound-boot-ci-")
    root=Path(temporary.name)
    lock=root/"lock"
    lock.touch(mode=0o600)
    for name in ("boots","daily"):
        (root/name).mkdir(mode=0o700)
    try:
        for n in DATA+APPS:
            ids[n]=call("create","--name",prefix+"-"+n,"--label","ccpc.fixture="+prefix,
                        "--network","none","--restart","no","--entrypoint","/bin/sh",
                        "--tmpfs","/var/lib/mysql",image,"-c","trap 'exit 0' TERM; while :; do sleep 1 & wait $!; done")
        before=inspect()
        expected=profiles(ids,before,states(False))
        record=make_enrollment(ids,before,states(False),"a"*64)
        pin=digest(record)
        enroll(root,lock,record,pin,"ENROLL-REVIEWED-PERMANENT-IDENTITY")
        binding=Binding(root,lock,pin,lambda expected_ids:inspect())
        boot=kernel_boot_id()
        def ready(cid):
            deadline=time.monotonic()+10
            while True:
                status=call("exec",cid,"cat","/proc/1/status")
                caught=int(next(line.split()[1] for line in status.splitlines()
                                if line.startswith("SigCgt:")),16)
                if caught & (1 << (15-1)):
                    break
                assert time.monotonic()<deadline,"Fixture TERM handler not ready"
                time.sleep(0.1)
        class ActualBoot:
            public=False
            def preflight(self,selected,boot_id):
                assert selected==ids and boot_id==boot
                # Disposable shell fixture: health/routes/barriers are synthetic.
                return dict(running=states(False),storage_verified=True,journals_clear=True,
                            barriers_clear=True,ingress_held=True,policy_verified=True)
            def assert_state(self,selected,started):
                assert not self.public and selected==ids
                verify_permanent(ids,expected,inspect(),{n:n in started for n in ids})
            def start(self,n,command,cid):
                assert command==DOCKER+("start",ids[n]) and cid==ids[n]
                call("start",cid)
            def ready(self,n,cid):
                ready(cid)
            def assert_ready(self,selected):
                self.assert_state(selected,tuple(ids))
            def open_ingress(self):
                self.public=True
            def assert_public(self,selected):
                assert self.public
            def hold_on_failure(self):
                self.public=False
        assert boot_execute(ids,boot,lock,root/"boots",ActualBoot(),binding=binding)=="PUBLIC_VERIFIED"
        running=inspect()
        with exclusive_lock(lock):
            bound_epoch=binding.preflight_daily(ids,pin,lock,root/"daily")
            binding.check_daily(ids,bound_epoch)
        print("PASS: Actual six-container startup sealed durable epoch and enabled bound backup preflight",flush=True)
        def differences(a,b,path=""):
            if isinstance(a,dict) and isinstance(b,dict):
                for k in sorted(a.keys()|b.keys()):
                    yield from differences(a.get(k),b.get(k),path+"/"+k)
            elif a!=b:
                yield path
        try:
            verify_permanent(ids,expected,running,states(True))
        except RuntimeError:
            for n in ids:
                for key in ("Config","HostConfig","Mounts","NetworkSettings"):
                    print("FIXTURE DIFF",n,key,list(differences(before[n][key],running[n][key])),flush=True)
            raise
        # Explicitly prove the only permitted normalization and rejection.
        for obj in (before["db"],running["db"]):
            value=obj["HostConfig"].get("OomKillDisable")
            assert value is None or value is False
        import copy
        unsafe=copy.deepcopy(running)
        unsafe["db"]["HostConfig"]["OomKillDisable"]=True
        reject(lambda:verify_permanent(ids,expected,unsafe,states(True)))
        print("PASS: Default OOM policy representation accepted; disabled OOM killing rejected",flush=True)
        epoch=data_epoch(ids,expected,running,states(True),boot)
        verify_epoch(epoch,ids,expected,inspect(),states(True),boot)
        # Restart one application without invalidating data epoch.
        call("kill","--signal=TERM",ids["backend"])
        stopped(ids["backend"])
        call("start",ids["backend"])
        verify_epoch(epoch,ids,expected,inspect(),states(True),boot)
        with exclusive_lock(lock):
            assert binding.preflight_daily(ids,pin,lock,root/"daily")==bound_epoch
            binding.check_daily(ids,bound_epoch)
        # Restart data: immutable identity survives, old epoch must not.
        call("kill","--signal=TERM",ids["db"])
        stopped(ids["db"])
        mixed=states(True)
        mixed["db"]=False
        verify_permanent(ids,expected,inspect(),mixed)
        call("start",ids["db"])
        after=inspect()
        verify_permanent(ids,expected,after,states(True))
        reject(lambda:verify_epoch(epoch,ids,expected,after,states(True),boot))
        with exclusive_lock(lock):
            reject(lambda:binding.preflight_daily(ids,pin,lock,root/"daily"))
        print("PASS: Actual data restart invalidated durable backup preflight; no re-enrollment",flush=True)
        fresh=data_epoch(ids,expected,after,states(True),boot)
        assert fresh!=epoch
        verify_epoch(fresh,ids,expected,after,states(True),boot)
        reject(lambda:data_epoch(ids,expected,after,states(True),"00000000-0000-0000-0000-000000000000"))
        wrong=dict(after)
        wrong["backend"]=after["frontend"]
        reject(lambda:verify_permanent(ids,expected,wrong,states(True)))
        call("update","--restart","always",ids["redis-cache"])
        reject(lambda:verify_permanent(ids,expected,inspect(),states(True)))
        call("update","--restart","no",ids["redis-cache"])
        verify_permanent(ids,expected,inspect(),states(True))
        print("PASS: Six actual Docker identities survive same-ID starts; app restart preserves data epoch; data restart, wrong boot, wrong ID and restart policy rejected",flush=True)
    finally:
        for n,cid in ids.items():
            obj=json.loads(call("inspect",cid))[0]
            assert obj["Id"]==cid and obj["Config"]["Labels"]["ccpc.fixture"]==prefix
            call("rm","-f","-v",cid)
        temporary.cleanup()

if __name__=="__main__":
    main()
