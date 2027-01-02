"""Equipment release successor identity, read-only library.

The previous enrollment remains immutable. No service action, automatic
re-enrollment, backup, or recovery is authorized by this module.
"""
import hashlib
import ipaddress
import json
from pathlib import Path
import re

RELEASE="e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
IMAGE="sha256:8289c303dfab2363ae0a7fe3e9b47601a0c8ead4d9ce849a5088326194b48def"
OLD_RECORD="4e5ca17e4bf1860a5da12435526a683ba24318e04af83f6d07af46ff3d593472"
BACKUP="c8b669e4ab9641a4970c274563a79e4a"
MANIFEST="e473e46b64fcdc2c9092647b34523773078f3c1c60c50a8752cb2b1bc033a14d"
NAME="ccpc-equipment-e7882b2"
APPS=("backend","websocket","frontend")
DATA=("db","redis-cache","redis-queue")

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,allow_nan=False).encode()).hexdigest()

def container(t,cid):
    return json.loads(t.docker("inspect","--type","container",cid))[0]

def network(t):
    return json.loads(t.docker("network","inspect",t.NET))[0]

def stable_network(net):
    # Docker's IP allocation counters and attached endpoints are runtime
    # state; all other fields are pinned. Check membership independently.
    status=net.get("Status")
    if status is not None:
        need(set(status)=={"IPAM"} and set(status["IPAM"])=={"Subnets"},"Unexpected network status")
        subnets=status["IPAM"]["Subnets"]
        need(set(subnets)=={"172.22.0.0/16"},"Unexpected IPAM status subnet")
        vals=subnets["172.22.0.0/16"]
        need(set(vals)=={"IPsInUse","DynamicIPsAvailable"} and
             all(type(v) is int and 0<=v<=65536 for v in vals.values()),"Invalid IPAM counters")
    need(net["Internal"] and net["Driver"]=="bridge" and
         {x["Subnet"] for x in net["IPAM"]["Config"]}=={"172.22.0.0/16"},"Wrong private network")
    return {k:v for k,v in net.items() if k not in ("Status","Containers")}

def profile(o,net):
    c=o["Config"];h=o["HostConfig"];ep=o["NetworkSettings"]["Networks"][net]
    return {"command":c["Cmd"],"entrypoint":c["Entrypoint"],"user":c["User"],
            "workdir":c["WorkingDir"],"env_sha256":digest(sorted(c["Env"])),
            "mounts":sorted(o["Mounts"],key=lambda m:json.dumps(m,sort_keys=True)),
            "host_sha256":digest(h),"aliases":sorted(ep.get("Aliases") or []),
            "ipam":ep.get("IPAMConfig")}

def fixed(o):
    # State timestamps and configuration remain exact for every unrelated
    # historical object and retained data service, including stopped objects.
    return digest([o["Id"],o["Name"],o["Image"],o["Config"],o["HostConfig"],
                   o["State"]["Running"],o["State"]["StartedAt"],
                   o["RestartCount"],sorted(o["Mounts"],key=lambda m:json.dumps(m,sort_keys=True))])

def volume_inventory(t):
    return {n:digest(json.loads(t.docker("volume","inspect",n))[0])
            for n in t.docker("volume","ls","-q").splitlines()}

def before(t,sc,record):
    """Capture only after exact old live admission under the shared lock."""
    need(sc.record_id(record)==OLD_RECORD and t.probe()==record,"Wrong predecessor")
    ids={n:v["id"] for n,v in record["services"].items()}
    objects={cid:container(t,cid) for cid in t.docker("ps","-aq","--no-trunc").splitlines()}
    net=network(t)
    need(set(net["Containers"])==set(ids.values()),"Wrong current endpoints")
    need({cid for cid,o in objects.items() if o["State"]["Running"]}==set(ids.values()),"Unexpected running container")
    apps={n:profile(objects[ids[n]],t.NET) for n in APPS}
    addresses={n:objects[ids[n]]["NetworkSettings"]["Networks"][t.NET]["IPAddress"] for n in APPS}
    need(len(set(addresses.values()))==3 and addresses["frontend"]=="172.22.0.7","Unexpected original addresses")
    need(all(ipaddress.IPv4Address(a) in ipaddress.IPv4Network("172.22.0.0/16") for a in addresses.values()),"Invalid original IP")
    need(all("phase1-"+n in apps[n]["aliases"] for n in APPS),"Original alias missing")
    old={n:{"id":ids[n],"image":objects[ids[n]]["Image"],"name":objects[ids[n]]["Name"],
            "started":objects[ids[n]]["State"]["StartedAt"],"profile":apps[n]} for n in APPS}
    return {"schema":1,"predecessor":OLD_RECORD,"release":RELEASE,"image":IMAGE,
            "backup":BACKUP,"manifest":MANIFEST,"old_apps":old,"addresses":addresses,
            "fixed":{cid:fixed(o) for cid,o in objects.items() if cid not in {ids[n] for n in APPS}},
            "network":digest(stable_network(net)),
            "data_endpoints":{ids[n]:net["Containers"][ids[n]] for n in DATA},
            "volumes":volume_inventory(t)}

def replacement(t,n,o,base,cid,running):
    old=base["old_apps"][n]["profile"]
    got=profile(o,t.NET)
    c=o["Config"];h=o["HostConfig"];ep=o["NetworkSettings"]["Networks"][t.NET]
    need(o["Id"]==cid and o["Name"]=="/"+NAME+"-"+n and o["Image"]==IMAGE
         and o["State"]["Running"] is running and not o["State"]["OOMKilled"]
         and not h["Privileged"] and not h.get("PortBindings") and not h.get("PublishAllPorts")
         and h["RestartPolicy"]["Name"]=="no" and set(o["NetworkSettings"]["Networks"])=={t.NET},
         "Replacement identity/state mismatch")
    need(c["Labels"].get("ccpc.release")==RELEASE and
         c["Labels"].get("ccpc.run")==t.RUN.name,"Replacement release labels missing")
    for k in ("command","entrypoint","user","workdir","env_sha256","mounts"):
        need(got[k]==old[k],"Replacement launch profile changed: "+k)
    need(set(got["aliases"]) in ({"phase1-"+n},{NAME+"-"+n,"phase1-"+n})
         and (got["ipam"] or {}).get("IPv4Address")==base["addresses"][n],"Replacement alias or IPAM changed")
    if running:
        need(ep["IPAddress"]==base["addresses"][n] and not ep.get("GlobalIPv6Address"),"Replacement address changed")
    return got

def proxy(t,record,ingress):
    need(ingress in ("active","inactive"),"Wrong ingress state")
    need(t.digest(t.trusted_file(t.UNIT))==record["proxy_unit_sha256"]
         and t.digest(t.trusted_file(t.DROP))==record["proxy_override_sha256"]
         and t.prop(t.UNIT.name,"FragmentPath")==str(t.UNIT)
         and t.prop(t.UNIT.name,"DropInPaths")==str(t.DROP)
         and t.prop(t.SOCKET,"DropInPaths")==""
         and t.prop(t.SOCKET,"Listen")=="127.0.0.1:8080 (Stream)"
         and t.prop(t.SOCKET,"ActiveState")==ingress
         and t.prop(t.UNIT.name,"ActiveState") in (("active","inactive") if ingress=="active" else ("inactive",))
         and t.prop("caddy","ActiveState")=="active","Proxy identity changed")
    t.proxy_target(t.prop(t.UNIT.name,"ExecStart"))

def probe(t,sc,record,base,new,ingress):
    """Exact six-service successor check, before/after public admission.

    No old identity monkeypatch. Caller independently authenticates the
    immutable baseline and candidate IDs against durable private receipts.
    """
    need(sc.record_id(record)==OLD_RECORD and base["predecessor"]==OLD_RECORD
         and base["release"]==RELEASE and base["image"]==IMAGE and base["backup"]==BACKUP
         and base["manifest"]==MANIFEST,"Wrong predecessor binding")
    need(set(new)==set(APPS) and len(set(new.values()))==3 and
         all(re.fullmatch("[0-9a-f]{64}",v) for v in new.values()),"Invalid successor IDs")
    t.validate_ids({**{n:record["services"][n]["id"] for n in DATA},**new})
    oldids={v["id"] for v in base["old_apps"].values()}
    fixedids=set(base["fixed"])
    need(not (set(new.values())&(oldids|fixedids)),"Successor aliases retained object")
    objects={cid:container(t,cid) for cid in t.docker("ps","-aq","--no-trunc").splitlines()}
    need(set(objects)==fixedids|oldids|set(new.values()),"Unexpected container inventory")
    need(all(fixed(objects[cid])==v for cid,v in base["fixed"].items()),"Historical or data object changed")
    for n in APPS:
        prior=base["old_apps"][n];o=objects[prior["id"]]
        need(o["Name"]==prior["name"] and o["Image"]==prior["image"] and
             not o["State"]["Running"] and o["State"]["StartedAt"]==prior["started"]
             and profile(o,t.NET)==prior["profile"],"Predecessor app not preserved")
    dataids={record["services"][n]["id"] for n in DATA}
    active=dataids|set(new.values())
    need({cid for cid,o in objects.items() if o["State"]["Running"]}==active,"Unexpected running inventory")
    for n in DATA:
        need(t.identity(objects[record["services"][n]["id"]],n,record["services"][n]["id"])==
             record["services"][n],"Data service identity changed")
    services={n:record["services"][n] for n in DATA}
    net=network(t)
    need(net["Id"]==record["network_id"] and digest(stable_network(net))==base["network"] and
         set(net["Containers"])==active and
         all(net["Containers"].get(cid)==e for cid,e in base["data_endpoints"].items()),"Network or retained endpoint changed")
    need(volume_inventory(t)==base["volumes"],"Volume inventory changed")
    for n,cid in new.items():
        o=objects[cid];p=replacement(t,n,o,base,cid,True)
        ep=o["NetworkSettings"]["Networks"][t.NET];e=net["Containers"][cid]
        need(e["Name"]==o["Name"][1:] and e["IPv4Address"]==base["addresses"][n]+"/16"
             and e["IPv6Address"]=="" and e["EndpointID"]==ep["EndpointID"] and
             e["MacAddress"]==ep["MacAddress"],"Successor endpoint mismatch")
        services[n]={"id":cid,"image":IMAGE,"name":o["Name"],"profile_sha256":digest(p)}
    sites=Path(record["volumes"]["sites"])
    common=json.loads((sites/"common_site_config.json").read_bytes())
    site=json.loads((sites/t.SITE/"site_config.json").read_bytes())
    need(t.site_config(common,site)==record["database"] and
         t.digest(json.dumps([common,site],sort_keys=True).encode())==record["config_sha256"],
         "Live configuration changed")
    need(not any(v for k,v in dict(common,**site).items() if k.startswith("ccpc_intercompany_")),"Billing activation present")
    for n in ("redis-cache","redis-queue"):
        need(t.docker("exec",record["services"][n]["id"],"redis-cli","PING")=="PONG","Redis unavailable")
    proxy(t,record,ingress)
    return {"schema":1,"predecessor":OLD_RECORD,"baseline_sha256":digest(base),
            "release":RELEASE,"backup":BACKUP,"manifest":MANIFEST,"services":services,
            "network_id":record["network_id"],"config_sha256":record["config_sha256"],
            "proxy_unit_sha256":record["proxy_unit_sha256"],"proxy_override_sha256":record["proxy_override_sha256"],
            "volumes":record["volumes"],"database":record["database"],"site":record["site"]}
