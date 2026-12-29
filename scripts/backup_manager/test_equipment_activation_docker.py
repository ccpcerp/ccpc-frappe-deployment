"""Actual synthetic Docker create/start/stop contract, hosted CI only."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from types import SimpleNamespace
import uuid
import equipment_activation_runtime as runtime
import equipment_successor_identity as successor

def run(*a):
    return subprocess.check_output(("docker","--host","unix:///var/run/docker.sock",*a),text=True,timeout=120).strip()

def inspect(cid):
    return json.loads(run("inspect",cid))[0]

def main():
    if os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted" or socket.gethostname().split(".")[0] in ("ccpcerp-prod","ccpcerpserver","ccpc-recovery"):
        raise RuntimeError("Hosted disposable fixture only")
    prefix="ci-equip-"+uuid.uuid4().hex[:12]
    net=prefix+"_data";oldtag=prefix+":old";newtag=prefix+":new"
    created=[];vols=[];network=False
    try:
        run("pull","alpine:3.20")
        with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as folder:
            p=Path(folder)
            (p/"entrypoint.sh").write_text("#!/bin/sh\nexec sleep 120\n")
            (p/"Dockerfile").write_text("FROM alpine:3.20\nCOPY entrypoint.sh /usr/local/bin/entrypoint.sh\nRUN chmod 755 /usr/local/bin/entrypoint.sh && mkdir -p /bench/sites /bench/logs\n")
            run("build","--network","none","-t",oldtag,folder)
            (p/"Dockerfile").write_text((p/"Dockerfile").read_text()+"LABEL synthetic.candidate=1\n")
            run("build","--network","none","-t",newtag,folder)
        oldimage=json.loads(run("image","inspect",oldtag))[0]["Id"]
        newimage=json.loads(run("image","inspect",newtag))[0]["Id"]
        assert oldimage!=newimage
        run("network","create","--internal","--subnet","172.30.190.0/24",net)
        network=True
        for suffix in ("sites","logs"):
            name=prefix+"_"+suffix;run("volume","create",name);vols.append(name)
        t=SimpleNamespace(BENCH="/bench",PREFIX=prefix,NET=net,RUN=Path("/tmp/"+prefix))
        successor.IMAGE=newimage
        successor.NAME=prefix+"-candidate"
        scope={"RELEASE":successor.RELEASE,"IMAGE":newimage,"NAME":successor.NAME}
        base={"release":successor.RELEASE,"image":newimage,"addresses":{},"old_apps":{}}
        commands={"backend":["start.sh"],"websocket":["node","/bench/apps/frappe/socketio.js"],"frontend":["nginx-entrypoint.sh"]}
        for n in runtime.APPS:
            opts=["create","--pull=never","--restart","no","--name",prefix+"-"+n,
                  "--network",net,"--network-alias","phase1-"+n,"--label","ccpc.run="+t.RUN.name,"--label","ccpc.release=synthetic-old",
                  "--user","1000:1000","--workdir",t.BENCH,
                  "--mount","type=volume,src="+prefix+"_sites,dst=/bench/sites,volume-nocopy",
                  "--mount","type=volume,src="+prefix+"_logs,dst=/bench/logs,volume-nocopy",
                  "--entrypoint","/usr/local/bin/entrypoint.sh"]
            if n=="frontend":
                opts+=["--ip","172.30.190.7"]
            for e in runtime.ENVS[n]:
                opts+=["--env",e]
            cid=run(*opts,oldimage,*commands[n]);created.append(cid);run("start",cid)
            o=inspect(cid)
            base["addresses"][n]=o["NetworkSettings"]["Networks"][net]["IPAddress"]
            base["old_apps"][n]={"id":cid,"profile":successor.profile(o,net),"started":o["State"]["StartedAt"],"host":o["HostConfig"]}
        for n in reversed(runtime.APPS):
            run("stop","--time","2",base["old_apps"][n]["id"])
        new={}
        for n in runtime.APPS:
            cid=run(*runtime.launch_plan(t,scope,base,n));created.append(cid);new[n]=cid
            got=successor.replacement(t,n,inspect(cid),base,cid,False)
            old_host=base["old_apps"][n]["host"]
            new_host=inspect(cid)["HostConfig"]
            if old_host!=new_host:
                print("SYNTHETIC HOSTCONFIG DIFFERENCES:",json.dumps({k:[old_host.get(k),new_host.get(k)] for k in sorted(set(old_host)|set(new_host)) if old_host.get(k)!=new_host.get(k)},sort_keys=True),flush=True)
            assert runtime.equivalent_host_config(old_host,new_host),"Actual HostConfig differs beyond approved OOM default"
            run("start",cid)
            started=inspect(cid)
            after=successor.replacement(t,n,started,base,cid,True)
            if after!=got:
                print("SYNTHETIC START PROFILE DIFFERENCES:",json.dumps({k:[got.get(k),after.get(k)] for k in sorted(set(got)|set(after)) if got.get(k)!=after.get(k)},sort_keys=True),flush=True)
                print("SYNTHETIC START HOSTCONFIG DIFFERENCES:",json.dumps({k:[new_host.get(k),started["HostConfig"].get(k)] for k in sorted(set(new_host)|set(started["HostConfig"])) if new_host.get(k)!=started["HostConfig"].get(k)},sort_keys=True),flush=True)
            assert runtime.start_profile_equivalent(got,after,new_host,started["HostConfig"])
            assert successor.replacement(t,n,inspect(cid),base,cid,True)==after
        active=json.loads(run("network","inspect",net))[0]["Containers"]
        assert set(active)==set(new.values())
        for n in runtime.APPS:
            p=base["old_apps"][n];o=inspect(p["id"])
            assert not o["State"]["Running"] and o["State"]["StartedAt"]==p["started"]
            assert successor.profile(o,net)==p["profile"]
        print("PASS: Actual synthetic exact HostConfig, nocopy volumes, original service retention and replacement endpoints")
    finally:
        for cid in reversed(created):
            run("rm","-f",cid)
        for name in vols:
            run("volume","rm",name)
        if network:
            run("network","rm",net)
        for tag in (newtag,oldtag):
            subprocess.run(("docker","--host","unix:///var/run/docker.sock","image","rm",tag),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60)

if __name__=="__main__":
    main()
