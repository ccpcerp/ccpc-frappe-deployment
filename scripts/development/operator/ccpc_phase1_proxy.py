#!/usr/bin/env python3
"""Phase 1 proxy-only cutover. No automatic rollback or business data changes.
All mutating modes require separate live approval. Preserve partial state.
Named-user local UAT, no direct ingress and no business writes are operator gates.
"""
import argparse
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat

START_BLOB = "7a1c616b81edfaa9876a3f9324369b8ef329032c"
RUN = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
SERVICE = "ccpc-erpnext-upstream.service"
SOCKET = "ccpc-erpnext-upstream.socket"
UNIT = Path("/etc/systemd/system") / SERVICE
DROP = UNIT.with_name(SERVICE + ".d") / "90-ccpc-phase1.conf"
OLD = "172.20.0.7:8080"
NEW = "172.22.0.7:8080"
ATTEMPT = RUN / "proxy-attempt"
ADMISSION = ATTEMPT / "PUBLIC_ADMISSION_ATTEMPTED"

def require(ok, label):
    if not ok:
        raise RuntimeError(label)

def load():
    p = Path(__file__).resolve().with_name("ccpc_phase1_start_apps.py")
    b = p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest() == START_BLOB,
            "Startup helper mismatch")
    ns = {"__name__":"verified_start", "__file__": str(p)}
    exec(compile(b,str(p),"exec"),ns)
    mg = ns["load"]()
    cl = mg["load"]()
    c = cl["load"]("ccpc_phase1_capture_backup.py")
    return ns, cl, c

def binary(value, target):
    # systemctl show ExecStart prints a structured command, not shell text.
    match = re.fullmatch(r"\{\s*path=(\S+)\s*;\s*argv\[\]=(.*?)\s*;.*\}", value)
    require(match is not None, "Unexpected ExecStart format")
    exe, argv = match.groups()
    require(exe in ("/lib/systemd/systemd-socket-proxyd",
                    "/usr/lib/systemd/systemd-socket-proxyd")
            and argv.split() == [exe,target], "Unexpected proxy executable or arguments")
    return exe

def override(exe):
    require(exe in ("/lib/systemd/systemd-socket-proxyd",
                    "/usr/lib/systemd/systemd-socket-proxyd"), "Unexpected proxy executable")
    return ("[Service]\nExecStart=\nExecStart="+exe+" "+NEW+"\n").encode()

def prop(c, unit, key):
    return c["output"](("systemctl","show",unit,"-p",key,"--value"))

def trusted_file(p):
    s = p.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode & 0o022,
            "Untrusted unit or override file")
    return p.read_bytes()

def trusted_dir(p):
    s=p.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and not s.st_mode & 0o022,
            "Untrusted directory")

def syncdir(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def save(p,data):
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    syncdir(p.parent)

def proxy_state(c,target,staged):
    require(prop(c,SERVICE,"FragmentPath")==str(UNIT), "Unexpected service unit")
    require(prop(c,SERVICE,"DropInPaths")== (str(DROP) if staged else ""),
            "Unexpected service drop-ins")
    require(prop(c,SOCKET,"DropInPaths")=="" and
            prop(c,SOCKET,"Listen")=="127.0.0.1:8080 (Stream)", "Socket changed")
    require(prop(c,SERVICE,"PrivateNetwork")=="no"
            and not any(prop(c,SERVICE,k) for k in
                        ("NetworkNamespacePath","IPAddressAllow","IPAddressDeny")), "Proxy network policy changed")
    require(c["output"](("systemctl","is-active","caddy"))=="active","Caddy unavailable")
    return binary(prop(c,SERVICE,"ExecStart"),target)

def ping(host,port):
    conn=http.client.HTTPConnection(host,port,timeout=8)
    try:
        conn.request("GET","/api/method/ping",headers={"Host":"ccpcerp.local"})
        res=conn.getresponse()
        require(res.status==200 and json.loads(res.read(65536)).get("message")=="pong",
                "HTTP ping did not return pong")
    finally:
        conn.close()

def candidate(ns,cl,c,maintenance=0):
    c["check_quiet"]()
    trusted_dir(RUN)
    require((RUN/"startup-attempt"/"APPS_STARTED_PASS").is_file() and
            (RUN/"migration-attempt"/"ACCOUNTING_PERMISSION_ACCEPTED").is_file(),
            "Startup or accounting acceptance missing")
    ids={}
    for name in ns["ORDER"]:
        cid=(RUN/"startup-attempt"/(name+".id")).read_text().strip()
        require(re.fullmatch(r"[0-9a-f]{64}",cid),"Invalid app identity")
        obj=c["inspect"](cid)
        ns["check_app"](obj,name,RUN.name)
        require(obj["State"]["Running"],"Candidate application not running")
        ids[name]=cid
    data=json.loads((RUN/"candidate-ids.json").read_text())
    require(set(data)=={"db","redis-cache","redis-queue"},"Missing data identities")
    for name,cid in data.items():
        obj=c["inspect"](cid)
        require(obj["Name"]=="/"+ns["PREFIX"]+"-"+name and obj["State"]["Running"]
                and set(obj["NetworkSettings"]["Networks"])=={ns["NET"]}
                and obj["Config"]["Labels"].get("ccpc.run")==RUN.name
                and not obj["HostConfig"].get("PortBindings"),"Candidate data identity changed")
    net=json.loads(c["docker"]("network","inspect",ns["NET"]))[0]
    require(net["Internal"] and set(net["Containers"])==set(ids.values())|set(data.values()),
            "Candidate network membership changed")
    # Check effective configuration without printing credentials.
    probe="""import frappe,sys
frappe.init(site='ccpcerp.local',sites_path='/home/frappe/frappe-bench/sites')
try:
 c=frappe.conf
 assert c.db_host=='phase1-db' and c.db_port==3306
 assert c.redis_cache=='redis://phase1-cache:6379'
 assert c.redis_queue==c.redis_socketio=='redis://phase1-queue:6379'
 assert c.maintenance_mode==int(sys.argv[1]) and c.pause_scheduler==1 and c.disable_scheduler==1
finally:
 frappe.destroy()
"""
    c["docker"]("exec",ids["backend"],ns["BENCH"]+"/env/bin/python","-c",probe,str(maintenance))
    if maintenance==0:
        ping(ns["FRONTEND_IP"],8080)
    return ids

def local_uat(ns,cl,c):
    # Owner must confirm no public/direct route or external writer, only a
    # controlled operator tunnel, named-user read-only UAT and no integrations.
    ids=candidate(ns,cl,c,maintenance=1)
    proxy_state(c,OLD,False)
    attempt=RUN/"local-uat-attempt"
    attempt.mkdir(mode=0o700)
    syncdir(RUN)
    save(attempt/"LOCAL_ACCESS_ATTEMPTED",b"Operator confirmed restricted local access; no business writes permitted.\n")
    c["docker"]("exec","--user","1000:1000","--workdir",ns["BENCH"],ids["backend"],
                "bench","--site","ccpcerp.local","set-maintenance-mode","off")
    candidate(ns,cl,c)
    save(attempt/"LOCAL_HTTP_PASS",b"Direct candidate HTTP ping and effective scheduler/maintenance flags checked.\n")
    print("PASS: Candidate local HTTP; public socket remains closed")
    print("HOLD: Complete named-user, assets, WebSocket and read-only report UAT before staging proxy")

def stage(ns,cl,c):
    candidate(ns,cl,c)
    require((RUN/"local-uat-attempt"/"LOCAL_HTTP_PASS").is_file(),"Local HTTP receipt missing")
    exe=proxy_state(c,OLD,False)
    require(not DROP.exists() and not DROP.is_symlink(),"Override already exists")
    ATTEMPT.mkdir(mode=0o700)
    syncdir(RUN)
    save(ATTEMPT/"original-unit",trusted_file(UNIT))
    save(ATTEMPT/"expected-override",override(exe))
    save(ATTEMPT/"LOCAL_UAT_OWNER_ACCEPTED",b"Named-user read-only UAT and no-direct-ingress/no-business-writes attested by operator.\n")
    if not DROP.parent.exists():
        DROP.parent.mkdir(mode=0o755)
        syncdir(DROP.parent.parent)
    trusted_dir(DROP.parent)
    save(DROP,override(exe))
    c["output"](("systemctl","daemon-reload"))
    proxy_state(c,NEW,True)
    c["check_quiet"]()
    save(ATTEMPT/"PROXY_STAGED",b"Effective candidate destination; ingress still held.\n")
    print("PASS: Candidate proxy staged; public ingress remains closed")

def verify_stage(c):
    require((ATTEMPT/"PROXY_STAGED").is_file(),"Proxy staging receipt missing")
    require(trusted_file(UNIT)==(ATTEMPT/"original-unit").read_bytes(),"Original unit changed")
    require(trusted_file(DROP)==(ATTEMPT/"expected-override").read_bytes(),"Override changed")
    proxy_state(c,NEW,True)

def open_public(ns,cl,c):
    candidate(ns,cl,c)
    verify_stage(c)
    # This irreversible gate is conservative: even an unsuccessful admission attempt
    # may have exposed a write-capable endpoint. No simple rollback after this marker.
    save(ADMISSION,b"Public admission attempted; HOLD and reconcile before any rollback.\n")
    try:
        c["output"](("systemctl","start",SOCKET))
        ping("127.0.0.1",8080)
        require(prop(c,SOCKET,"ActiveState")=="active","Proxy socket not active")
        save(ATTEMPT/"PROXY_PING_PASS",b"Local proxy ping passed; public URL verification pending.\n")
    except Exception:
        c["output"](("systemctl","stop",SOCKET,SERVICE))
        raise
    print("PASS: Local proxy ping; verify public URL and named user immediately")
    print("HOLD on failure: close ingress, preserve both databases, reconcile; no automatic rollback")

def restore_held(c):
    c["check_quiet"]()
    require(not ADMISSION.exists(),"Public admission attempted; HOLD and reconcile")
    require(trusted_file(UNIT)==(ATTEMPT/"original-unit").read_bytes(),"Original unit changed")
    expected=(ATTEMPT/"expected-override").read_bytes()
    require(trusted_file(DROP)==expected,"Unexpected override; preserve state")
    proxy_state(c,NEW,True)
    save(ATTEMPT/"RESTORE_ATTEMPTED",b"Owner confirmed no candidate business writes; ingress held.\n")
    DROP.unlink()
    syncdir(DROP.parent)
    c["output"](("systemctl","daemon-reload"))
    proxy_state(c,OLD,False)
    c["check_quiet"]()
    save(ATTEMPT/"ORIGINAL_PROXY_RESTORED_HELD",b"Original target restored; ingress still closed.\n")
    print("PASS: Original proxy destination restored; no original services restarted")

def self_test():
    exe="/usr/lib/systemd/systemd-socket-proxyd"
    value="{ path="+exe+" ; argv[]="+exe+" "+OLD+" ; ignore_errors=no ; }"
    require(binary(value,OLD)==exe and override(exe).decode().endswith(NEW+"\n"),"Wrong proxy plan")
    for bad in ("",value.replace(OLD,NEW),value.replace(OLD,OLD+" extra"),value.replace(exe,"/tmp/proxy")):
        try:
            binary(bad,OLD)
        except RuntimeError:
            continue
        raise RuntimeError("Unsafe proxy command accepted")
    _,cl,_=load()
    cl["load"]("ccpc_phase1_config.py")
    import ast
    ast.parse(Path(__file__).read_text())
    print("PASS: Pinned helper chain, exact proxy override and 4 rejected command cases; no Docker/systemd operations")

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("self-test","local-uat","stage","open","restore-held"))
    p.add_argument("--approval")
    a=p.parse_args()
    try:
        if a.mode=="self-test":
            self_test()
        else:
            tokens={"local-uat":"ENABLE-RESTRICTED-LOCAL-UAT-NO-BUSINESS-WRITES","stage":"ACCEPT-LOCAL-UAT-STAGE-PROXY","open":"ADMIT-PUBLIC-BUSINESS-WRITES",
                    "restore-held":"CONFIRM-NO-WRITES-RESTORE-PROXY-HELD"}
            require(a.approval==tokens[a.mode],"Separate owner live approval required")
            ns,cl,c=load()
            c["check_quiet"]()
            fd=os.open(RUN/"maintenance.lock",os.O_RDWR|os.O_NOFOLLOW)
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                if a.mode=="local-uat": local_uat(ns,cl,c)
                elif a.mode=="stage": stage(ns,cl,c)
                elif a.mode=="open": open_public(ns,cl,c)
                else: restore_held(c)
            finally:
                os.close(fd)
    except Exception as exc:
        if a.mode=="self-test":
            raise
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,
              "; preserve state; no blind retry")
        raise SystemExit(1)
