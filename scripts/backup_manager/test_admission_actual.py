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

if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="gate":
        gate(Path(sys.argv[2]),sys.argv[3])
    elif sys.argv[1:]==["serve"]:
        serve()
    else:
        main()
