"""Reviewed production-specific candidate runtime construction.
Library only. Caller must hold ingress, maintenance lock and checkpoint.
"""
import http.client
import json
from pathlib import Path
import re
import subprocess
import time

APPS=("backend","websocket","frontend")
DATA=("db","redis-cache","redis-queue")
PORTS={"backend":8000,"websocket":9000,"frontend":8080}
ENVS={"backend":("GUNICORN_WORKERS=2","GUNICORN_THREADS=4"),
      "websocket":(),
      "frontend":("BACKEND=phase1-backend:8000","SOCKETIO=phase1-websocket:9000","FRAPPE_SITE_NAME_HEADER=ccpcerp.local")}

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def equivalent_host_config(old,new):
    """Docker may materialize the default OOM-killer policy as false rather than null.
    Require the field on both sides and compare every other field exactly.
    Explicit true is not an acceptable default.
    """
    if set(old)!=set(new) or "OomKillDisable" not in old:
        return False
    if not all(v is None or v is False for v in (old["OomKillDisable"],new["OomKillDisable"])):
        return False
    a=dict(old); b=dict(new)
    a["OomKillDisable"]=b["OomKillDisable"]=False
    return a==b

def start_profile_equivalent(created,started,created_host,started_host):
    """Only the create-to-start representation of the default OOM policy may vary."""
    return ({k:v for k,v in created.items() if k!="host_sha256"}==
            {k:v for k,v in started.items() if k!="host_sha256"}
            and equivalent_host_config(created_host,started_host))

def launch_plan(t,s,base,n):
    need(n in APPS and base["release"]==s["RELEASE"] and base["image"]==s["IMAGE"],"Wrong launch scope")
    cmd={"backend":["start.sh"],"websocket":["node",t.BENCH+"/apps/frappe/socketio.js"],
         "frontend":["nginx-entrypoint.sh"]}[n]
    old=base["old_apps"][n]["profile"]
    need(old["command"]==cmd and old["entrypoint"]==["/usr/local/bin/entrypoint.sh"]
         and old["user"]=="1000:1000" and old["workdir"]==t.BENCH,"Unexpected original app command")
    return ("create","--pull=never","--restart=no","--name",s["NAME"]+"-"+n,
        "--network",t.NET,"--network-alias","phase1-"+n,"--ip",base["addresses"][n],
        "--label","ccpc.run="+t.RUN.name,"--label","ccpc.release="+s["RELEASE"],
        "--user","1000:1000","--workdir",t.BENCH,
        "--mount","type=volume,src="+t.PREFIX+"_sites,dst="+t.BENCH+"/sites,volume-nocopy",
        "--mount","type=volume,src="+t.PREFIX+"_logs,dst="+t.BENCH+"/logs,volume-nocopy",
        "--entrypoint","/usr/local/bin/entrypoint.sh",
        *(v for e in ENVS[n] for v in ("--env",e)),s["IMAGE"],*cmd)

class Runtime:
    def __init__(self,t,sc,s,mg,record,base,write,mark):
        self.t,self.sc,self.s,self.mg=t,sc,s,mg
        self.record,self.base=record,base
        self.write,self.mark=write,mark
        self.new={}
        self.active=set()
        self.profiles={}
        self.data={record["services"][n]["id"] for n in DATA}
        self.old={v["id"] for v in base["old_apps"].values()}
        self.initial=set(base["fixed"])|self.old
        self.other_networks={n:s["digest"](json.loads(t.docker("network","inspect",n))[0])
             for n in t.docker("network","ls","-q").splitlines()
             if n!=record["network_id"]}
        self.caddy_pid=mg.caddy_guard()
        self.check()

    def check(self):
        t,s,base=self.t,self.s,self.base
        s["proxy"](t,self.record,"inactive")
        need(self.mg.caddy_guard()==self.caddy_pid,"Caddy changed")
        ids=set(t.docker("ps","-aq","--no-trunc").splitlines())
        need(ids==self.initial|set(self.new.values()),"Unexpected container inventory")
        need(set(t.docker("ps","-q","--no-trunc").splitlines())==self.data|self.active,"Unexpected running containers")
        for cid,d in base["fixed"].items():
            need(s["fixed"](s["container"](t,cid))==d,"Retained object changed")
        for n,p in base["old_apps"].items():
            o=s["container"](t,p["id"])
            need(o["Name"]==p["name"] and o["Image"]==p["image"] and not o["State"]["Running"]
                 and o["State"]["StartedAt"]==p["started"] and s["profile"](o,t.NET)==p["profile"],"Original app changed")
        net=s["network"](t)
        need(s["digest"](s["stable_network"](net))==base["network"] and
             set(net["Containers"])==self.data|self.active and
             all(net["Containers"].get(cid)==e for cid,e in base["data_endpoints"].items()),"Network identity changed")
        others={n:s["digest"](json.loads(t.docker("network","inspect",n))[0])
                for n in t.docker("network","ls","-q").splitlines() if n!=self.record["network_id"]}
        need(others==self.other_networks and s["volume_inventory"](t)==base["volumes"],"Historical network or volume changed")
        running={n:self.record["services"][n]["id"] for n in DATA}
        for n,cid in self.new.items():
            o=s["container"](t,cid)
            p=s["replacement"](t,n,o,base,cid,cid in self.active)
            need(p==self.profiles[n],"Candidate launch profile changed")
            if cid in self.active:
                running[n]=cid
                ep=o["NetworkSettings"]["Networks"][t.NET];e=net["Containers"][cid]
                need(e["Name"]==o["Name"][1:] and e["IPv4Address"]==base["addresses"][n]+"/16"
                     and not e["IPv6Address"] and e["EndpointID"]==ep["EndpointID"]
                     and e["MacAddress"]==ep["MacAddress"],"Candidate endpoint mismatch")
        sites=Path(self.record["volumes"]["sites"])
        common=json.loads((sites/"common_site_config.json").read_bytes())
        site=json.loads((sites/t.SITE/"site_config.json").read_bytes())
        need(t.site_config(common,site)==self.record["database"] and
             t.digest(json.dumps([common,site],sort_keys=True).encode())==self.record["config_sha256"],"Site configuration changed")
        allowed=set()
        addresses=set()
        for cid in running.values():
            o=s["container"](t,cid)
            addresses.add(o["NetworkSettings"]["Networks"][t.NET]["IPAddress"])
            lines=t.docker("top",cid,"-eo","pid").splitlines()
            need(lines and lines[0].strip()=="PID","Unexpected process inventory")
            allowed.update(int(x.strip()) for x in lines[1:])
        self.mg.host_quiet(addresses)
        self.mg.app_quiet(running)
        self.mg.writer_snapshot([Path(p) for p in self.record["volumes"].values()],allowed)

    def start(self,n):
        t,s=self.t,self.s
        need(n in APPS and list(self.new)==list(APPS[:APPS.index(n)]),"Wrong candidate launch order")
        self.check()
        self.mark("CREATE_"+n.upper()+"_ATTEMPTED")
        cid=self.sc.run(t.D+launch_plan(t,s,self.base,n),timeout=120)
        need(re.fullmatch("[0-9a-f]{64}",cid) and cid not in self.initial|set(self.new.values()),"Unexpected created ID")
        self.write(n+".id",(cid+"\n").encode())
        self.new[n]=cid
        o=s["container"](t,cid)
        self.profiles[n]=s["replacement"](t,n,o,self.base,cid,False)
        # Preserve exact raw predecessor hash (including its default representation).
        # Only compare null/false OOM default equivalence across the two versions.
        prior=s["container"](t,self.base["old_apps"][n]["id"])
        need(s["digest"](prior["HostConfig"])==self.base["old_apps"][n]["profile"]["host_sha256"]
             and equivalent_host_config(prior["HostConfig"],o["HostConfig"]),"Candidate host config differs")
        self.check()
        self.mark("CREATE_"+n.upper()+"_PASS")
        self.mark("START_"+n.upper()+"_ATTEMPTED")
        self.sc.run(t.D+("start",cid),timeout=60)
        self.active.add(cid)
        code="import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),2); s.close()"
        def listening():
            o=s["container"](t,cid)
            need(o["State"]["Running"],"Candidate app exited")
            q=subprocess.run(t.D+("exec",cid,t.BENCH+"/env/bin/python","-B","-c",code,str(PORTS[n])),
                             stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
            return q.returncode==0
        self.sc.await_check(listening,timeout=90)
        started=s["container"](t,cid)
        actual=s["replacement"](t,n,started,self.base,cid,True)
        need(start_profile_equivalent(self.profiles[n],actual,o["HostConfig"],started["HostConfig"]),
             "Candidate profile changed during start")
        # Pin the exact running representation from here onward.
        self.profiles[n]=actual
        self.check()
        self.mark("START_"+n.upper()+"_PASS")

    def smoke(self):
        need(set(self.new)==set(APPS) and self.active==set(self.new.values()),"Candidate not running")
        self.check()
        self.sc.ping("172.22.0.7",8080)
        conn=http.client.HTTPConnection("172.22.0.7",8080,timeout=5)
        try:
            conn.request("GET","/socket.io/?EIO=4&transport=polling",headers={"Host":self.t.SITE})
            response=conn.getresponse()
            body=response.read(65536)
            need(response.status==200 and body.startswith(b"0") and
                 isinstance(json.loads(body[1:]).get("sid"),str),"SocketIO polling handshake failed")
        finally:
            conn.close()
        # Poll a bounded natural drain; do not kill or ignore active clients.
        def drained():
            try:
                self.check()
                return True
            except RuntimeError as e:
                if str(e) not in ("Host-to-candidate active TCP connection","Read-only command failed: docker"):
                    raise
                return False
        self.sc.await_check(drained,timeout=30)
        return self.s["probe"](self.t,self.sc,self.record,self.base,self.new,"inactive")
