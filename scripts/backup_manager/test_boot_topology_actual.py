"""Actual disposable isolated bridge and named volume topology proof."""
import ipaddress
import json
import os
import subprocess
import time
import uuid
from boot_topology import evidence,verify,verify_scope_topology
from boot_identity import digest
from hold_resume import DATA,APPS,DOCKER

def call(*args):
    result=subprocess.run(DOCKER+args,capture_output=True,timeout=30)
    if result.returncode:
        print("FIXTURE DOCKER ERROR:",args[0],result.stderr.decode(errors="replace")[:1200],flush=True)
        result.check_returncode()
    return result.stdout.decode().strip()

def one(*args):
    return json.loads(call(*args))[0]

def reject(fn):
    try:
        fn()
    except RuntimeError:
        return
    raise AssertionError("Unsafe topology accepted")

def unused_fixture_subnet():
    # Hosted disposable networks only; no host route or existing network changes.
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    occupied=[]
    for netid in call("network","ls","-q","--no-trunc").splitlines():
        for entry in one("network","inspect",netid)["IPAM"]["Config"] or []:
            if entry.get("Subnet") and ":" not in entry["Subnet"]:
                occupied.append(ipaddress.ip_network(entry["Subnet"]))
    routes=json.loads(subprocess.run(("ip","-j","-4","route","show","table","all"),
                        check=True,capture_output=True,timeout=10).stdout)
    for route in routes:
        if route.get("dst") and route["dst"]!="default":
            occupied.append(ipaddress.ip_network(route["dst"],strict=False))
    candidates=(ipaddress.ip_network("10.253."+str(i)+".0/24") for i in range(1,255))
    subnet=next(n for n in candidates if not any(n.overlaps(o) for o in occupied))
    return subnet

def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    prefix="ccpc-topology-ci-"+uuid.uuid4().hex
    tag="ccpc.fixture="+prefix
    names={n:prefix+"-"+n for n in ("sites","logs","db-data")}
    ids={}
    made=[]
    network=None
    outsider=None
    image=one("image","inspect","mariadb:11.8")["Id"]
    spec={n:{} for n in DATA+APPS}
    for n in APPS:
        spec[n]={"/home/frappe/frappe-bench/sites":names["sites"],
                 "/home/frappe/frappe-bench/logs":names["logs"]}
    spec["db"]={"/var/lib/mysql":names["db-data"]}
    try:
        subnet=unused_fixture_subnet()
        network=call("network","create","--driver","bridge","--internal","--subnet",str(subnet),
                     "--label",tag,prefix)
        net=one("network","inspect",network)
        assert net["Id"]==network and net["Labels"]["ccpc.fixture"]==prefix
        ipv4=next(ipaddress.ip_network(x["Subnet"]) for x in net["IPAM"]["Config"]
                  if ":" not in x["Subnet"])
        static=str(ipv4.network_address+7)
        for name in names.values():
            assert call("volume","create","--label",tag,name)==name
            made.append(name)
        # Reserve static frontend endpoint before dynamic addresses are allocated.
        for n in ("frontend",)+tuple(n for n in DATA+APPS if n!="frontend"):
            args=["create","--name",prefix+"-"+n,"--label",tag,"--network",network,
                  "--network-alias","fixture-"+n,"--restart","no","--entrypoint","/bin/sh"]
            if n=="frontend":
                args+=["--ip",static]
            if n!="db":
                args+=["--tmpfs","/var/lib/mysql"]
            for dest,name in spec[n].items():
                args+=["--mount","type=volume,source="+name+",target="+dest]
            ids[n]=call(*args,image,"-c","trap 'exit 0' TERM; while :; do sleep 1 & wait $!; done")
        def args():
            objects={n:one("inspect",cid) for n,cid in ids.items()}
            running={n:o["State"]["Running"] for n,o in objects.items()}
            volumes={name:one("volume","inspect",name) for name in made}
            return (ids,objects,running,one("network","inspect",network),volumes,prefix,spec)
        pin=evidence(*args())
        scope=dict(schema=1,ids=ids,storage="a"*64,topology=pin,network_name=prefix,volume_mounts=spec)
        scope_pin=digest(scope)
        def scoped():
            a=args()
            return verify_scope_topology(scope,scope_pin,*a[:5])
        scoped()
        for cid in ids.values():
            call("start",cid)
        verify(pin,*args())
        scoped()
        reject(lambda:verify_scope_topology(dict(scope,storage="b"*64),scope_pin,*args()[:5]))
        print("PASS: Actual pinned runtime topology across start; wrong storage scope pin rejected",flush=True)
        print("PASS: Actual isolated bridge, static frontend endpoint and shared named volumes matched through start",flush=True)
        outsider=call("run","-d","--name",prefix+"-unexpected","--label",tag,
                      "--network",network,"--tmpfs","/var/lib/mysql","--entrypoint","/bin/sh",
                      image,"-c","exec sleep 60")
        reject(lambda:verify(pin,*args()))
        reject(scoped)
        obj=one("inspect",outsider)
        assert obj["Id"]==outsider and obj["Config"]["Labels"]["ccpc.fixture"]==prefix
        call("rm","-f","-v",outsider)
        outsider=None
        verify(pin,*args())
        import copy
        a=list(args())
        fake=copy.deepcopy(a[4])
        fake[names["sites"]]["Mountpoint"]="/wrong-volume"
        a[4]=fake
        reject(lambda:verify(pin,*a))
        a=list(args())
        a[3]=dict(a[3],Internal=False)
        reject(lambda:verify(pin,*a))
        print("PASS: Unexpected actual network member, wrong volume mountpoint and non-internal network rejected",flush=True)
        cid=ids["backend"]
        deadline=time.monotonic()+10
        while True:
            status=call("exec",cid,"cat","/proc/1/status")
            caught=int(next(x.split()[1] for x in status.splitlines() if x.startswith("SigCgt:")),16)
            if caught & (1<<14):
                break
            assert time.monotonic()<deadline
            time.sleep(0.1)
        call("kill","--signal=TERM",cid)
        deadline=time.monotonic()+10
        while one("inspect",cid)["State"]["Running"]:
            assert time.monotonic()<deadline
            time.sleep(0.1)
        verify(pin,*args())
        call("start",cid)
        verify(pin,*args())
        scoped()
        print("PASS: Exact network membership and volume identity survive actual application stop and same-ID restart",flush=True)
        from test_frontend_health_actual import exercise_health
        exercise_health(ids,network,prefix)
        from test_public_route_actual import exercise_proxy
        exercise_proxy(ids,network,prefix)
        from test_scoped_admission_actual import exercise
        exercise(ids,network,prefix,spec,pin)
    finally:
        for cid in list(ids.values())+([outsider] if outsider else []):
            obj=one("inspect",cid)
            assert obj["Id"]==cid and obj["Config"]["Labels"]["ccpc.fixture"]==prefix
            call("rm","-f","-v",cid)
        for name in made:
            assert one("volume","inspect",name)["Labels"]["ccpc.fixture"]==prefix
            call("volume","rm",name)
        if network:
            assert one("network","inspect",network)["Labels"]["ccpc.fixture"]==prefix
            call("network","rm",network)

if __name__=="__main__":
    main()
