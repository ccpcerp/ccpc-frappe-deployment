"""Real disposable systemd socket/service guard with durable maintenance journal.

No production access. The gate uses a synthetic pre-authenticated epoch,
and polls the actual journal/worker identity. Only unique /run unit files.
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
from maintenance_admission import allowed,worker_receipt,permit as evaluate_permit
from boot_history import DAILY_BAD
from hold_resume import APPS,DATA,Journal
from recurring_capture import write_private
from capture_local import encode,syncdir
from test_admission_actual import run,serve,probe,closed,wait

IDS={n:format(i+1,"064x") for i,n in enumerate(APPS+DATA)}
TARGET="a"*64
EPOCH="b"*64

def permit(root):
    return allowed(root,TARGET,IDS,{EPOCH},EPOCH)

def guard(root):
    raise SystemExit(0 if permit(root) else 1)

def gate(root,s,a):
    addr=os.environ["NOTIFY_SOCKET"]
    if addr.startswith("@"):
        addr="\0"+addr[1:]
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
        sock.connect(addr)
        sock.sendall(b"READY=1")
    previous=None
    while True:
        # Same default-deny decision, with explicit fixture-only diagnostics.
        # This does not change or retry the permit transition.
        try:
            admitted=evaluate_permit(root,TARGET,IDS,{EPOCH},EPOCH) is True
            reason="permit" if admitted else "held"
        except Exception as exc:
            admitted=False
            reason=type(exc).__name__+": "+str(exc)[:160]
        if reason!=previous:
            print("FIXTURE GATE:",reason,flush=True)
            previous=reason
        if not admitted:
            # Do not restart gate during a normal backup hold.
            result=run("systemctl","stop","--no-block",s,a,check=False)
            if result.returncode:
                print("FIXTURE GATE: stop request failed",result.returncode,flush=True)
        time.sleep(.15)

def worker(directory):
    write_private(directory/"admission-worker.json",encode(worker_receipt(EPOCH)))
    syncdir(directory)
    while True:
        signal.pause()

def commit_resume_with_overlap(journal,root):
    """Force a real permit reader to contend while the durable marker is
    being committed; no mock permit, no service restart or retry."""
    import fcntl
    import threading
    from unittest.mock import patch
    import hold_resume
    observed=threading.Event()
    result=[]
    real_flock=fcntl.flock
    real_sync=hold_resume.syncdir
    def flock(fd,op):
        try:
            return real_flock(fd,op)
        except BlockingIOError:
            if op==fcntl.LOCK_SH|fcntl.LOCK_NB:
                observed.set()
            raise
    def read():
        try:
            result.append(evaluate_permit(root,TARGET,IDS,{EPOCH},EPOCH))
        except BaseException as exc:
            result.append(exc)
    reader=threading.Thread(target=read,daemon=True)
    def sync(path):
        real_sync(path)
        reader.start()
        assert observed.wait(.25),"Reader did not contend on actual journal lock"
    with patch.object(hold_resume.fcntl,"flock",flock),patch.object(hold_resume,"syncdir",sync):
        journal.mark("PUBLIC_RESUMED")
        reader.join(2)
        assert not reader.is_alive()
    assert result==[True],str(result)
    print("PASS: Actual journal reader contended during durable PUBLIC_RESUMED commit and verified fresh complete permit",flush=True)


def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    script=Path(__file__).resolve()
    assert not any(c.isspace() for c in str(script))
    with tempfile.TemporaryDirectory(prefix="ccpc-maint-ci-") as tmp:
        root=Path(tmp)
        prefix="ccpc-maint-"+uuid.uuid4().hex
        g,s,a=prefix+"-gate.service",prefix+".socket",prefix+".service"
        dep=admission_dependencies(g,s)
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1",0))
            port=reserve.getsockname()[1]
        cmd="/usr/bin/python3 -B "+str(script)
        files={
            g:"[Service]\nType=notify\nNotifyAccess=main\nRestart=no\nTimeoutStartSec=8\nExecStart="+cmd+" gate "+tmp+" "+s+" "+a+"\n",
            s:dep["socket"]+"[Socket]\nExecStartPre="+cmd+" guard "+tmp+"\nListenStream=127.0.0.1:"+str(port)+"\n",
            a:dep["service"]+"[Service]\nExecStartPre="+cmd+" guard "+tmp+"\nExecStart="+cmd+" serve\nRestart=no\n",
        }
        created=[]
        workers=[]
        try:
            for name,content in files.items():
                f=Path("/run/systemd/system")/name
                with f.open("x") as out:
                    out.write(content)
                created.append(f)
            run("systemctl","daemon-reload")
            run("systemctl","start",s)
            wait(lambda:probe(port))
            for slot,crash in (("2026-12-06",False),("2026-12-07",True)):
                directory=root/("daily-"+slot)
                j=Journal(directory)
                write_private(directory/"intent.json",encode(dict(schema=2,target=TARGET,
                    ids=IDS,slot=slot,mode="recurring-review",epoch=EPOCH)))
                (directory/"candidate-quarantine").mkdir(mode=0o700)
                child=subprocess.Popen((sys.executable,"-B",str(script),"worker",str(directory)))
                workers.append(child)
                wait(lambda:(directory/"admission-worker.json").exists())
                j.mark("PREFLIGHT_PASS")
                j.mark("HOLD_ATTEMPTED")
                wait(lambda:closed(port) and all(run("systemctl","is-active",u,check=False).returncode!=0 for u in (s,a)))
                assert not permit(root)
                assert run("systemctl","start",s,check=False).returncode!=0
                assert run("systemctl","start",a,check=False).returncode!=0
                assert closed(port)
                assert run("systemctl","is-active",g).stdout.strip()==b"active"
                print("PASS: Actual maintenance hold denies direct socket/service activation; gate stays alive",flush=True)
                for phase in DAILY_BAD[2:-1]:
                    j.mark(phase)
                assert permit(root)
                # Clear only failed fixture unit status, never a journal or permit.
                run("systemctl","reset-failed",s,a,check=False)
                run("systemctl","start",s)
                wait(lambda:probe(port))
                if not crash:
                    commit_resume_with_overlap(j,root)
                    j.mark("CAPTURE_FAILED_PUBLIC_RESUMED")
                child.kill()
                child.wait(timeout=5)
                if crash:
                    wait(lambda:closed(port) and all(run("systemctl","is-active",u,check=False).returncode!=0 for u in (s,a)))
                    assert not permit(root)
                    assert run("systemctl","start",s,check=False).returncode!=0
                    assert closed(port)
                    print("PASS: Actual worker SIGKILL during pending reopen revokes ingress and prevents replay",flush=True)
                else:
                    assert permit(root)
                    time.sleep(.5)
                    assert probe(port)
                    print("PASS: Committed public resume survives worker exit; next maintenance slot remains possible",flush=True)
        except Exception:
            # Exact disposable fixture only; no unrelated service logs.
            print("FIXTURE FAILURE: current permit",permit(root),flush=True)
            for name in (g,s,a):
                if Path("/run/systemd/system",name) not in created:
                    continue
                state=run("systemctl","show",name,"-p","ActiveState","-p","SubState",
                          "-p","Result","-p","Job",check=False)
                print(name,state.stdout.decode(errors="replace")[:1200],flush=True)
                logs=run("journalctl","-u",name,"-n","30","--no-pager",check=False)
                print(logs.stdout.decode(errors="replace")[-4000:],flush=True)
            raise
        finally:
            for child in workers:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
            run("systemctl","stop",s,a,g,check=False)
            for f in created:
                f.unlink()
            run("systemctl","daemon-reload")

if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="guard":
        guard(Path(sys.argv[2]))
    elif len(sys.argv)==5 and sys.argv[1]=="gate":
        gate(Path(sys.argv[2]),*sys.argv[3:])
    elif len(sys.argv)==3 and sys.argv[1]=="worker":
        worker(Path(sys.argv[2]))
    elif sys.argv[1:]==["serve"]:
        serve()
    else:
        main()
