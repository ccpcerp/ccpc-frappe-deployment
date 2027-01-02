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
import equipment_activation_recovery_review as recovery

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
        # Recovery-specific evidence: the production launch contract uses fixed
        # candidate addresses, but original backend/websocket are dynamic.
        # A stopped candidate must not prevent original services resuming.
        # No deletion or recreation of any application in either direction.
        oldids={n:base["old_apps"][n]["id"] for n in runtime.APPS}
        inventory=set(created)
        def running_ids():
            return {cid for cid in inventory if inspect(cid)["State"]["Running"]}
        def endpoints():
            return json.loads(run("network","inspect",net))[0]["Containers"]
        def stable_original(n):
            o=inspect(oldids[n])
            p=base["old_apps"][n]
            assert runtime.start_profile_equivalent(p["profile"],successor.profile(o,net),p["host"],o["HostConfig"])
            assert o["Image"]==oldimage and o["Id"]==oldids[n]
        def unchanged_inventory():
            assert set(run("ps","-aq","--no-trunc","--filter","name="+prefix).splitlines())==inventory
            assert all(run("volume","inspect","--format","{{.Name}}",v)==v for v in vols)

        # Full replacement rollback with every candidate retained.
        for n in reversed(runtime.APPS):
            run("stop","--time","2",new[n])
        assert not running_ids() and not endpoints()
        for n in runtime.APPS:
            run("start",oldids[n])
            stable_original(n)
            assert not (running_ids() & set(new.values()))
        assert running_ids()==set(oldids.values()) and set(endpoints())==set(oldids.values())
        assert inspect(oldids["frontend"])["NetworkSettings"]["Networks"][net]["IPAddress"]==base["addresses"]["frontend"]
        unchanged_inventory()
        print("PASS: Actual retained original application restart after full replacement")

        # A partial replacement has only the candidate backend running.
        # All other candidate objects remain stopped and must not block recovery.
        for n in reversed(runtime.APPS):
            run("stop","--time","2",oldids[n])
        assert not running_ids() and not endpoints()
        run("start",new["backend"])
        assert running_ids()=={new["backend"]} and set(endpoints())=={new["backend"]}
        # Drive the actual Docker transition through the reviewed recovery
        # coordinator, not a separate handwritten sequence. The adapter is
        # deliberately fixture-only; no production ingress/SQL assertions.
        class FixtureRecovery:
            def admit(self,old,candidates,active):
                assert old==oldids and candidates==new and active==running_ids()
                unchanged_inventory()
            def assert_held(self,active):
                assert running_ids()==active and set(endpoints())==active
                unchanged_inventory()
            def stop_candidate(self,n,cid):
                assert cid==new[n]
                code=recovery.bounded_candidate_stop(
                    docker=("docker","--host","unix:///var/run/docker.sock"),
                    name=n,cid=cid,candidates=new,running=running_ids(),
                    inspect=inspect,run=lambda command,timeout:subprocess.check_output(command,timeout=timeout),
                    guard=lambda:self.assert_held({cid}),attempted=set())
                assert code in (0,137,143)
                print("PASS: Actual bounded candidate stop policy",flush=True)
            def start_original(self,n,cid):
                assert cid==oldids[n] and not (running_ids()&set(new.values()))
                run("start",cid)
                stable_original(n)
            def verify_original_held(self,old,candidates):
                assert running_ids()==set(old.values())
                assert all(not inspect(cid)["State"]["Running"] for cid in candidates.values())
                unchanged_inventory()
        # The fixture has all candidates created but only one running after
        # an interruption. Its journal represents the latest durable stage,
        # not proof of the actual running set (which the adapter reconciles).
        seq=recovery.SEQUENCES[0]
        phases=seq[:seq.index("START_FRONTEND_PASS")+1]
        journal=["%03d-%s"%(i,p) for i,p in enumerate(phases,1)]
        receipts={"predecessor.json","baseline.json","cutover-checkpoint.json"}|{n+".id" for n in new}
        marks=[]
        result=recovery.recover_prewrite_held(journal_names=journal,receipts=receipts,
            originals=oldids,candidates=new,running=running_ids(),adapter=FixtureRecovery(),mark=marks.append)
        assert result=={"state":"ORIGINAL_READY_HELD","public_reopen_authorized":False,
                        "database_restore_authorized":False}
        assert marks[-1]=="ORIGINAL_READY_HELD"
        assert running_ids()==set(oldids.values()) and set(endpoints())==set(oldids.values())
        print("PASS: Actual prewrite recovery coordinator retained both application sets and ended held")
        assert inspect(oldids["frontend"])["NetworkSettings"]["Networks"][net]["IPAddress"]==base["addresses"]["frontend"]
        unchanged_inventory()
        print("PASS: Actual partial replacement recovery with stopped candidates retained")

        # Return to the same candidate IDs. The fixture proves only Docker
        # recovery mechanics; not SQL, NAS, proxy or live recovery admission.
        for n in reversed(runtime.APPS):
            run("stop","--time","2",oldids[n])
        assert not running_ids() and not endpoints()
        for n in runtime.APPS:
            run("start",new[n])
            successor.replacement(t,n,inspect(new[n]),base,new[n],True)
            assert not (running_ids() & set(oldids.values()))
        assert running_ids()==set(new.values()) and set(endpoints())==set(new.values())
        unchanged_inventory()
        print("PASS: Actual candidate reactivation without container recreation")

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
