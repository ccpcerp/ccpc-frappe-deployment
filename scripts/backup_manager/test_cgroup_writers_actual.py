"""Disposable systemd leaf membership drift fixture. Hosted runner only."""
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from boot_identity import digest
from boot_evidence import kernel_boot_id
from storage_identity import process_identity
from cgroup_writers import hierarchy,observe_leaf,verify

def run(*args,check=True):
    return subprocess.run(args,check=check,capture_output=True,text=True,timeout=15).stdout.strip()

def wait(fn):
    end=time.monotonic()+8
    while time.monotonic()<end:
        value=fn()
        if value:
            return value
        time.sleep(.05)
    raise RuntimeError("Fixture readiness timeout")

def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    unit="ccpc-writer-group-"+uuid.uuid4().hex+".service"
    with tempfile.TemporaryDirectory(prefix="ccpc-cgroup-ci-") as tmp:
        p=Path(tmp)
        # Start the one reviewed process; a marker later asks it to spawn a
        # second process. Both remain in the exact disposable service group.
        code=("import pathlib,subprocess,sys,time; p=pathlib.Path(sys.argv[1]); "
              "exec('while not (p/\"spawn\").exists():\\n time.sleep(.05)'); "
              "child=subprocess.Popen(['/usr/bin/sleep','30']); "
              "(p/'child').write_text(str(child.pid)); child.wait()")
        try:
            run("systemd-run","--unit="+unit,"--property=Type=exec",
                "--property=Restart=no","--property=RuntimeMaxSec=45",
                "/usr/bin/python3","-B","-c",code,tmp)
            pid=int(wait(lambda: (v if (v:=run("systemctl","show",unit,"-p","MainPID","--value"))!="0" else "")))
            group=run("systemctl","show",unit,"-p","ControlGroup","--value")
            leaf=observe_leaf(group)
            assert leaf["processes"]==[list(process_identity(pid))]
            scope=dict(schema=1,boot_id=kernel_boot_id(),hierarchy=hierarchy(),
                       filesystem="a"*64,groups=[leaf])
            pin=digest(scope)
            assert verify(scope,pin)["processes_observed"]==1
            (p/"spawn").touch()
            child=int(wait(lambda: (p/"child").read_text() if (p/"child").exists() else ""))
            assert child!=pid
            try:
                verify(scope,pin)
            except RuntimeError as e:
                assert str(e)=="Enrolled cgroup membership or identity changed",str(e)
            else:
                raise AssertionError("Unexpected process accepted")
            newer=observe_leaf(group)
            assert newer["processes"]==sorted([list(process_identity(pid)),list(process_identity(child))])
            # Fixture only: explicitly review the two known processes.
            reviewed=dict(scope,groups=[newer])
            assert verify(reviewed,digest(reviewed))["processes_observed"]==2
            print("PASS: Actual systemd leaf membership; unexpected child rejected; explicit two-process fixture verified",flush=True)
        finally:
            run("systemctl","stop",unit,check=False)

if __name__=="__main__": main()
