"""One consolidated read-only operational inspection on enrolled PRODUCTION.

No signal, systemctl change, mount, enrollment, backup or business write.
Evidence only: snapshots do not prove future exclusion of writers/routes.
Reuses the existing verified staged loader, not its NAS preflight main().
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import stat
import subprocess
from collections import Counter

STAGE = Path("/home/ccpcadmin/.ccpc-active-probe-9002d46")
PIN = "63eea92578fda118a5f80f9ee686340d95d01800"
EXPECTED_PROXY = "127.0.0.1:8080"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def load():
    p = STAGE/"preflight_active_backup.py"
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and 0<s.st_size<65536,"Invalid staged source")
        b=f.read(65536)
    need(hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()==PIN,
         "Staged source mismatch")
    env={"__name__":"gates_probe_library","__file__":str(p)}
    exec(compile(b,str(p),"exec"),env)
    return env,env["load"]()[0]

def command(args):
    p=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20)
    need(p.returncode==0,"Read-only command failed: "+args[0])
    return p.stdout.decode()

def caddy_summary():
    c=http.client.HTTPConnection("127.0.0.1",2019,timeout=5)
    try:
        c.request("GET","/config/")
        r=c.getresponse()
        need(r.status==200,"Caddy live config unavailable")
        b=r.read(4*1024*1024+1)
        need(len(b)<=4*1024*1024,"Caddy config too large")
        cfg=json.loads(b)
    finally:
        c.close()
    counts=Counter()
    def walk(v):
        if isinstance(v,dict):
            if v.get("handler")=="reverse_proxy":
                counts["proxy_handlers"]+=1
                u=v.get("upstreams",[])
                if v.get("dynamic_upstreams") is not None or not u:
                    counts["dynamic_or_missing"]+=1
                for x in u:
                    counts["expected_upstreams" if x.get("dial")==EXPECTED_PROXY else "other_upstreams"]+=1
            for x in v.values():
                walk(x)
        elif isinstance(v,list):
            for x in v:
                walk(x)
    servers=cfg.get("apps",{}).get("http",{}).get("servers",{})
    walk(servers)
    # No raw Caddy JSON, domain, headers, credentials or upstream addresses.
    return dict(config_sha256=hashlib.sha256(json.dumps(cfg,sort_keys=True,separators=(",",":")).encode()).hexdigest(),
                http_servers=len(servers),proxy_handlers=counts["proxy_handlers"],
                expected_upstreams=counts["expected_upstreams"],other_upstreams=counts["other_upstreams"],
                dynamic_or_missing=counts["dynamic_or_missing"])

def endpoints(text):
    result=[]
    for line in text.splitlines():
        fields=line.split()
        need(len(fields)>=5,"Unexpected ss output")
        result.append((fields[0],fields[3],fields[4]))
    return result

def split_endpoint(value):
    a,sep,p=value.rpartition(":")
    need(bool(sep),"Invalid socket endpoint")
    return a.strip("[]").removeprefix("::ffff:"),p

def connection_counts(rows,addresses):
    result=Counter()
    for state,local,peer in rows:
        if state in ("LISTEN","TIME-WAIT"):
            continue
        for e in (local,peer):
            a,p=split_endpoint(e)
            if a in addresses:
                result[addresses[a]+":"+p]+=1
    return dict(sorted(result.items()))

def tcp_namespace(t,cid):
    code="""from pathlib import Path
import json
from collections import Counter
r=Counter()
for name in ('tcp','tcp6'):
    p=Path('/proc/net')/name
    if p.exists():
        for l in p.read_text().splitlines()[1:]:
            f=l.split()
            r[str(int(f[1].rsplit(':',1)[1],16))+':'+f[3]]+=1
print(json.dumps(dict(r),sort_keys=True))
"""
    return json.loads(t.docker("exec",cid,t.BENCH+"/env/bin/python","-c",code))

def main():
    env,sc=load()
    t=sc.target
    with sc.exclusive_lock(sc.LOCK):
        record=sc.load_record()
        need(sc.record_id(record)==env["EXPECTED"] and t.probe()==record,"Enrolled target changed")
        print("PASS: Existing exact source chain, enrolled active target and lock",flush=True)
        ids={n:v["id"] for n,v in record["services"].items()}
        addresses={}
        pids=set()
        for n,cid in ids.items():
            obj=json.loads(t.docker("inspect",cid))[0]
            need(t.identity(obj,n,cid)==record["services"][n],"Service changed")
            ip=obj["NetworkSettings"]["Networks"][t.NET]["IPAddress"]
            need(ip and ip not in addresses,"Invalid active network address")
            addresses[ip]=n
            lines=t.docker("top",cid,"-eo","pid").splitlines()
            need(lines and lines[0].strip()=="PID","Unexpected process inventory")
            pids.update(int(x.strip()) for x in lines[1:])
        try:
            print("CADDY LIVE:",json.dumps(caddy_summary(),sort_keys=True),flush=True)
        except Exception as exc:
            print("HOLD: Caddy live config evidence unavailable:",type(exc).__name__,flush=True)
        rows=endpoints(command(("ss","-H","-tan")))
        listeners=Counter()
        for state,local,peer in rows:
            if state=="LISTEN":
                a,p=split_endpoint(local)
                listeners[("loopback" if a in ("127.0.0.1","::1") else "other")+":"+p]+=1
        print("HOST LISTENERS:",json.dumps(dict(sorted(listeners.items())),sort_keys=True),flush=True)
        print("HOST ACTIVE CANDIDATE CONNECTIONS:",json.dumps(connection_counts(rows,addresses),sort_keys=True),flush=True)
        for n in t.APPS:
            print("APP TCP STATES:",n,json.dumps(tcp_namespace(t,ids[n]),sort_keys=True),flush=True)
        hits,incomplete=env["writer_snapshot"]([Path(p) for p in record["volumes"].values()],pids)
        print("HOST WRITER SNAPSHOT: outside active PID set=%d inaccessible=%d"%(hits,incomplete),flush=True)
        # Effective defaults are evidence only; Match-specific SSH policy and
        # current tunnels still require operator confirmation.
        try:
            policy=command(("sshd","-T"))
            keys={"allowtcpforwarding","gatewayports","permitopen","permitlisten","disableforwarding"}
            selected={l.split(None,1)[0]:l.split(None,1)[1] for l in policy.splitlines() if l.split() and l.split()[0] in keys}
            # Do not reveal permitted destination addresses.
            for k in ("permitopen","permitlisten"):
                if k in selected and selected[k] not in ("any","none"):
                    selected[k]="restricted-list"
            print("SSH DEFAULT FORWARDING:",json.dumps(selected,sort_keys=True),flush=True)
        except Exception as exc:
            print("HOLD: SSH default policy unavailable:",type(exc).__name__,flush=True)
        print("HOST IP FORWARD:",Path("/proc/sys/net/ipv4/ip_forward").read_text().strip(),
              "IPv6:",Path("/proc/sys/net/ipv6/conf/all/forwarding").read_text().strip(),flush=True)
        sc.ping("172.22.0.7",8080)
        sc.ping("127.0.0.1",8080)
        need(t.probe()==record,"Target changed during inspection")
        print("PASS: Direct and loopback HTTP; enrolled target unchanged",flush=True)
        print("HOLD: Read-only snapshot; no service, database write, backup or NAS operation",flush=True)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,flush=True)
        raise SystemExit(1)
