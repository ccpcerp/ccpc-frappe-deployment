"""Actual process death and durable boot journal proof in disposable CI.

No Docker, production secrets or server connections. Systemd launches only
a fresh temporary fixture service, not a live ERPNext unit.
"""
import os
import signal
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from boot_review import execute,ORDER
from boot_history import read_markers,classify
from boot_evidence import kernel_boot_id

IDS={n:format(i+1,"064x") for i,n in enumerate(ORDER)}

class Fixture:
    def __init__(self,root,crash):
        self.root=root
        self.crash=crash
        self.started=[]
    def preflight(self,ids,boot):
        return dict(running={n:False for n in ORDER},storage_verified=True,
                    journals_clear=True,barriers_clear=True,ingress_held=True,
                    policy_verified=True)
    def assert_state(self,ids,started):
        assert tuple(self.started)==started and not (self.root/"admitted").exists()
    def start(self,name,command,cid):
        assert command[-2:]==("start",IDS[name]) and cid==IDS[name]
        self.started.append(name)
        if self.crash==name:
            os.kill(os.getpid(),signal.SIGKILL)
    def ready(self,name,cid):
        pass
    def assert_ready(self,ids):
        assert tuple(self.started)==ORDER
    def open_ingress(self):
        (self.root/"admitted").touch()
        if self.crash=="admission":
            os.kill(os.getpid(),signal.SIGKILL)
    def assert_public(self,ids):
        assert (self.root/"admitted").exists()
    def hold_on_failure(self):
        (self.root/"admitted").unlink(missing_ok=True)

def child(root,crash):
    execute(IDS,kernel_boot_id(),root/"lock",root,Fixture(root,crash))

def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    script=Path(__file__).resolve()
    for crash in ("db","websocket","admission","none"):
        with tempfile.TemporaryDirectory(prefix="ccpc-boot-ci-") as d:
            root=Path(d)
            (root/"lock").touch(mode=0o600)
            unit="ccpc-boot-fixture-"+uuid.uuid4().hex+".service"
            def launch():
                return subprocess.run(("systemd-run","--unit="+unit,"--wait","--collect",
                    "--property=Type=exec","--property=Restart=no",
                    "--property=RuntimeMaxSec=30","/usr/bin/python3","-B",str(script),
                    "child",d,crash),capture_output=True,timeout=45)
            try:
                result=launch()
                journal=root/("boot-"+kernel_boot_id())
                phases=read_markers(journal,"boot")
                if crash=="none":
                    assert result.returncode==0 and classify("boot",phases)["action"]=="CLEAR_HISTORY"
                else:
                    assert result.returncode!=0 and classify("boot",phases)["action"]=="HOLD_RECONCILE"
                    expected="ADMISSION_ATTEMPTED" if crash=="admission" else "START_"+crash.upper()+"_ATTEMPTED"
                    assert phases[-1]==expected
                assert (root/"admitted").exists()==(crash in ("admission","none"))
                # New transient unit name, same boot attempt must not be replayed.
                unit="ccpc-boot-fixture-"+uuid.uuid4().hex+".service"
                assert launch().returncode!=0
                assert read_markers(journal,"boot")==phases
                print("PASS: Actual systemd process "+crash+"; durable journal and replay refusal",flush=True)
            finally:
                subprocess.run(("systemctl","stop",unit),capture_output=True,timeout=15)

if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="child":
        child(Path(sys.argv[2]),sys.argv[3])
    else:
        main()
