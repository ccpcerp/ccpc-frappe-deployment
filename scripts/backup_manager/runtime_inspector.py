"""Bound read-only local Docker and systemd daemon observation.

No enrollment, service mutation, discovery-based authorization or CLI.
Caller must authenticate the supplied scope pin independently and bind it to
the reviewed runtime enrollment. Process roles are explicit systemd units,
not inferred from process names. This is not a complete writer/route proof.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from boot_identity import digest
from boot_topology import name_ok
from hold_resume import validate_ids
from storage_identity import process_identity

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def command(args):
    p=subprocess.run(args,capture_output=True,timeout=4,
                     env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C","HOME":"/nonexistent"})
    need(p.returncode==0 and len(p.stdout)<=8*1024*1024,"Read-only inspection unavailable")
    return p.stdout

def unique(pairs):
    out={}
    for k,v in pairs:
        need(k not in out,"Duplicate inspection field")
        out[k]=v
    return out

def docker_rows(kind,values):
    values=tuple(values)
    need(kind in ("container","network","volume") and 0<len(values)<=32
         and len(set(values))==len(values),"Invalid inspection inventory")
    if kind=="container":
        need(all(isinstance(v,str) and re.fullmatch("[0-9a-f]{64}",v) for v in values),
             "Exact container IDs required")
    else:
        need(all(name_ok(v) for v in values),"Invalid exact object name")
    # Fixed local Unix endpoint, clean environment, no command from caller.
    sock=Path("/run/docker.sock")
    def socket_identity():
        s=sock.lstat()
        need(stat.S_ISSOCK(s.st_mode) and s.st_uid==0 and not s.st_mode&0o002,
             "Unexpected local Docker socket")
        return s.st_dev,s.st_ino,s.st_uid,s.st_gid
    before=socket_identity()
    rows=json.loads(command(("/usr/bin/docker","--host","unix:///run/docker.sock",
                             kind,"inspect",*values)),object_pairs_hook=unique)
    need(socket_identity()==before and type(rows) is list and len(rows)==len(values),
         "Docker endpoint or inventory changed")
    key="Id" if kind=="container" else "Name"
    need(all(type(x) is dict and isinstance(x.get(key),str) for x in rows),
         "Invalid Docker inspection object")
    result={x[key]:x for x in rows}
    need(set(result)==set(values),"Exact inspected object mismatch")
    return result

def inspect_containers(ids):
    validate_ids(ids)
    rows=docker_rows("container",ids.values())
    return {name:rows[cid] for name,cid in ids.items()}

def inspect_topology(name,mounts):
    validate_ids({n:format(i+1,"064x") for i,n in enumerate(mounts)})
    need(all(type(m) is dict for m in mounts.values()),"Invalid volume inventory")
    volumes=sorted({v for m in mounts.values() for v in m.values()})
    return docker_rows("network",(name,))[name],docker_rows("volume",volumes) if volumes else {}

def daemon_properties(unit):
    need(isinstance(unit,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\.service",unit),
         "Invalid enrolled daemon unit")
    keys=("Id","MainPID","ActiveState","SubState","ControlGroup","User")
    raw=command(("/usr/bin/systemctl","show",unit,"--no-pager",
                 *tuple("--property="+k for k in keys))).decode()
    result={}
    for line in raw.splitlines():
        k,sep,v=line.partition("=")
        need(sep and k in keys and k not in result,"Unexpected daemon property")
        result[k]=v
    need(set(result)==set(keys) and result["Id"]==unit and result["ActiveState"]=="active"
         and result["SubState"]=="running" and result["User"] in ("","root")
         and result["MainPID"].isdigit() and int(result["MainPID"])>1
         and result["ControlGroup"].startswith("/"),"Daemon unit not active as expected")
    return result

def daemon_observation(unit):
    """Candidate evidence only; never automatically enroll discovery."""
    p=daemon_properties(unit)
    pid=int(p["MainPID"])
    proc=Path("/proc")/str(pid)
    first=process_identity(pid)
    exe=(proc/"exe").readlink()
    need(exe.is_absolute() and exe.resolve(strict=True)==exe,"Noncanonical daemon executable")
    st=exe.stat()
    actual=(proc/"exe").stat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022
         and (st.st_dev,st.st_ino)==(actual.st_dev,actual.st_ino),"Daemon executable replaced")
    status=(proc/"status").read_text().splitlines()
    uid=[x.split()[1:] for x in status if x.startswith("Uid:")]
    need(uid==[["0","0","0","0"]],"Daemon process not root")
    groups=(proc/"cgroup").read_text().splitlines()
    need(groups==["0::"+p["ControlGroup"]],"Wrong daemon cgroup")
    root=(proc/"root").stat()
    host=Path("/").stat()
    need((root.st_dev,root.st_ino)==(host.st_dev,host.st_ino),"Daemon not host-root")
    argv=(proc/"cmdline").read_bytes()
    need(0<len(argv)<=65536 and argv.endswith(b"\0"),"Invalid daemon arguments")
    evidence=dict(unit=unit,exe=str(exe),argv_sha256=hashlib.sha256(argv).hexdigest(),
                  cgroup=p["ControlGroup"])
    need(daemon_properties(unit)==p and process_identity(pid)==first
         and (proc/"cmdline").read_bytes()==argv and (proc/"exe").readlink()==exe,
         "Daemon changed during observation")
    return evidence,first

def validate_daemon_scope(scope,pinned,roles):
    need(type(scope) is dict and set(scope)=={"schema","roles"}
         and type(scope["schema"]) is int and scope["schema"]==1
         and isinstance(pinned,str) and re.fullmatch("[0-9a-f]{64}",pinned)
         and digest(scope)==pinned,"Daemon scope pin mismatch")
    need(type(scope["roles"]) is dict and set(scope["roles"])==set(roles)
         and bool(roles),"Incomplete daemon roles")
    units=[]
    for role,entry in scope["roles"].items():
        need(isinstance(role,str) and re.fullmatch("[a-z][a-z0-9_-]{0,63}",role)
             and type(entry) is dict and set(entry)=={"unit","exe","argv_sha256","cgroup"}
             and isinstance(entry["unit"],str) and re.fullmatch(
                 r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\.service",entry["unit"])
             and isinstance(entry["exe"],str) and Path(entry["exe"]).is_absolute()
             and isinstance(entry["argv_sha256"],str) and re.fullmatch("[0-9a-f]{64}",entry["argv_sha256"])
             and isinstance(entry["cgroup"],str) and entry["cgroup"].startswith("/"),
             "Invalid daemon role pin")
        units.append(entry["unit"])
    need(len(set(units))==len(units),"Duplicate daemon unit")

class DaemonInspector:
    def __init__(self,scope,pinned,roles):
        self.scope,self.pinned,self.roles=scope,pinned,tuple(roles)
        validate_daemon_scope(scope,pinned,self.roles)

    def __call__(self):
        validate_daemon_scope(self.scope,self.pinned,self.roles)
        def snapshot():
            result={}
            for role in self.roles:
                expected=self.scope["roles"][role]
                actual,identity=daemon_observation(expected["unit"])
                need(actual==expected,"Enrolled daemon role changed")
                result[role]=identity
            need(len({v[0] for v in result.values()})==len(result),"Duplicate daemon PID")
            return result
        first=snapshot()
        need(snapshot()==first,"Daemon inventory changed")
        return first
