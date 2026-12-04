"""Coordinated first-capture gates, review-only; no live CLI or approval issuer.

Operator must explicitly arrange an exclusive maintenance window (no users,
integrations, SSH tunnels, local jobs or direct writers). Snapshot checks are
not access enforcement and cannot exclude a future privileged/remote writer.
Never use these gates for unattended recurring backups.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import time
from datetime import datetime, timezone
import active_target as target
import service_control as sc
from hold_resume import APPS
from websocket_authorization import WebsocketAuthorization

CADDYFILE=Path("/etc/caddy/Caddyfile")
CADDY_SHA="5827f4b7f2e91acdca91f40a6ae4019e138c7151bca0da8e5137f5005cb2ea91"
PUBLIC_IP="192.168.50.186"
PORTS={"backend":8000,"websocket":9000,"frontend":8080}
SCOPE="COORDINATED-FIRST-CAPTURE-RESUME-NAS"
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def caddy_guard():
    s=CADDYFILE.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022,
         "Unsafe Caddy config")
    need(hashlib.sha256(target.trusted_file(CADDYFILE)).hexdigest()==CADDY_SHA,
         "Caddy configuration changed")
    need(target.prop("caddy","ActiveState")=="active","Caddy not active")
    pid=int(target.prop("caddy","MainPID"))
    need(pid>1 and Path("/proc/%d/exe"%pid).readlink()==Path("/usr/bin/caddy"),
         "Caddy process identity changed")
    argv=Path("/proc/%d/cmdline"%pid).read_bytes().rstrip(b"\0").split(b"\0")
    need(argv==[b"/usr/bin/caddy",b"run",b"--environ",b"--config",b"/etc/caddy/Caddyfile"],
         "Caddy launch changed")
    rows=target.command(("ss","-Hltnp","sport = :443")).splitlines()
    need(len(rows)==1 and PUBLIC_IP+":443" in rows[0] and
         re.search(r"\bpid="+str(pid)+r",",rows[0]),"HTTPS listener changed")
    need(target.prop("caddy","MainPID")==str(pid),"Caddy changed during inspection")
    # On-disk pin and process identity, not proof of imported/live config.
    return pid

def live_inventory(record):
    running={}
    allowed=set()
    addresses=set()
    for n,v in record["services"].items():
        cid=v["id"]
        o=json.loads(target.docker("inspect",cid))[0]
        state=o["State"]["Running"]
        need(type(state) is bool and target.identity(o,n,cid,state)==v,
             "Enrolled service identity changed")
        if state:
            running[n]=cid
            ip=o["NetworkSettings"]["Networks"][target.NET]["IPAddress"]
            need(bool(ip) and ip not in addresses,"Unexpected candidate address")
            addresses.add(ip)
            lines=target.docker("top",cid,"-eo","pid").splitlines()
            need(lines and lines[0].strip()=="PID","Unexpected PID inventory")
            allowed.update(int(x.strip()) for x in lines[1:])
        else:
            need(n in APPS,"Data service stopped")
    return running,allowed,addresses

def writer_snapshot(roots,allowed):
    # Host-visible open writable descriptors; not mmap/namespace/future proof.
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal() or int(proc.name) in allowed:
            continue
        try:
            for fd in (proc/"fd").iterdir():
                try:
                    link=os.readlink(fd)
                    if not link.startswith("/"):
                        continue
                    p=Path(link.removesuffix(" (deleted)"))
                    if not any(p==root or root in p.parents for root in roots):
                        continue
                    flags=next(l.split()[1] for l in (proc/"fdinfo"/fd.name).read_text().splitlines()
                               if l.startswith("flags:"))
                    need(int(flags,8)&os.O_ACCMODE not in (os.O_WRONLY,os.O_RDWR),
                         "Outside-active writable descriptor")
                except (FileNotFoundError,ProcessLookupError):
                    continue
        except (FileNotFoundError,ProcessLookupError):
            continue

def host_connections(addresses):
    rows=target.command(("ss","-Htanp")).splitlines()
    ssh=0
    active=[]
    for line in rows:
        f=line.split()
        need(len(f)>=5,"Invalid socket inventory")
        state=f[0]
        ends=[x.rpartition(":") for x in f[3:5]]
        need(all(sep for a,sep,p in ends),"Invalid socket endpoint")
        ips=[a.strip("[]").removeprefix("::ffff:") for a,sep,p in ends]
        if state=="ESTAB" and ends[0][2]=="22":
            ssh+=1
        if state not in ("LISTEN","TIME-WAIT") and any(a in addresses for a in ips):
            active.append((state,tuple(zip(ips,(p for a,sep,p in ends)))," ".join(f[5:])))
    need(ssh==1,"Retain only the single coordinated operator SSH session")
    return active

def host_quiet(addresses):
    need(not host_connections(addresses),"Host-to-candidate active TCP connection")

SETTLE_SECONDS=30
PROXY_FRONTEND="172.22.0.7"
PROXY_GATEWAY="172.22.0.1"

def proxy_owner(owner):
    # Accept only the exact currently running reviewed systemd proxy.
    # This is a wait classification, never an authorization to keep a socket.
    pid=target.prop(target.UNIT.name,"MainPID")
    need(pid.isdecimal() and int(pid)>1 and re.findall(r"\\bpid=(\\d+),",owner)==[pid],
         "Unexpected post-ping socket owner")
    exe=target.proxy_target(target.prop(target.UNIT.name,"ExecStart"))
    need(Path("/proc/"+pid+"/exe").readlink().resolve()==Path(exe).resolve()
         and target.prop(target.UNIT.name,"MainPID")==pid,
         "Post-ping proxy identity changed")
    return pid

def settle_proxy(addresses,check):
    """Bounded natural close of the one observed health-check upstream.

    No killing, no retry of HTTPS, no exemption in host_quiet. Other
    traffic, owner/tuple changes, extra SSH, timeout or failed guard stop.
    Polling snapshots do not prove absence of future or short-lived writers.
    """
    need(PROXY_FRONTEND in addresses,"Reviewed frontend address absent")
    deadline=time.monotonic()+SETTLE_SECONDS
    seen=None
    while True:
        check()
        need(time.monotonic()<deadline,"HTTPS proxy did not settle within bound")
        rows=host_connections(addresses)
        need(time.monotonic()<deadline,"HTTPS proxy did not settle within bound")
        if not rows:
            return
        need(len(rows)==1,"Unexpected multiple post-ping candidate connections")
        state,ends,owner=rows[0]
        need(state=="ESTAB" and ends[0][0]==PROXY_GATEWAY
             and ends[0][1].isdecimal() and 1<=int(ends[0][1])<=65535
             and ends[1]==(PROXY_FRONTEND,"8080"),
             "Unexpected post-ping candidate connection")
        identity=(ends,proxy_owner(owner))
        need(seen is None or seen==identity,"Post-ping socket changed")
        seen=identity
        time.sleep(min(1,max(0,deadline-time.monotonic())))

def quiet_snapshot(record):
    running,allowed,addresses=live_inventory(record)
    host_quiet(addresses)
    app_quiet(running)
    writer_snapshot([Path(p) for p in record["volumes"].values()],allowed)
    return addresses

def admission_ping(record,host,check):
    """Shared initial and pre-hold admission; never used for post-hold gates."""
    pid=caddy_guard()
    def guard():
        check()
        need(caddy_guard()==pid,"Caddy changed during admission")
    guard()
    need(target.probe()==record,"Active identity changed before HTTPS")
    addresses=quiet_snapshot(record)
    public_ping(host)
    settle_proxy(addresses,guard)
    guard()
    need(target.probe()==record,"Active identity changed after HTTPS")
    need(quiet_snapshot(record)==addresses,"Candidate addresses changed")
    guard()

def app_quiet(running):
    code="""from pathlib import Path
import sys
port=int(sys.argv[1])
for name in ('tcp','tcp6'):
    p=Path('/proc/net')/name
    if p.exists():
        for line in p.read_text().splitlines()[1:]:
            f=line.split()
            if int(f[1].rsplit(':',1)[1],16)==port and f[3] not in ('0A','06'):
                raise SystemExit(1)
"""
    for n in APPS:
        if n in running:
            target.docker("exec",running[n],target.BENCH+"/env/bin/python","-c",code,str(PORTS[n]))

def public_ping(host):
    """Verify normal hostname/certificate, exact host IP, no TLS bypass."""
    need(isinstance(host,str) and re.fullmatch(r"[A-Za-z0-9.-]{1,253}",host)
         and "." in host and not host.startswith(".") and not host.endswith("."),
         "Supply normal HTTPS hostname")
    answers={x[4][0] for x in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)}
    need(answers=={PUBLIC_IP},"Public DNS route differs from reviewed listener")
    c=http.client.HTTPSConnection(host,443,timeout=8,context=ssl.create_default_context())
    try:
        c.connect()
        need(c.sock.getpeername()[0]==PUBLIC_IP,"HTTPS peer differs")
        c.request("GET","/api/method/ping")
        r=c.getresponse()
        need(r.status==200 and json.loads(r.read(65536)).get("message")=="pong",
             "Normal HTTPS ping failed")
    finally:
        c.close()

class ManualGates:
    """Concrete snapshots plus separately approved operator coordination.

    approval_ref, scope and deadline must be supplied by a reviewed caller
    from authentic owner evidence. No generic boolean bypass or scheduler.
    Public named-user login remains an operator check, not inferred from ping.
    """
    def __init__(self,record,authorization,host,scope,approval_ref,deadline):
        need(type(authorization) is WebsocketAuthorization and scope==SCOPE
             and isinstance(approval_ref,str) and bool(approval_ref.strip())
             and deadline.tzinfo is not None and deadline.utcoffset() is not None,
             "Explicit first-capture coordination required")
        need(sc.record_id(record)==authorization.record_id,"Wrong coordination target")
        self.record=record
        self.authorization=authorization
        self.host=host
        self.deadline=deadline
        self.caddy_pid=None

    def _check(self,record):
        need(record==self.record and datetime.now(timezone.utc)<self.deadline,
             "Coordination window ended or target changed")
        pid=caddy_guard()
        need(self.caddy_pid is None or self.caddy_pid==pid,"Caddy restarted")
        self.caddy_pid=pid

    def _quiet(self,record,held):
        self._check(record)
        if held:
            need(all(target.prop(u,"ActiveState")=="inactive"
                     for u in (target.SOCKET,target.UNIT.name)),"Ingress not held")
        quiet_snapshot(record)

    def before_hold(self,record):
        self._check(record)
        self.authorization.require(sc.record_id(record),record["services"]["websocket"]["id"])
        admission_ping(record,self.host,lambda:self._check(record))
        self.authorization.require(sc.record_id(record),record["services"]["websocket"]["id"])
        self._quiet(record,False)

    def drained(self,record):
        self._quiet(record,True)

    def writers_held(self,record):
        self._quiet(record,True)

    def public_verified(self,record):
        self._check(record)
        public_ping(self.host)
