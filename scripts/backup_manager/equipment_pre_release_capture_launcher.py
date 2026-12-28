"""One new manually approved equipment pre-release managed backup, reusing the verified capture implementation.

No scheduling, pruning, auto recovery, or default execution. The operator
must have separately approved this exact run in the conversation and confirm
exclusive access and named browser login before typing the local attestation.
This root operator is the trust boundary; the receipt is not a digital
signature or proof that future privileged writers cannot exist.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys
import tempfile

STAGE=Path("/home/ccpcadmin/.ccpc-active-probe-9002d46")
OLD="98e71d494f4fd35733eaed7c5beae9f1ec3fd9ce"
BASE_BUNDLE="ee3a67b081df83e6a37dc8a7b8913ba8de7c31fe"
BUNDLE="f3029ee076daf6879491ac9d7051b401c3c696f1"
PATCH=(
    (b"650ee2eaaf7c06a9400252cb5e0e773651cc421d0c0107dad7271b8754973",
     b"650ee2eaaf7c06a9400252cb5e0e773651cc421d0c0107dad5797271b8754973"),
    (b"f6907e2ba37b58f63eab60c2095c6e726c383ba9",
     b"59f3b7aa325f51d6be54e2d5b36e572fb8d2cede"),
    (b"030cf888fe61a381ae1b3915b565740d2afe423a",
     b"e9d9d20714151edd6067991a6f7558002e5475a5"),
)
SETTLE_PATCH=(
    (b"Module sources are embedded verbatim from review commit\ne9d9d20714151edd6067991a6f7558002e5475a5. Verify the outer Git blob from",b"Module sources are embedded verbatim from the reviewed backup branch;\nmanual_gates includes the bounded HTTPS settle correction. Verify the outer Git blob from"),
    (b"    (\"manual_gates\", \"ba6e5fc87d325db57547146a96ab66b0d24a1d74\", \"\\\"\\\"\\\"Coordinated first-capture gates, review-only; no live CLI or approval issuer.\\n\\nOperator must explicitly arrange an exclusive maintenance window (no users,\\nintegrations, SSH tunnels, local jobs or direct writers). Snapshot checks are\\nnot access enforcement and cannot exclude a future privileged/remote writer.\\nNever use these gates for unattended recurring backups.\\n\\\"\\\"\\\"\\nimport hashlib\\nimport http.client\\nimport json\\nimport os\\nfrom pathlib import Path\\nimport re\\nimport socket\\nimport ssl\\nimport stat\\nfrom datetime import datetime, timezone\\nimport active_target as target\\nimport service_control as sc\\nfrom hold_resume import APPS\\nfrom websocket_authorization import WebsocketAuthorization\\n\\nCADDYFILE=Path(\\\"/etc/caddy/Caddyfile\\\")\\nCADDY_SHA=\\\"5827f4b7f2e91acdca91f40a6ae4019e138c7151bca0da8e5137f5005cb2ea91\\\"\\nPUBLIC_IP=\\\"192.168.50.186\\\"\\nPORTS={\\\"backend\\\":8000,\\\"websocket\\\":9000,\\\"frontend\\\":8080}\\nSCOPE=\\\"COORDINATED-FIRST-CAPTURE-RESUME-NAS\\\"\\ndef need(ok,msg):\\n    if not ok:\\n        raise RuntimeError(msg)\\n\\ndef caddy_guard():\\n    s=CADDYFILE.lstat()\\n    need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022,\\n         \\\"Unsafe Caddy config\\\")\\n    need(hashlib.sha256(target.trusted_file(CADDYFILE)).hexdigest()==CADDY_SHA,\\n         \\\"Caddy configuration changed\\\")\\n    need(target.prop(\\\"caddy\\\",\\\"ActiveState\\\")==\\\"active\\\",\\\"Caddy not active\\\")\\n    pid=int(target.prop(\\\"caddy\\\",\\\"MainPID\\\"))\\n    need(pid>1 and Path(\\\"/proc/%d/exe\\\"%pid).readlink()==Path(\\\"/usr/bin/caddy\\\"),\\n         \\\"Caddy process identity changed\\\")\\n    argv=Path(\\\"/proc/%d/cmdline\\\"%pid).read_bytes().rstrip(b\\\"\\\\0\\\").split(b\\\"\\\\0\\\")\\n    need(argv==[b\\\"/usr/bin/caddy\\\",b\\\"run\\\",b\\\"--environ\\\",b\\\"--config\\\",b\\\"/etc/caddy/Caddyfile\\\"],\\n         \\\"Caddy launch changed\\\")\\n    rows=target.command((\\\"ss\\\",\\\"-Hltnp\\\",\\\"sport = :443\\\")).splitlines()\\n    need(len(rows)==1 and PUBLIC_IP+\\\":443\\\" in rows[0] and\\n         re.search(r\\\"\\\\bpid=\\\"+str(pid)+r\\\",\\\",rows[0]),\\\"HTTPS listener changed\\\")\\n    need(target.prop(\\\"caddy\\\",\\\"MainPID\\\")==str(pid),\\\"Caddy changed during inspection\\\")\\n    # On-disk pin and process identity, not proof of imported/live config.\\n    return pid\\n\\ndef live_inventory(record):\\n    running={}\\n    allowed=set()\\n    addresses=set()\\n    for n,v in record[\\\"services\\\"].items():\\n        cid=v[\\\"id\\\"]\\n        o=json.loads(target.docker(\\\"inspect\\\",cid))[0]\\n        state=o[\\\"State\\\"][\\\"Running\\\"]\\n        need(type(state) is bool and target.identity(o,n,cid,state)==v,\\n             \\\"Enrolled service identity changed\\\")\\n        if state:\\n            running[n]=cid\\n            ip=o[\\\"NetworkSettings\\\"][\\\"Networks\\\"][target.NET][\\\"IPAddress\\\"]\\n            need(bool(ip) and ip not in addresses,\\\"Unexpected candidate address\\\")\\n            addresses.add(ip)\\n            lines=target.docker(\\\"top\\\",cid,\\\"-eo\\\",\\\"pid\\\").splitlines()\\n            need(lines and lines[0].strip()==\\\"PID\\\",\\\"Unexpected PID inventory\\\")\\n            allowed.update(int(x.strip()) for x in lines[1:])\\n        else:\\n            need(n in APPS,\\\"Data service stopped\\\")\\n    return running,allowed,addresses\\n\\ndef writer_snapshot(roots,allowed):\\n    # Host-visible open writable descriptors; not mmap/namespace/future proof.\\n    for proc in Path(\\\"/proc\\\").iterdir():\\n        if not proc.name.isdecimal() or int(proc.name) in allowed:\\n            continue\\n        try:\\n            for fd in (proc/\\\"fd\\\").iterdir():\\n                try:\\n                    link=os.readlink(fd)\\n                    if not link.startswith(\\\"/\\\"):\\n                        continue\\n                    p=Path(link.removesuffix(\\\" (deleted)\\\"))\\n                    if not any(p==root or root in p.parents for root in roots):\\n                        continue\\n                    flags=next(l.split()[1] for l in (proc/\\\"fdinfo\\\"/fd.name).read_text().splitlines()\\n                               if l.startswith(\\\"flags:\\\"))\\n                    need(int(flags,8)&os.O_ACCMODE not in (os.O_WRONLY,os.O_RDWR),\\n                         \\\"Outside-active writable descriptor\\\")\\n                except (FileNotFoundError,ProcessLookupError):\\n                    continue\\n        except (FileNotFoundError,ProcessLookupError):\\n            continue\\n\\ndef host_quiet(addresses):\\n    rows=target.command((\\\"ss\\\",\\\"-Htan\\\")).splitlines()\\n    ssh=0\\n    for line in rows:\\n        f=line.split()\\n        need(len(f)>=5,\\\"Invalid socket inventory\\\")\\n        state=f[0]\\n        ends=[x.rpartition(\\\":\\\") for x in f[3:5]]\\n        need(all(sep for a,sep,p in ends),\\\"Invalid socket endpoint\\\")\\n        if state==\\\"ESTAB\\\" and ends[0][2]==\\\"22\\\":\\n            ssh+=1\\n        if state not in (\\\"LISTEN\\\",\\\"TIME-WAIT\\\"):\\n            need(not any(a.strip(\\\"[]\\\").removeprefix(\\\"::ffff:\\\") in addresses\\n                         for a,sep,p in ends),\\\"Host-to-candidate active TCP connection\\\")\\n    need(ssh==1,\\\"Retain only the single coordinated operator SSH session\\\")\\n\\ndef app_quiet(running):\\n    code=\\\"\\\"\\\"from pathlib import Path\\nimport sys\\nport=int(sys.argv[1])\\nfor name in ('tcp','tcp6'):\\n    p=Path('/proc/net')/name\\n    if p.exists():\\n        for line in p.read_text().splitlines()[1:]:\\n            f=line.split()\\n            if int(f[1].rsplit(':',1)[1],16)==port and f[3] not in ('0A','06'):\\n                raise SystemExit(1)\\n\\\"\\\"\\\"\\n    for n in APPS:\\n        if n in running:\\n            target.docker(\\\"exec\\\",running[n],target.BENCH+\\\"/env/bin/python\\\",\\\"-c\\\",code,str(PORTS[n]))\\n\\ndef public_ping(host):\\n    \\\"\\\"\\\"Verify normal hostname/certificate, exact host IP, no TLS bypass.\\\"\\\"\\\"\\n    need(isinstance(host,str) and re.fullmatch(r\\\"[A-Za-z0-9.-]{1,253}\\\",host)\\n         and \\\".\\\" in host and not host.startswith(\\\".\\\") and not host.endswith(\\\".\\\"),\\n         \\\"Supply normal HTTPS hostname\\\")\\n    answers={x[4][0] for x in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)}\\n    need(answers=={PUBLIC_IP},\\\"Public DNS route differs from reviewed listener\\\")\\n    c=http.client.HTTPSConnection(host,443,timeout=8,context=ssl.create_default_context())\\n    try:\\n        c.connect()\\n        need(c.sock.getpeername()[0]==PUBLIC_IP,\\\"HTTPS peer differs\\\")\\n        c.request(\\\"GET\\\",\\\"/api/method/ping\\\")\\n        r=c.getresponse()\\n        need(r.status==200 and json.loads(r.read(65536)).get(\\\"message\\\")==\\\"pong\\\",\\n             \\\"Normal HTTPS ping failed\\\")\\n    finally:\\n        c.close()\\n\\nclass ManualGates:\\n    \\\"\\\"\\\"Concrete snapshots plus separately approved operator coordination.\\n\\n    approval_ref, scope and deadline must be supplied by a reviewed caller\\n    from authentic owner evidence. No generic boolean bypass or scheduler.\\n    Public named-user login remains an operator check, not inferred from ping.\\n    \\\"\\\"\\\"\\n    def __init__(self,record,authorization,host,scope,approval_ref,deadline):\\n        need(type(authorization) is WebsocketAuthorization and scope==SCOPE\\n             and isinstance(approval_ref,str) and bool(approval_ref.strip())\\n             and deadline.tzinfo is not None and deadline.utcoffset() is not None,\\n             \\\"Explicit first-capture coordination required\\\")\\n        need(sc.record_id(record)==authorization.record_id,\\\"Wrong coordination target\\\")\\n        self.record=record\\n        self.authorization=authorization\\n        self.host=host\\n        self.deadline=deadline\\n        self.caddy_pid=None\\n\\n    def _check(self,record):\\n        need(record==self.record and datetime.now(timezone.utc)<self.deadline,\\n             \\\"Coordination window ended or target changed\\\")\\n        pid=caddy_guard()\\n        need(self.caddy_pid is None or self.caddy_pid==pid,\\\"Caddy restarted\\\")\\n        self.caddy_pid=pid\\n\\n    def _quiet(self,record,held):\\n        self._check(record)\\n        if held:\\n            need(all(target.prop(u,\\\"ActiveState\\\")==\\\"inactive\\\"\\n                     for u in (target.SOCKET,target.UNIT.name)),\\\"Ingress not held\\\")\\n        running,allowed,addresses=live_inventory(record)\\n        host_quiet(addresses)\\n        app_quiet(running)\\n        writer_snapshot([Path(p) for p in record[\\\"volumes\\\"].values()],allowed)\\n\\n    def before_hold(self,record):\\n        self._check(record)\\n        self.authorization.require(sc.record_id(record),record[\\\"services\\\"][\\\"websocket\\\"][\\\"id\\\"])\\n        public_ping(self.host)\\n        # Reject a busy application before maintenance. Do not retry or\\n        # interrupt an in-flight request to manufacture quiet.\\n        self._quiet(record,False)\\n\\n    def drained(self,record):\\n        self._quiet(record,True)\\n\\n    def writers_held(self,record):\\n        self._quiet(record,True)\\n\\n    def public_verified(self,record):\\n        self._check(record)\\n        public_ping(self.host)\\n\"),",b"    (\"manual_gates\", \"e1217217d38633a7edadd6e64a0d20e86cde49e8\", \"\\\"\\\"\\\"Coordinated first-capture gates, review-only; no live CLI or approval issuer.\\n\\nOperator must explicitly arrange an exclusive maintenance window (no users,\\nintegrations, SSH tunnels, local jobs or direct writers). Snapshot checks are\\nnot access enforcement and cannot exclude a future privileged/remote writer.\\nNever use these gates for unattended recurring backups.\\n\\\"\\\"\\\"\\nimport hashlib\\nimport http.client\\nimport json\\nimport os\\nfrom pathlib import Path\\nimport re\\nimport socket\\nimport ssl\\nimport stat\\nimport time\\nfrom datetime import datetime, timezone\\nimport active_target as target\\nimport service_control as sc\\nfrom hold_resume import APPS\\nfrom websocket_authorization import WebsocketAuthorization\\n\\nCADDYFILE=Path(\\\"/etc/caddy/Caddyfile\\\")\\nCADDY_SHA=\\\"5827f4b7f2e91acdca91f40a6ae4019e138c7151bca0da8e5137f5005cb2ea91\\\"\\nPUBLIC_IP=\\\"192.168.50.186\\\"\\nPORTS={\\\"backend\\\":8000,\\\"websocket\\\":9000,\\\"frontend\\\":8080}\\nSCOPE=\\\"COORDINATED-FIRST-CAPTURE-RESUME-NAS\\\"\\ndef need(ok,msg):\\n    if not ok:\\n        raise RuntimeError(msg)\\n\\ndef caddy_guard():\\n    s=CADDYFILE.lstat()\\n    need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022,\\n         \\\"Unsafe Caddy config\\\")\\n    need(hashlib.sha256(target.trusted_file(CADDYFILE)).hexdigest()==CADDY_SHA,\\n         \\\"Caddy configuration changed\\\")\\n    need(target.prop(\\\"caddy\\\",\\\"ActiveState\\\")==\\\"active\\\",\\\"Caddy not active\\\")\\n    pid=int(target.prop(\\\"caddy\\\",\\\"MainPID\\\"))\\n    need(pid>1 and Path(\\\"/proc/%d/exe\\\"%pid).readlink()==Path(\\\"/usr/bin/caddy\\\"),\\n         \\\"Caddy process identity changed\\\")\\n    argv=Path(\\\"/proc/%d/cmdline\\\"%pid).read_bytes().rstrip(b\\\"\\\\0\\\").split(b\\\"\\\\0\\\")\\n    need(argv==[b\\\"/usr/bin/caddy\\\",b\\\"run\\\",b\\\"--environ\\\",b\\\"--config\\\",b\\\"/etc/caddy/Caddyfile\\\"],\\n         \\\"Caddy launch changed\\\")\\n    rows=target.command((\\\"ss\\\",\\\"-Hltnp\\\",\\\"sport = :443\\\")).splitlines()\\n    need(len(rows)==1 and PUBLIC_IP+\\\":443\\\" in rows[0] and\\n         re.search(r\\\"\\\\bpid=\\\"+str(pid)+r\\\",\\\",rows[0]),\\\"HTTPS listener changed\\\")\\n    need(target.prop(\\\"caddy\\\",\\\"MainPID\\\")==str(pid),\\\"Caddy changed during inspection\\\")\\n    # On-disk pin and process identity, not proof of imported/live config.\\n    return pid\\n\\ndef live_inventory(record):\\n    running={}\\n    allowed=set()\\n    addresses=set()\\n    for n,v in record[\\\"services\\\"].items():\\n        cid=v[\\\"id\\\"]\\n        o=json.loads(target.docker(\\\"inspect\\\",cid))[0]\\n        state=o[\\\"State\\\"][\\\"Running\\\"]\\n        need(type(state) is bool and target.identity(o,n,cid,state)==v,\\n             \\\"Enrolled service identity changed\\\")\\n        if state:\\n            running[n]=cid\\n            ip=o[\\\"NetworkSettings\\\"][\\\"Networks\\\"][target.NET][\\\"IPAddress\\\"]\\n            need(bool(ip) and ip not in addresses,\\\"Unexpected candidate address\\\")\\n            addresses.add(ip)\\n            lines=target.docker(\\\"top\\\",cid,\\\"-eo\\\",\\\"pid\\\").splitlines()\\n            need(lines and lines[0].strip()==\\\"PID\\\",\\\"Unexpected PID inventory\\\")\\n            allowed.update(int(x.strip()) for x in lines[1:])\\n        else:\\n            need(n in APPS,\\\"Data service stopped\\\")\\n    return running,allowed,addresses\\n\\ndef writer_snapshot(roots,allowed):\\n    # Host-visible open writable descriptors; not mmap/namespace/future proof.\\n    for proc in Path(\\\"/proc\\\").iterdir():\\n        if not proc.name.isdecimal() or int(proc.name) in allowed:\\n            continue\\n        try:\\n            for fd in (proc/\\\"fd\\\").iterdir():\\n                try:\\n                    link=os.readlink(fd)\\n                    if not link.startswith(\\\"/\\\"):\\n                        continue\\n                    p=Path(link.removesuffix(\\\" (deleted)\\\"))\\n                    if not any(p==root or root in p.parents for root in roots):\\n                        continue\\n                    flags=next(l.split()[1] for l in (proc/\\\"fdinfo\\\"/fd.name).read_text().splitlines()\\n                               if l.startswith(\\\"flags:\\\"))\\n                    need(int(flags,8)&os.O_ACCMODE not in (os.O_WRONLY,os.O_RDWR),\\n                         \\\"Outside-active writable descriptor\\\")\\n                except (FileNotFoundError,ProcessLookupError):\\n                    continue\\n        except (FileNotFoundError,ProcessLookupError):\\n            continue\\n\\ndef host_connections(addresses):\\n    rows=target.command((\\\"ss\\\",\\\"-Htanp\\\")).splitlines()\\n    ssh=0\\n    active=[]\\n    for line in rows:\\n        f=line.split()\\n        need(len(f)>=5,\\\"Invalid socket inventory\\\")\\n        state=f[0]\\n        ends=[x.rpartition(\\\":\\\") for x in f[3:5]]\\n        need(all(sep for a,sep,p in ends),\\\"Invalid socket endpoint\\\")\\n        ips=[a.strip(\\\"[]\\\").removeprefix(\\\"::ffff:\\\") for a,sep,p in ends]\\n        if state==\\\"ESTAB\\\" and ends[0][2]==\\\"22\\\":\\n            ssh+=1\\n        if state not in (\\\"LISTEN\\\",\\\"TIME-WAIT\\\") and any(a in addresses for a in ips):\\n            active.append((state,tuple(zip(ips,(p for a,sep,p in ends))),\\\" \\\".join(f[5:])))\\n    need(ssh==1,\\\"Retain only the single coordinated operator SSH session\\\")\\n    return active\\n\\ndef host_quiet(addresses):\\n    need(not host_connections(addresses),\\\"Host-to-candidate active TCP connection\\\")\\n\\nSETTLE_SECONDS=30\\nPROXY_FRONTEND=\\\"172.22.0.7\\\"\\nPROXY_GATEWAY=\\\"172.22.0.1\\\"\\n\\ndef proxy_owner(owner):\\n    # Accept only the exact currently running reviewed systemd proxy.\\n    # This is a wait classification, never an authorization to keep a socket.\\n    pid=target.prop(target.UNIT.name,\\\"MainPID\\\")\\n    need(pid.isdecimal() and int(pid)>1 and re.findall(r\\\"\\\\bpid=(\\\\d+),\\\",owner)==[pid],\\n         \\\"Unexpected post-ping socket owner\\\")\\n    exe=target.proxy_target(target.prop(target.UNIT.name,\\\"ExecStart\\\"))\\n    need(Path(\\\"/proc/\\\"+pid+\\\"/exe\\\").readlink().resolve()==Path(exe).resolve()\\n         and target.prop(target.UNIT.name,\\\"MainPID\\\")==pid,\\n         \\\"Post-ping proxy identity changed\\\")\\n    return pid\\n\\ndef settle_proxy(addresses,check):\\n    \\\"\\\"\\\"Bounded natural close of the one observed health-check upstream.\\n\\n    No killing, no retry of HTTPS, no exemption in host_quiet. Other\\n    traffic, owner/tuple changes, extra SSH, timeout or failed guard stop.\\n    Polling snapshots do not prove absence of future or short-lived writers.\\n    \\\"\\\"\\\"\\n    need(PROXY_FRONTEND in addresses,\\\"Reviewed frontend address absent\\\")\\n    deadline=time.monotonic()+SETTLE_SECONDS\\n    seen=None\\n    while True:\\n        check()\\n        need(time.monotonic()<deadline,\\\"HTTPS proxy did not settle within bound\\\")\\n        rows=host_connections(addresses)\\n        need(time.monotonic()<deadline,\\\"HTTPS proxy did not settle within bound\\\")\\n        if not rows:\\n            return\\n        need(len(rows)==1,\\\"Unexpected multiple post-ping candidate connections\\\")\\n        state,ends,owner=rows[0]\\n        need(state==\\\"ESTAB\\\" and ends[0][0]==PROXY_GATEWAY\\n             and ends[0][1].isdecimal() and 1<=int(ends[0][1])<=65535\\n             and ends[1]==(PROXY_FRONTEND,\\\"8080\\\"),\\n             \\\"Unexpected post-ping candidate connection\\\")\\n        identity=(ends,proxy_owner(owner))\\n        need(seen is None or seen==identity,\\\"Post-ping socket changed\\\")\\n        seen=identity\\n        time.sleep(min(1,max(0,deadline-time.monotonic())))\\n\\ndef quiet_snapshot(record):\\n    running,allowed,addresses=live_inventory(record)\\n    host_quiet(addresses)\\n    app_quiet(running)\\n    writer_snapshot([Path(p) for p in record[\\\"volumes\\\"].values()],allowed)\\n    return addresses\\n\\ndef admission_ping(record,host,check):\\n    \\\"\\\"\\\"Shared initial and pre-hold admission; never used for post-hold gates.\\\"\\\"\\\"\\n    pid=caddy_guard()\\n    def guard():\\n        check()\\n        need(caddy_guard()==pid,\\\"Caddy changed during admission\\\")\\n    guard()\\n    need(target.probe()==record,\\\"Active identity changed before HTTPS\\\")\\n    addresses=quiet_snapshot(record)\\n    public_ping(host)\\n    settle_proxy(addresses,guard)\\n    guard()\\n    need(target.probe()==record,\\\"Active identity changed after HTTPS\\\")\\n    need(quiet_snapshot(record)==addresses,\\\"Candidate addresses changed\\\")\\n    guard()\\n\\ndef app_quiet(running):\\n    code=\\\"\\\"\\\"from pathlib import Path\\nimport sys\\nport=int(sys.argv[1])\\nfor name in ('tcp','tcp6'):\\n    p=Path('/proc/net')/name\\n    if p.exists():\\n        for line in p.read_text().splitlines()[1:]:\\n            f=line.split()\\n            if int(f[1].rsplit(':',1)[1],16)==port and f[3] not in ('0A','06'):\\n                raise SystemExit(1)\\n\\\"\\\"\\\"\\n    for n in APPS:\\n        if n in running:\\n            target.docker(\\\"exec\\\",running[n],target.BENCH+\\\"/env/bin/python\\\",\\\"-c\\\",code,str(PORTS[n]))\\n\\ndef public_ping(host):\\n    \\\"\\\"\\\"Verify normal hostname/certificate, exact host IP, no TLS bypass.\\\"\\\"\\\"\\n    need(isinstance(host,str) and re.fullmatch(r\\\"[A-Za-z0-9.-]{1,253}\\\",host)\\n         and \\\".\\\" in host and not host.startswith(\\\".\\\") and not host.endswith(\\\".\\\"),\\n         \\\"Supply normal HTTPS hostname\\\")\\n    answers={x[4][0] for x in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)}\\n    need(answers=={PUBLIC_IP},\\\"Public DNS route differs from reviewed listener\\\")\\n    c=http.client.HTTPSConnection(host,443,timeout=8,context=ssl.create_default_context())\\n    try:\\n        c.connect()\\n        need(c.sock.getpeername()[0]==PUBLIC_IP,\\\"HTTPS peer differs\\\")\\n        c.request(\\\"GET\\\",\\\"/api/method/ping\\\")\\n        r=c.getresponse()\\n        need(r.status==200 and json.loads(r.read(65536)).get(\\\"message\\\")==\\\"pong\\\",\\n             \\\"Normal HTTPS ping failed\\\")\\n    finally:\\n        c.close()\\n\\nclass ManualGates:\\n    \\\"\\\"\\\"Concrete snapshots plus separately approved operator coordination.\\n\\n    approval_ref, scope and deadline must be supplied by a reviewed caller\\n    from authentic owner evidence. No generic boolean bypass or scheduler.\\n    Public named-user login remains an operator check, not inferred from ping.\\n    \\\"\\\"\\\"\\n    def __init__(self,record,authorization,host,scope,approval_ref,deadline):\\n        need(type(authorization) is WebsocketAuthorization and scope==SCOPE\\n             and isinstance(approval_ref,str) and bool(approval_ref.strip())\\n             and deadline.tzinfo is not None and deadline.utcoffset() is not None,\\n             \\\"Explicit first-capture coordination required\\\")\\n        need(sc.record_id(record)==authorization.record_id,\\\"Wrong coordination target\\\")\\n        self.record=record\\n        self.authorization=authorization\\n        self.host=host\\n        self.deadline=deadline\\n        self.caddy_pid=None\\n\\n    def _check(self,record):\\n        need(record==self.record and datetime.now(timezone.utc)<self.deadline,\\n             \\\"Coordination window ended or target changed\\\")\\n        pid=caddy_guard()\\n        need(self.caddy_pid is None or self.caddy_pid==pid,\\\"Caddy restarted\\\")\\n        self.caddy_pid=pid\\n\\n    def _quiet(self,record,held):\\n        self._check(record)\\n        if held:\\n            need(all(target.prop(u,\\\"ActiveState\\\")==\\\"inactive\\\"\\n                     for u in (target.SOCKET,target.UNIT.name)),\\\"Ingress not held\\\")\\n        quiet_snapshot(record)\\n\\n    def before_hold(self,record):\\n        self._check(record)\\n        self.authorization.require(sc.record_id(record),record[\\\"services\\\"][\\\"websocket\\\"][\\\"id\\\"])\\n        admission_ping(record,self.host,lambda:self._check(record))\\n        self.authorization.require(sc.record_id(record),record[\\\"services\\\"][\\\"websocket\\\"][\\\"id\\\"])\\n        self._quiet(record,False)\\n\\n    def drained(self,record):\\n        self._quiet(record,True)\\n\\n    def writers_held(self,record):\\n        self._quiet(record,True)\\n\\n    def public_verified(self,record):\\n        self._check(record)\\n        public_ping(self.host)\\n\"),"),
)
CA_SHA="59bfc148656e305996c1b4c0292e7f5baea8e092ae92ebe0b44e432537d24681"
CA_THUMB="9adb891acafb5442cb8a9dbf784051da2dd6c6f0"
HOST="ccpcerp.internal"
RECORD="e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb"
WINDOW=120
NEW_RUN="dec28028e9c44743b33d44aef21a1180"
PRIOR_RUN="c6f5696a5c403f456aeb56e7d993a779"
PRIOR_SET="b8233230eba346c38f202b0ec5f923af"
PRIOR_MANIFEST="84d38fb12e6d3f5ef3e6b056875f24225339ed6c4e79b553e676408c1d2aaf69"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()

def read_source(path,limit):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and 0<s.st_size<=limit,"Unsafe staged file")
        data=f.read(limit+1)
        need(len(data)==s.st_size,"Staged file changed")
        return data

def corrected(data):
    if blob(data)==OLD:
        for old,new in PATCH:
            need(data.count(old)==1,"Unexpected source correction count")
            data=data.replace(old,new)
    if blob(data)==BASE_BUNDLE:
        for old,new in SETTLE_PATCH:
            need(data.count(old)==1,"Unexpected settle correction count")
            data=data.replace(old,new)
    need(blob(data)==BUNDLE,"Corrected bundle identity mismatch")
    return data

def load():
    p=STAGE/"first_capture_bundle.py"
    data=corrected(read_source(p,256*1024))
    env={"__name__":"ccpc_pinned_bundle","__file__":str(p)}
    exec(compile(data,str(p),"exec"),env)
    modules=env["load_modules"]()
    print("PASS: Corrected outer bundle and 15 embedded source blobs",flush=True)
    return modules

def ca_bytes():
    data=read_source(STAGE/"ccpc-root-ca.cer",8192)
    need(len(data)==1391 and hashlib.sha256(data).hexdigest()==CA_SHA
         and hashlib.sha1(data).hexdigest()==CA_THUMB,"Trusted Windows CA mismatch")
    return data

@contextmanager
def trust():
    # Use only the already authenticated public certificate for this process.
    old={k:os.environ.get(k) for k in ("SSL_CERT_FILE","SSL_CERT_DIR")}
    with tempfile.TemporaryDirectory(prefix="ccpc-ca-") as d:
        pem=Path(d)/"root-ca.pem"
        pem.write_text(ssl.DER_cert_to_PEM_cert(ca_bytes()))
        out=subprocess.check_output(("openssl","x509","-in",str(pem),"-noout",
                                     "-ext","basicConstraints"),text=True,timeout=10)
        need("CA:TRUE" in out,"Invalid CA constraints")
        subprocess.run(("openssl","verify","-check_ss_sig","-CAfile",str(pem),str(pem)),
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       timeout=10,check=True)
        os.environ["SSL_CERT_FILE"]=str(pem)
        os.environ["SSL_CERT_DIR"]=d
        try:
            yield
        finally:
            for k,v in old.items():
                if v is None:
                    os.environ.pop(k,None)
                else:
                    os.environ[k]=v

def confirm(expected):
    # No redirected stdin or command-line flag substitutes for local operator.
    # Open separate unidirectional streams: terminals are not seekable.
    with open("/dev/tty","w",encoding="utf-8") as out:
        out.write("Type exactly to confirm the separately approved operation:\n"+expected+"\n> ")
        out.flush()
    with open("/dev/tty","r",encoding="utf-8") as inp:
        need(inp.readline().rstrip("\r\n")==expected,"Operator did not confirm")

def validate_run(run):
    need(isinstance(run,str) and re.fullmatch("[0-9a-f]{32}",run),"Invalid approved run ID")

def validate_ref(ref):
    need(isinstance(ref,str) and 1<=len(ref)<=256 and "\n" not in ref
         and ref.strip()==ref,"Explicit external approval reference required")

def host_guard():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==0
         and os.environ.get("SUDO_USER")=="ccpcadmin"
         and socket.gethostname().split(".")[0]=="ccpcerp-prod",
         "Wrong host, operator or Python isolation")
    os.umask(0o077)

def exact_record(m):
    sc=m["service_control"]
    record=sc.load_record()
    need(sc.record_id(record)==RECORD==m["first_capture"].EXPECTED_RECORD,
         "Wrong enrolled record")
    return record

def receipt_bytes(m,record,run,ref,start,end):
    wa=m["websocket_authorization"]
    return m["capture_local"].encode({"schema":1,"scope":wa.SCOPE,
        "run_id":run,"record_id":RECORD,"container_id":record["services"]["websocket"]["id"],
        "approved_at":start.isoformat(),"expires_at":end.isoformat(),
        "owner_approval_ref":ref})

def history(m,run):
    """Admission only. Do not create, modify, clear or replay any old journal."""
    fc=m["first_capture"];t=m["active_target"];bs=m["backup_set"]
    need(run==NEW_RUN and run!=PRIOR_RUN,"Wrong approved equipment backup run")
    current=fc.RUNS/run
    need(not os.path.lexists(current),"Equipment backup run already exists; inspect only")
    fc.prior_runs(current)
    def receipt(path):
        data=t.trusted_file(path)
        need(len(data)<=65536,"Oversized prior receipt")
        return json.loads(data)
    runs=set()
    sets=set()
    for p in fc.RUNS.iterdir():
        local=receipt(p/"local-receipt.json")
        nas=receipt(p/"nas-receipt.json")
        need(type(local) is dict and local==nas,"Prior local/NAS receipts differ")
        sid=local.get("run_id")
        need(isinstance(sid,str) and re.fullmatch("[0-9a-f]{32}",sid)
             and sid not in sets,"Invalid or duplicate prior backup set")
        need(bs.verify(fc.SETS/sid,RECORD,local.get("manifest"))==local,
             "Prior local backup does not match receipt")
        if p.name==PRIOR_RUN:
            need(sid==PRIOR_SET and local.get("manifest")==PRIOR_MANIFEST,
                 "Known completed first backup identity changed")
        runs.add(p.name)
        sets.add(sid)
    need(PRIOR_RUN in runs and sets=={p.name for p in fc.SETS.iterdir()},
         "Missing known backup or unmatched prior set")
    print("PASS: Historical backup journals and local/NAS receipts preserved and verified",flush=True)

def issue(m,run,ref):
    """Called only after local confirmation of the one new backup.

    Preserve old managed roots. Fresh full admission is required after the
    same lock is reacquired by the unchanged capture coordinator.
    """
    sc=m["service_control"];fc=m["first_capture"];t=m["active_target"]
    mg=m["manual_gates"];local=m["capture_local"];wa=m["websocket_authorization"]
    with sc.exclusive_lock(sc.LOCK):
        record=exact_record(m)
        need(t.probe()==record,"Active identity changed")
        history(m,run)
        # Fail before creating run records if the coordinated window is not quiet.
        mg.admission_ping(record,HOST,mg.caddy_guard)
        for n in t.APPS:
            m["verified_lifecycle"].snapshot(record["services"][n]["id"],n,record)
        fc.capacity(t.RUN,fc.allowance(record))
        need(t.probe()==record,"Active identity changed")
        mg.quiet_snapshot(record)
        start=datetime.now(timezone.utc)
        end=start+timedelta(minutes=WINDOW)
        m["bound_run"].private(t.RUN)
        # Existing root-private managed roots were verified above; append only.
        history(m,run)
        directory=fc.RUNS/run
        directory.mkdir(mode=0o700)
        local.syncdir(fc.RUNS)
        data=receipt_bytes(m,record,run,ref,start,end)
        digest=hashlib.sha256(data).hexdigest()
        with os.fdopen(os.open(directory/wa.RECEIPT,
                              os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,
                              0o600),"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        local.syncdir(directory)
        auth=wa.WebsocketAuthorization(directory,run,RECORD,
                                       record["services"]["websocket"]["id"],digest)
        auth.require(RECORD,auth.cid)
        print("ISSUED:",json.dumps({"maintenance_run":run,"receipt_sha256":digest,
             "record_id":RECORD,"expires_at":end.isoformat()},sort_keys=True),flush=True)
        return record,auth,end

def execute(m,run,ref):
    validate_run(run);validate_ref(ref)
    need(run==NEW_RUN,"Wrong approved equipment backup run")
    m["nas_mount"].NasMount.preflight()
    sc=m["service_control"]
    with sc.exclusive_lock(sc.LOCK):
        record=exact_record(m)
        need(m["active_target"].probe()==record,"Active identity changed")
        history(m,run)
    confirm("APPROVE EQUIPMENT BACKUP "+run+"; ONE WEBSOCKET KILL; NAS COPY; NO USERS OR OTHER WRITERS; NAMED LOGIN VERIFIED")
    record,auth,end=issue(m,run,ref)
    result=m["first_capture"].execute_first(record,auth,HOST,m["manual_gates"].SCOPE,ref,end)
    print("PASS: Fresh equipment pre-release local backup, HTTPS resumed and independent NAS readback",flush=True)
    print("RECEIPT:",json.dumps(result,sort_keys=True),flush=True)
    print("REQUIRED: Verify named-user login through normal browser; do not schedule or prune",flush=True)

def historical(m,run,digest):
    validate_run(run)
    need(isinstance(digest,str) and re.fullmatch("[0-9a-f]{64}",digest),
         "Supply independently recorded issued receipt SHA256")
    record=exact_record(m)
    auth=m["websocket_authorization"].WebsocketAuthorization(
        m["first_capture"].RUNS/run,run,RECORD,record["services"]["websocket"]["id"],digest)
    return record,auth

def inspect(m,run,digest):
    record,auth=historical(m,run,digest)
    result=m["bound_run"].inspect_recovery(record,auth)
    print("RECOVERY PLAN:",json.dumps(result,sort_keys=True),flush=True)
    print("HOLD: Inspection only; separate recovery authorization required",flush=True)

def resume(m,run,digest,ref,starts):
    validate_ref(ref)
    record,auth=historical(m,run,digest)
    plan=m["bound_run"].inspect_recovery(record,auth)
    need(plan["action"]=="REVIEW_SAME_ID_RESUME" and tuple(starts)==plan["start"],
         "Recovery plan differs from approved starts")
    confirm("APPROVE RECOVERY "+run+"; START "+(",".join(starts) or "NONE")+"; NO NEW CAPTURE")
    end=datetime.now(timezone.utc)+timedelta(minutes=WINDOW)
    rr=m["recover_run"]
    print(rr.recover(record,auth,HOST,starts,rr.RECOVERY_SCOPE,ref,end),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("check","execute","inspect","resume"))
    p.add_argument("--run-id")
    p.add_argument("--approval-ref")
    p.add_argument("--receipt-sha256")
    p.add_argument("--start",nargs="*",choices=("backend","websocket","frontend"))
    a=p.parse_args()
    host_guard()
    m=load()
    if a.mode=="check":
        need(all(x is None for x in (a.run_id,a.approval_ref,a.receipt_sha256,a.start)),
             "Check accepts no live authorization arguments")
        with trust():
            print("PASS: Exact corrected bundle and process-local trusted CA; no live probes or service actions",flush=True)
        return
    validate_run(a.run_id)
    if a.mode=="execute":
        need(a.receipt_sha256 is None and a.start is None,"Unexpected capture arguments")
        with trust():
            execute(m,a.run_id,a.approval_ref)
    elif a.mode=="inspect":
        need(a.approval_ref is None and a.start is None,"Unexpected inspect arguments")
        inspect(m,a.run_id,a.receipt_sha256)
    else:
        need(a.start is not None,"Exact ordered recovery start list required")
        with trust():
            resume(m,a.run_id,a.receipt_sha256,a.approval_ref,a.start)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,flush=True)
        print("HOLD: Preserve receipts, journals and any partial sets; no blind retry",flush=True)
        raise SystemExit(1)
