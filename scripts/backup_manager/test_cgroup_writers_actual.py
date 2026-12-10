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



def recorded_child(root):
    """Only the read workload is synthetic; real recorded worker and lock."""
    from datetime import datetime,timezone
    from unittest.mock import patch
    from deployment_preflight import review_daily_recorded
    from hold_resume import exclusive_lock
    from boot_evidence import private
    lock=root/"lock"
    journal=root/"daily-review-attempts"
    config={"root":str(root),"lock":str(lock)}
    scope={"fixture":"synthetic inventory"}
    policy={"max_seconds":20}
    cp,sp,pp=digest(config),digest(scope),digest(policy)
    auth={"schema":1,"configuration":cp,"inventory":sp,"policy":pp,
          "advance":False,"attempt":"a"*64,"root_identity":list(private(journal)),
          "previous":[]}
    def blocked(*args,**kwargs):
        with exclusive_lock(lock):
            (root/"worker-pid").write_text(str(os.getpid()))
            # Synthetic interruptible wait, not blocked kernel/CIFS I/O.
            time.sleep(15)
            return {"verification_policy":pp,"configuration":cp,
                    "hard_timeout_verified":False,"policy_custody_established":False}
    with patch("deployment_preflight.review_daily_with_policy",side_effect=blocked):
        try:
            review_daily_recorded(config,cp,scope,sp,datetime.now(timezone.utc),
                                  policy,pp,auth,digest(auth))
        except RuntimeError as exc:
            if "Unresolved or unknown review attempt" in str(exc):
                (root/"restart-denied").touch()
                return 7
            raise
    return 0


def exercise_recorded_service():
    from hold_resume import exclusive_lock
    from boot_evidence import intent
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    script=Path(__file__).resolve()
    with tempfile.TemporaryDirectory(prefix="ccpc-recorded-service-ci-") as tmp:
        root=Path(tmp)
        lock=root/"lock"
        lock.touch(mode=0o600)
        journal=root/"daily-review-attempts"
        journal.mkdir(mode=0o700)
        units=["ccpc-review-fixture-"+uuid.uuid4().hex+".service" for _ in range(2)]
        def command(unit):
            return ("systemd-run","--unit="+unit,"--property=Type=exec",
                    "--property=Restart=no","--property=KillMode=control-group",
                    "--property=TimeoutStopSec=5","--property=SendSIGKILL=yes",
                    "--property=RuntimeMaxSec=30","/usr/bin/python3","-B",
                    str(script),"recorded-child",tmp)
        first=units[0]
        try:
            run(*command(first))
            pid=int(wait(lambda: (v if (v:=run("systemctl","show",first,
                                               "-p","MainPID","--value"))!="0" else "")))
            worker=int(wait(lambda:(root/"worker-pid").read_text()
                            if (root/"worker-pid").exists() else ""))
            group=run("systemctl","show",first,"-p","ControlGroup","--value")
            assert group=="/system.slice/"+first and pid!=worker
            leaf=observe_leaf(group)
            assert leaf["processes"]==sorted([list(process_identity(pid)),
                                               list(process_identity(worker))])
            assert run("systemctl","show",first,"-p","KillMode","--value")=="control-group"
            assert run("systemctl","show",first,"-p","Restart","--value")=="no"
            assert Path("/proc/"+str(worker)+"/ns/mnt").readlink()!=Path(
                       "/proc/"+str(pid)+"/ns/mnt").readlink()
            try:
                with exclusive_lock(lock):
                    raise AssertionError("Worker did not hold maintenance lock")
            except BlockingIOError:
                pass
            pending=journal/("attempt-"+"a"*64)
            assert set(os.listdir(pending))=={"attempted.json"}
            original=intent(pending/"attempted.json")
            # Signal only the exact main process in this disposable unit.
            assert run("systemctl","show",first,"-p","MainPID","--value")==str(pid)
            run("systemctl","kill","--kill-whom=main","--signal=SIGKILL",first)
            wait(lambda:run("systemctl","show",first,"-p","ActiveState","--value") in
                         ("failed","inactive"))
            group_path=Path("/sys/fs/cgroup")/group.lstrip("/")
            wait(lambda:not group_path.exists() or
                 not (group_path/"cgroup.procs").read_text().strip())
            assert run("systemctl","show",first,"-p","MainPID","--value")=="0"
            with exclusive_lock(lock):
                assert set(os.listdir(pending))=={"attempted.json"}
                assert intent(pending/"attempted.json")==original
            # A fresh service/controller cannot replay the unresolved record,
            # even though the former service's cgroup and lock are clear.
            second=units[1]
            run(*command(second))
            wait(lambda:(root/"restart-denied").is_file())
            wait(lambda:run("systemctl","show",second,"-p","ActiveState","--value")
                         in ("failed","inactive"))
            assert run("systemctl","show",second,"-p","ExecMainStatus","--value")=="7"
            assert set(os.listdir(pending))=={"attempted.json"}
            assert intent(pending/"attempted.json")==original
            print("PASS: Actual systemd recorded review controller loss; exact worker cgroup drained, lock released, unresolved restart denied",flush=True)
        finally:
            for unit in units:
                run("systemctl","stop",unit,check=False)

if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="recorded-child":
        raise SystemExit(recorded_child(Path(sys.argv[2])))
    main()
    exercise_recorded_service()

