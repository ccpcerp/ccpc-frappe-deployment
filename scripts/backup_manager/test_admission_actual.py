"""Disposable actual systemd socket admission and failure propagation.

Only unique transient fixture unit files under /run/systemd/system and
loopback sockets on a GitHub-hosted runner. No ERPNext or production access.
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
from admission_review import admission_dependencies

def run(*args,check=True):
    return subprocess.run(args,check=check,capture_output=True,timeout=30)

def gate(root,mode):
    # One attempt per fixture; deliberate hard failure before readiness.
    fd=os.open(root/"attempt",os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    os.close(fd)
    if mode=="fail":
        raise SystemExit(1)
    addr=os.environ["NOTIFY_SOCKET"]
    if addr.startswith("@"):
        addr="\0"+addr[1:]
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as s:
        s.connect(addr)
        s.sendall(b"READY=1")
        if mode=="heartbeat":
            while True:
                s.sendall(b"WATCHDOG=1")
                time.sleep(1)
    while True:
        signal.pause()

def serve():
    assert int(os.environ["LISTEN_PID"])==os.getpid()
    assert os.environ["LISTEN_FDS"]=="1"
    with socket.socket(fileno=3) as listener:
        while True:
            conn,_=listener.accept()
            with conn:
                conn.settimeout(2)
                conn.sendall(b"fixture ready\n")

def probe(port):
    try:
        with socket.create_connection(("127.0.0.1",port),timeout=1) as c:
            return c.recv(128)==b"fixture ready\n"
    except OSError:
        return False

def closed(port):
    try:
        with socket.create_connection(("127.0.0.1",port),timeout=0.2):
            return False
    except ConnectionRefusedError:
        return True
    except (ConnectionResetError, TimeoutError):
        # A reset during asynchronous shutdown or a timed-out connect
        # is inconclusive, never proof of a closed listener. The bounded
        # caller may observe again; unknown errors still fail the test.
        return False

def check_closed_contract():
    """Deterministic negative/positive probe cases before actual fixture."""
    from unittest.mock import patch
    with patch.object(socket,"create_connection") as connect:
        connect.side_effect=ConnectionRefusedError()
        assert closed(1) is True
        for error in (ConnectionResetError(),TimeoutError()):
            connect.side_effect=error
            assert closed(1) is False
        connect.side_effect=None
        assert closed(1) is False
        connect.side_effect=PermissionError("fixture unexpected error")
        try:
            closed(1)
        except PermissionError:
            pass
        else:
            raise AssertionError("Unexpected connection failure was hidden")
    print("PASS: Probe contract: only refusal proves closure; reset and timeout inconclusive; unexpected errors propagate",flush=True)

def wait(check):
    deadline=time.monotonic()+10
    while not check():
        assert time.monotonic()<deadline,"Fixture state did not settle"
        time.sleep(0.1)

def handoff_scope(root):
    import json
    from boot_identity import digest
    scope=json.loads((root/"scope.json").read_text())
    return scope,digest(scope)


def handoff_checker(root,mode):
    from maintenance_admission import worker_alive
    from boot_evidence import intent
    if mode=="migration":
        return (root/"migration-ok").is_file()
    if (root/"runtime-complete").is_file():
        return True
    request=intent(root/"supervisor-handoff"/"requested.json")
    return (root/"runtime-pending").is_file() and worker_alive(request["worker"])


def exercise_handoff(script):
    from admission_review import HandoffGate
    from boot_identity import digest
    from boot_evidence import kernel_boot_id
    import json
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    for failure in ("pending-worker-exit","runtime-denial"):
        with tempfile.TemporaryDirectory(prefix="ccpc-admit-handoff-") as tmp:
            root=Path(tmp)
            prefix="ccpc-handoff-"+uuid.uuid4().hex
            g,s,a=prefix+"-gate.service",prefix+".socket",prefix+".service"
            dep=admission_dependencies(g,s)
            with socket.socket() as reserve:
                reserve.bind(("127.0.0.1",0)); port=reserve.getsockname()[1]
            python="/usr/bin/python3.12"
            assert Path(python).resolve()==Path(python) and Path(python).is_file()
            scope=dict(schema=1,root=tmp,boot=kernel_boot_id(),gate=g,socket=s,service=a,
                       migration=[python,"-B",str(script),"check-handoff",tmp,"migration"],
                       runtime=[python,"-B",str(script),"check-handoff",tmp,"runtime"])
            (root/"scope.json").write_text(json.dumps(scope))
            (root/"migration-ok").touch()
            (root/"runtime-pending").touch()
            selector=HandoffGate(scope,digest(scope))
            files={g:"[Service]\nType=notify\nNotifyAccess=main\nRestart=no\nWatchdogSec=20s\nTimeoutStartSec=8\nExecStart="+python+" -B "+str(script)+" serve-handoff "+tmp+"\n",
                   s:dep["socket"]+"[Socket]\nListenStream=127.0.0.1:"+str(port)+"\n",
                   a:dep["service"]+"[Service]\nExecStart="+python+" -B "+str(script)+" serve\nRestart=no\n"}
            created=[]
            worker=None
            try:
                for u,data in files.items():
                    p=Path("/run/systemd/system")/u
                    with p.open("x") as f: f.write(data)
                    created.append(p)
                run("systemctl","daemon-reload")
                run("systemctl","start",s)
                wait(lambda:probe(port))
                before=run("systemctl","show",g,"-p","MainPID","--value").stdout
                worker=subprocess.Popen((python,"-B",str(script),"request-handoff",tmp))
                wait(lambda:(root/"worker-ack").is_file())
                selector.verify_accepted()
                assert probe(port)
                assert run("systemctl","show",g,"-p","MainPID","--value").stdout==before
                if failure=="runtime-denial":
                    (root/"runtime-complete").touch()
                    worker.terminate(); worker.wait(timeout=5)
                    assert probe(port)
                    (root/"runtime-complete").unlink()
                else:
                    worker.kill(); worker.wait(timeout=5)
                wait(lambda:closed(port) and all(run("systemctl","is-active",u,check=False).returncode!=0 for u in (s,a)))
                assert (root/"migration-ok").is_file()
                assert selector.switched is False  # controller instance never runs the checker
                try:
                    selector.request(timeout=1)
                except RuntimeError as e:
                    assert "Prior handoff attempt" in str(e)
                else:
                    raise AssertionError("Handoff replay accepted")
                print("PASS: Actual same-process systemd supervisor handoff; "+failure+
                      " closes ingress without migration fallback or replay",flush=True)
            finally:
                if worker is not None and worker.poll() is None:
                    worker.kill(); worker.wait(timeout=5)
                run("systemctl","stop",s,a,g,check=False)
                for p in created: p.unlink()
                run("systemctl","daemon-reload")


def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    check_closed_contract()
    script=Path(__file__).resolve()
    assert not any(c.isspace() for c in str(script))
    for mode in ("fail","kill","stop"):
        with tempfile.TemporaryDirectory(prefix="ccpc-admit-ci-") as tmp:
            root=Path(tmp)
            prefix="ccpc-admit-"+uuid.uuid4().hex
            g=prefix+"-gate.service"
            s=prefix+".socket"
            a=prefix+".service"
            units=(g,s,a)
            dep=admission_dependencies(g,s)
            with socket.socket() as reserve:
                reserve.bind(("127.0.0.1",0))
                port=reserve.getsockname()[1]
            files={
                g:"[Service]\nType=notify\nNotifyAccess=main\nRestart=no\nTimeoutStartSec=8\nExecStart=/usr/bin/python3 -B "+str(script)+" gate "+tmp+" "+mode+"\n",
                s:dep["socket"]+"[Socket]\nListenStream=127.0.0.1:"+str(port)+"\n",
                a:dep["service"]+"[Service]\nExecStart=/usr/bin/python3 -B "+str(script)+" serve\nRestart=no\n",
            }
            created=[]
            try:
                for name,content in files.items():
                    f=Path("/run/systemd/system")/name
                    with f.open("x") as out:
                        out.write(content)
                    created.append(f)
                run("systemctl","daemon-reload")
                assert closed(port)
                # Direct socket activation must not bypass failed readiness.
                result=run("systemctl","start",s,check=False)
                if mode=="fail":
                    assert result.returncode!=0
                    assert closed(port)
                    assert run("systemctl","start",a,check=False).returncode!=0
                    assert closed(port)
                else:
                    assert result.returncode==0
                    wait(lambda:probe(port))
                    if mode=="kill":
                        run("systemctl","kill","--kill-whom=main","--signal=KILL",g)
                    else:
                        run("systemctl","stop",g)
                    wait(lambda:closed(port) and all(run("systemctl","is-active",u,check=False).returncode!=0 for u in (s,a)))
                    # A later manual activation cannot replay consumed gate.
                    assert run("systemctl","start",s,check=False).returncode!=0
                    assert closed(port)
                print("PASS: Actual loopback admission "+mode+"; socket and activated service held or revoked; replay refused",flush=True)
            finally:
                run("systemctl","stop",*units,check=False)
                for f in created:
                    f.unlink()
                run("systemctl","daemon-reload")

    exercise_handoff(script)


if __name__=="__main__":
    if len(sys.argv)==5 and sys.argv[1]=="check-handoff":
        raise SystemExit(0 if handoff_checker(Path(sys.argv[2]),sys.argv[3]) else 1)
    elif len(sys.argv)==4 and sys.argv[1]=="check-handoff":
        raise SystemExit(0 if handoff_checker(Path(sys.argv[2]),sys.argv[3]) else 1)
    elif len(sys.argv)==3 and sys.argv[1] in ("serve-handoff","request-handoff"):
        from admission_review import HandoffGate
        root=Path(sys.argv[2])
        scope,pin=handoff_scope(root)
        selector=HandoffGate(scope,pin)
        if sys.argv[1]=="serve-handoff":
            selector.serve(check_timeout=2,stop_timeout=5,interval=.2)
        else:
            selector.request(timeout=10)
            (root/"worker-ack").touch()
            while True: signal.pause()
    elif len(sys.argv)==4 and sys.argv[1]=="gate":
        gate(Path(sys.argv[2]),sys.argv[3])
    elif sys.argv[1:]==["serve"]:
        serve()
    else:
        main()
