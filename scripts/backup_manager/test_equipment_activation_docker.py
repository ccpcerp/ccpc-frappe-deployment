"""Actual synthetic Docker create/start/stop contract, hosted CI only."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from types import SimpleNamespace
import uuid
from unittest.mock import patch
import capture_local
import hold_resume
import service_control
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
        run("pull","python:3.12-alpine")
        with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as folder:
            p=Path(folder)
            (p/"entrypoint.sh").write_text("#!/bin/sh\nexec python -B /fixture.py \"$@\"\n")
            (p/"fixture.py").write_text(
                "import socket,sys\n"
                "port={'start.sh':8000,'node':9000,'nginx-entrypoint.sh':8080}[sys.argv[1]]\n"
                "with socket.socket() as listener:\n"
                "    listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
                "    listener.bind(('0.0.0.0',port))\n"
                "    listener.listen(8)\n"
                "    while True:\n"
                "        client,_=listener.accept()\n"
                "        client.close()\n")
            (p/"Dockerfile").write_text("FROM python:3.12-alpine\nCOPY entrypoint.sh /usr/local/bin/entrypoint.sh\nCOPY fixture.py /fixture.py\nRUN chmod 755 /usr/local/bin/entrypoint.sh && mkdir -p /bench/sites /bench/logs /bench/env/bin && ln -s /usr/local/bin/python /bench/env/bin/python\n")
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
        # The preceding full recovery restarted originals. Start the next
        # independent synthetic scenario with their newly observed epochs,
        # without relaxing the real adapter's immutable activation baseline.
        for n in runtime.APPS:
            stable_original(n)
            base["old_apps"][n]["started"]=inspect(oldids[n])["State"]["StartedAt"]
        for n in reversed(runtime.APPS):
            run("stop","--time","2",oldids[n])
        assert not running_ids() and not endpoints()
        run("start",new["backend"])
        assert running_ids()=={new["backend"]} and set(endpoints())=={new["backend"]}
        # Exercise the actual recovery adapter, not a second handwritten
        # implementation of its stop/start methods. Substitute only the
        # production-specific preadmission and host/site identity boundaries.
        # This fixture does not claim actual Frappe/SQL/physical NAS admission.
        seq=recovery.SEQUENCES[0]
        phases=seq[:seq.index("START_FRONTEND_PASS")+1]
        journal=["%03d-%s"%(i,p) for i,p in enumerate(phases,1)]
        receipts={"predecessor.json","baseline.json","cutover-checkpoint.json"}|{n+".id" for n in new}
        initial_running=running_ids()
        assert initial_running=={new["backend"]}
        docker=("docker","--host","unix:///var/run/docker.sock")
        def fixture_docker(*args):
            if args==("ps","-aq","--no-trunc"):
                return run(*args,"--filter","name="+prefix)
            if args==("network","ls","-q"):
                return run("network","inspect","--format","{{.Id}}",net)
            if args==("network","inspect",net):
                return run(*args)
            raise AssertionError("Unexpected fixture Docker query")
        t.D=docker;t.docker=fixture_docker
        def stable_net(n):
            assert n["Internal"] and n["Driver"]=="bridge"
            assert {v["Subnet"] for v in n["IPAM"]["Config"]}=={"172.30.190.0/24"}
            return {k:v for k,v in n.items() if k not in ("Containers","Status")}
        def volume_state(_):
            return {v:successor.digest(json.loads(run("volume","inspect",v))[0]) for v in vols}
        def identity(o,n,cid):
            assert cid==oldids[n] and o["Id"]==cid and o["Image"]==oldimage and o["State"]["Running"]
            return {"id":cid,"image":oldimage}
        t.identity=identity
        network_state=json.loads(run("network","inspect",net))[0]
        base.update(fixed={},network=successor.digest(stable_net(network_state)),data_endpoints={},
                    volumes=volume_state(t))
        record={"services":{n:{"id":cid,"image":oldimage} for n,cid in oldids.items()},
                "network_id":network_state["Id"]}
        scope.update(OLD_RECORD="1"*64,DATA=(),digest=successor.digest,
            container=lambda _t,cid:inspect(cid),network=lambda _t:json.loads(run("network","inspect",net))[0],
            stable_network=stable_net,fixed=successor.fixed,volume_inventory=volume_state,
            replacement=successor.replacement)
        def probe(stopped,ingress):
            assert stopped==() and ingress=="inactive"
            assert running_ids()==set(oldids.values())
            unchanged_inventory()
            return record
        t.probe=probe
        def verify(expected=None,resumed=None):
            assert expected is not None and running_ids()==expected and set(endpoints())==expected
            unchanged_inventory()
            assert not(expected&set(oldids.values()) and expected&set(new.values()))
            assert volume_state(t)==base["volumes"]
            for n,cid in oldids.items():
                if cid in expected:
                    stable_original(n)
                    assert inspect(cid)["State"]["StartedAt"]==resumed[n]
                else:
                    assert inspect(cid)["State"]["StartedAt"]==base["old_apps"][n]["started"]
            for n,cid in new.items():
                successor.replacement(t,n,inspect(cid),base,cid,cid in expected)
            return set(expected)
        def bounded_run(command,timeout):
            assert command[:3]==docker and command[-1] in inventory
            assert (command[3:6]==("stop","--time","20") and command[-1] in new.values()
                    or command[3:-1]==("start",) and command[-1] in oldids.values())
            return subprocess.check_output(command,text=True,timeout=timeout).strip()
        with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as folder:
            work=Path(folder)
            assert work.stat().st_mode&0o777==0o700
            t.trusted_file=lambda p:p.read_bytes()
            confirmation=[]
            checkpoint={"manifest":"2"*64,"target":scope["OLD_RECORD"],"run_id":"3"*32,
                        "class":"daily","captured_at":"2027-01-02T00:00:00+00:00"}
            authorization={"receipt_sha256":"4"*64,"consumed_sha256":"5"*64}
            admitted={"originals":oldids,"candidates":new,"running":initial_running,
                      "checkpoint":checkpoint,"activation_authorization":authorization}
            fixture_modules={"active_target":t,
                "service_control":SimpleNamespace(run=bounded_run,await_check=service_control.await_check),
                "capture_local":capture_local,"hold_resume":hold_resume}
            def prepare(**kwargs):
                assert kwargs["work"]==work
                assert not (work/"prewrite-recovery").exists()
                verify(initial_running,{})
                return admitted,verify,record,base,journal,receipts
            with patch.object(recovery,"_prepare_prewrite_recovery",side_effect=prepare):
                result=recovery.execute_prewrite_recovery_held(a={},s=scope,m=fixture_modules,
                    lib={},old={},epoch={},env={"confirm":confirmation.append},work=work,
                    receipt_sha256=authorization["receipt_sha256"],assert_coordination=lambda:None)
            assert result=={"state":"ORIGINAL_READY_HELD","public_reopen_authorized":False,
                            "database_restore_authorized":False}
            assert len(confirmation)==1 and "POSSIBLE FORCED FALLBACK" in confirmation[0]
            directory=work/"prewrite-recovery"
            expected,stopped=recovery.completed_recovery_sequence(new,initial_running)
            assert stopped=={"backend"}
            assert {p.name for p in directory.iterdir()}==set(expected)|{"backend.exit","recovered-binding.json"}
            assert all((directory/n).read_bytes()==b"\n" for n in expected)
            exits={"backend":int((directory/"backend.exit").read_text())}
            assert recovery.validate_completed_recovery_files(new,initial_running,expected,exits)
            saved=json.loads((directory/"recovered-binding.json").read_bytes())
            actual=recovery.completed_recovery_binding(s=scope,t=t,record=record,base=base,
                original=oldids,candidate=new,initial_running=initial_running,
                activation_names=journal,cutover=checkpoint,authorization=authorization)
            assert actual==saved and saved["candidate_exits"]["backend"]==exits["backend"]
            assert saved["activation_authorization"]==authorization
            print("PASS: Actual bounded candidate stop policy")
            print("PASS: Actual recovery adapter durable journal, TCP readiness and completion binding")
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
