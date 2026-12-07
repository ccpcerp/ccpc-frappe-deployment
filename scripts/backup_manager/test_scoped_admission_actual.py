"""Actual scoped systemd enforcement with six real disposable Docker objects.

Hosted-only. Real journal, worker identity, container epoch, topology and
loopback socket/service and actual private HTTP health on synthetic responder.
Storage and public route/barrier callbacks remain synthetic, not production evidence.
"""
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from unittest.mock import patch
from admission_review import admission_dependencies, supervise, bounded_check
from boot_evidence import intent,kernel_boot_id
from boot_history import BOOT,DAILY_BAD
from boot_identity import digest,data_epoch
from capture_local import encode,syncdir
from hold_resume import Journal,transition_guard
from maintenance_admission import worker_receipt
from recurring_capture import write_private
from runtime_binding import Binding,RuntimeScope,RuntimeAdmission,make_enrollment,enroll
from storage_identity import StorageGuard
from test_admission_actual import run,serve,probe,closed,wait
from test_boot_topology_actual import call,one
from test_legacy_history import LegacyTests
from test_storage_identity import VG, LV
from storage_identity import validate_storage_scope

from runtime_inspector import inspect_containers as inspect, inspect_topology as topology, daemon_observation, DaemonInspector
from frontend_health import FrontendHealth
from test_frontend_health_actual import launch_health,stop_health

def load(root,pin):
    config=intent(root/"fixture.json")
    assert digest(config)==pin
    inspector=DaemonInspector(config["daemons"],config["scope"]["daemons"],config["storage"]["daemon_roles"])
    guard=StorageGuard(config["storage"],digest(config["storage"]),inspector)
    health=FrontendHealth(config["health"],config["scope"]["health"])
    scope=RuntimeScope(config["scope"],digest(config["scope"]),guard,topology,
                       legacy_scope=config["legacy"],frontend_health=health)
    binding=Binding(root,root/"lock",config["enrollment"],inspect,runtime_scope=scope)
    return RuntimeAdmission(binding,lambda ids: (root/"route-ok").is_file())

def guard(root,pin,*,diagnose=False):
    # Only the storage observation is substituted. All actual Docker and
    # journal checks run in RuntimeAdmission, including current worker PID.
    with patch("storage_identity.verify_storage_scope",return_value=("synthetic-storage",)):
        admission=load(root,pin)
        if diagnose:
            return admission.verify()
        try:
            return admission.verify() is True
        except Exception as exc:
            # Fixture-only diagnostics, never modify the permit decision.
            # No object inspection output or environment values.
            with (root/"guard-denials.log").open("a") as log:
                log.write(type(exc).__name__+": "+str(exc)[:200]+"\n")
            return False

def gate(root,pin,s,a):
    command=(sys.executable,"-B",str(Path(__file__).resolve()),"guard",str(root),pin)
    supervise(command,s,a,transition_root=root,check_timeout=5,stop_timeout=3,interval=.15)

def worker(directory,epoch):
    write_private(directory/"admission-worker.json",encode(worker_receipt(epoch)))
    syncdir(directory)
    while True:
        signal.pause()

def exercise(ids,network,prefix,spec,topology_pin):
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert one("network","inspect",network)["Labels"]["ccpc.fixture"]==prefix
    assert all(o["Config"]["Labels"]["ccpc.fixture"]==prefix for o in inspect(ids).values())
    # Enrollment discovery is permitted ONLY for disposable hosted fixture.
    candidate,identity=daemon_observation("docker.service")
    ds=dict(schema=1,roles={"dockerd":candidate})
    assert DaemonInspector(ds,digest(ds),("dockerd",))()=={"dockerd":identity}
    try:
        bad=dict(schema=1,roles={"dockerd":dict(candidate,argv_sha256="0"*64)})
        DaemonInspector(bad,digest(bad),("dockerd",))()
    except RuntimeError:
        pass
    else:
        raise AssertionError("Wrong daemon argv pin accepted")
    print("PASS: Actual systemd daemon role, process identity and wrong argv rejection",flush=True)
    legacy=LegacyTests("test_complete_history")
    legacy.setUp()
    responder=None
    try:
        responder,healthscope=launch_health(ids,network,prefix)
        for mode in ("boot-crash","boot-commit","daily-crash","data-restart","health-failure"):
            with tempfile.TemporaryDirectory(prefix="ccpc-scoped-ci-") as tmp:
                root=Path(tmp)
                for n in ("boots","daily"):
                    (root/n).mkdir(mode=0o700)
                (root/"lock").touch(mode=0o600)
                (root/"route-ok").touch(mode=0o600)
                storage=dict(schema=1,sites="/synthetic-sites",block="/dev/vg/lv",pv="/dev/sda1",
                    vg_uuid=VG,lv_uuid=LV,pv_uuid="z"+VG[1:],
                    offset=2048,sectors=131072,fs_uuid="00000000-0000-0000-0000-000000000001",
                    protected_paths=["/","/var/lib/docker"],daemon_roles=["dockerd"])
                validate_storage_scope(storage,digest(storage))
                scope=dict(schema=4,ids=ids,storage=digest(storage),topology=topology_pin,daemons=digest(ds),health=digest(healthscope),
                           network_name=prefix,volume_mounts=spec,legacy=legacy.pin)
                objects=inspect(ids)
                running={n:True for n in ids}
                record=make_enrollment(ids,objects,running,digest(scope))
                pin=digest(record)
                enroll(root,root/"lock",record,pin,"ENROLL-REVIEWED-PERMANENT-IDENTITY")
                config=dict(storage=storage,scope=scope,legacy=legacy.scope,enrollment=pin,daemons=ds,health=healthscope)
                configpin=digest(config)
                write_private(root/"fixture.json",encode(config))
                boot=kernel_boot_id()
                directory=root/"boots"/("boot-"+boot)
                j=Journal(directory)
                write_private(directory/"intent.json",encode(dict(schema=1,enrollment=pin,
                               boot_id=boot,ids=ids)))
                epoch=data_epoch(ids,record["profiles"],objects,running,boot)
                eid=digest(epoch)
                write_private(directory/"runtime-epoch.json",encode(epoch))
                write_private(directory/"daemon-epoch.json",encode({"dockerd":list(identity)}))
                script=Path(__file__).resolve()
                assert not any(c.isspace() for c in str(script))
                children=[]
                created=[]
                unit="ccpc-scoped-"+uuid.uuid4().hex
                g,s,a=unit+"-gate.service",unit+".socket",unit+".service"
                dep=admission_dependencies(g,s)
                with socket.socket() as reserve:
                    reserve.bind(("127.0.0.1",0))
                    port=reserve.getsockname()[1]
                cmd="/usr/bin/python3 -B "+str(script)
                args=tmp+" "+configpin
                files={
                    g:"[Service]\nType=notify\nNotifyAccess=main\nRestart=no\nTimeoutStartSec=12\nWatchdogSec=12\nExecStart="+cmd+" gate "+args+" "+s+" "+a+"\n",
                    s:dep["socket"]+"[Socket]\nExecStartPre="+cmd+" guard "+args+"\nTimeoutSec=8\nListenStream=127.0.0.1:"+str(port)+"\n",
                    a:dep["service"]+"[Service]\nExecStartPre="+cmd+" guard "+args+"\nTimeoutStartSec=8\nExecStart="+cmd+" serve\nRestart=no\n",
                }
                def launch(p):
                    child=subprocess.Popen((sys.executable,"-B",str(script),"worker",str(p),eid))
                    children.append(child)
                    wait(lambda:(p/"admission-worker.json").exists())
                    return child
                def stop_child(child):
                    child.kill()
                    child.wait(timeout=5)
                def held():
                    return closed(port) and all(run("systemctl","is-active",u,check=False).returncode!=0
                                                for u in (s,a))
                def acknowledged_hold():
                    # The actual supervisor must acknowledge completed
                    # stop jobs, not just issue a stop request.
                    wait(held)
                    def ack():
                        logs=run("journalctl","-u",g,"--no-pager","-o","cat")
                        return b"INGRESS STOP: exact units inactive; no pending jobs observed" in logs.stdout
                    wait(ack)
                    assert held()
                def reject_direct():
                    assert run("systemctl","start",s,check=False).returncode!=0
                    assert run("systemctl","start",a,check=False).returncode!=0
                    assert closed(port)
                try:
                    # Exercise both pending boot failure and committed
                    # transition with a live worker. Other scenarios start
                    # from a stable completed boot receipt.
                    pending=mode in ("boot-crash","boot-commit")
                    child=launch(directory)
                    for phase in (BOOT[:-1] if pending else BOOT):
                        j.mark(phase)
                    if not pending:
                        stop_child(child)
                    assert guard(root,configpin,diagnose=True)
                    for name,content in files.items():
                        f=Path("/run/systemd/system")/name
                        with f.open("x") as out:
                            out.write(content)
                        created.append(f)
                    run("systemctl","daemon-reload")
                    run("systemctl","start",s)
                    wait(lambda:probe(port))
                    if mode=="boot-crash":
                        stop_child(child)
                        acknowledged_hold()
                        reject_direct()
                        print("PASS: Actual scoped socket revoked after pending boot worker SIGKILL",flush=True)
                        continue
                    if mode=="boot-commit":
                        # Force a real history reader to wait on the writer
                        # during durable PUBLIC_VERIFIED, not just a sleep.
                        import fcntl
                        import threading
                        import hold_resume
                        contended=threading.Event()
                        result=[]
                        real_flock=fcntl.flock
                        real_sync=hold_resume.syncdir
                        def flock(fd,op):
                            try:
                                return real_flock(fd,op)
                            except BlockingIOError:
                                if op==(fcntl.LOCK_SH|fcntl.LOCK_NB):
                                    contended.set()
                                raise
                        def reader():
                            try:
                                result.append(guard(root,configpin,diagnose=True))
                            except BaseException as exc:
                                result.append(exc)
                        thread=threading.Thread(target=reader,daemon=True)
                        def sync(path):
                            real_sync(path)
                            thread.start()
                            assert contended.wait(.25),"Boot history reader did not contend"
                        with patch.object(hold_resume.fcntl,"flock",flock),patch.object(hold_resume,"syncdir",sync):
                            j.mark("PUBLIC_VERIFIED")
                            thread.join(8)
                            assert not thread.is_alive()
                        assert result==[True],str(result)
                        stop_child(child)
                        assert guard(root,configpin,diagnose=True)
                        time.sleep(.5)
                        assert probe(port)
                        print("PASS: Actual scoped boot commit with contended history reader survives worker exit",flush=True)
                        continue
                    assert guard(root,configpin,diagnose=True)
                    if mode=="daily-crash":
                        p=root/"daily/daily-2026-12-06"
                        d=Journal(p)
                        write_private(p/"intent.json",encode(dict(schema=2,target=pin,ids=ids,
                                      slot="2026-12-06",mode="recurring-review",epoch=eid)))
                        (p/"candidate-quarantine").mkdir(mode=0o700)
                        child=launch(p)
                        d.mark("PREFLIGHT_PASS")
                        d.mark("HOLD_ATTEMPTED")
                        acknowledged_hold()
                        reject_direct()
                        for phase in DAILY_BAD[2:-2]:
                            d.mark(phase)
                        assert DAILY_BAD[-2]=="REOPEN_ATTEMPTED"
                        with transition_guard(root):
                            d.mark("REOPEN_ATTEMPTED")
                        assert guard(root,configpin,diagnose=True)
                        # Reopen immediately after the guarded marker; no
                        # fixture sleep to let a stale stop request drain.
                        # The coordinator, not the supervisor, opens ingress.
                        run("systemctl","reset-failed",s,a,check=False)
                        run("systemctl","start",s)
                        wait(lambda:probe(port))
                        print("PASS: Actual scoped immediate reopen after guarded transition; no settling sleep",flush=True)
                        stop_child(child)
                        acknowledged_hold()
                        reject_direct()
                        print("PASS: Actual scoped maintenance hold and pending reopen worker SIGKILL revoke socket",flush=True)
                    elif mode=="data-restart":
                        assert probe(port)
                        assert one("inspect",ids["db"])["Config"]["Labels"]["ccpc.fixture"]==prefix
                        call("restart","--time","1",ids["db"])
                        acknowledged_hold()
                        reject_direct()
                        print("PASS: Actual data container restart invalidates scoped public ingress and denies replay",flush=True)
                    else:
                        assert probe(port)
                        stop_health(responder)
                        acknowledged_hold()
                        reject_direct()
                        print("PASS: Actual enrolled frontend health loss revokes ingress and denies direct activation",flush=True)
                except Exception:
                    denial=root/"guard-denials.log"
                    if denial.is_file():
                        print("Fixture guard denials:",denial.read_text()[-3000:],flush=True)
                    # Limit diagnostics to the exact disposable units; do not
                    # print inspect objects, credentials or unrelated logs.
                    for name in (g,s,a):
                        if (Path("/run/systemd/system")/name) in created:
                            p=run("systemctl","show",name,"-p","ActiveState","-p","SubState",
                                  "-p","Result","-p","ExecMainStatus",check=False)
                            print(name,p.stdout.decode(errors="replace")[:1000],flush=True)
                            p=run("journalctl","-u",name,"-n","20","--no-pager",check=False)
                            print(p.stdout.decode(errors="replace")[-3000:],flush=True)
                    raise
                finally:
                    for child in children:
                        if child.poll() is None:
                            stop_child(child)
                    run("systemctl","stop",s,a,g,check=False)
                    for f in created:
                        f.unlink()
                    run("systemctl","daemon-reload")
    finally:
        if responder is not None:
            stop_health(responder)
        legacy.doCleanups()

if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="guard":
        raise SystemExit(0 if guard(Path(sys.argv[2]),sys.argv[3]) else 1)
    elif len(sys.argv)==6 and sys.argv[1]=="gate":
        gate(Path(sys.argv[2]),*sys.argv[3:])
    elif len(sys.argv)==4 and sys.argv[1]=="worker":
        worker(Path(sys.argv[2]),sys.argv[3])
    elif sys.argv[1:]==["serve"]:
        serve()
    else:
        raise SystemExit("Hosted fixture invocation only")
