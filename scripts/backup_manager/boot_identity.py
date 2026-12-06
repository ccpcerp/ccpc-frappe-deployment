"""Cold-boot identity and runtime epoch evidence. Review library, no mutation.

Permanent launch identity is deliberately separate from the running data
epoch. No silent re-enrollment, old verifier modification or boot authority.
Caller must independently authenticate enrollment custody, host, network,
volume/device identity, site config, routes and recovery state.
"""
import hashlib
import json
import re
from hold_resume import DATA, validate_ids
from boot_evidence import BOOT_ID, kernel_boot_id

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,allow_nan=False,
                                    separators=(",",":")).encode()).hexdigest()

def profile(obj,cid,running):
    need(type(running) is bool and obj["Id"]==cid
         and re.fullmatch("[0-9a-f]{64}",cid),"Wrong container ID")
    s=obj["State"]
    need(s["Running"] is running and s["Paused"] is False
         and s["Restarting"] is False and s["Dead"] is False
         and not s["OOMKilled"] and not s["Error"],"Unexpected container state")
    h=dict(obj["HostConfig"])
    # Docker may materialize the default OOM-kill policy at first start.
    # Never accept disabled OOM killing or non-boolean truthy/falsy values.
    oom=h.get("OomKillDisable")
    need(oom is None or oom is False,"Unexpected OOM kill policy")
    h["OomKillDisable"]=False
    need(h["RestartPolicy"]["Name"]=="no" and not h["Privileged"]
         and not h.get("PortBindings") and not h.get("PublishAllPorts"),
         "Unsafe container launch policy")
    need(re.fullmatch("sha256:[0-9a-f]{64}",obj["Image"]),"Invalid image identity")
    nets=obj["NetworkSettings"]["Networks"]
    endpoints={}
    for name,n in nets.items():
        # IPAddress, EndpointID, MAC and gateway may be allocated on start.
        # Independently authenticate network ID and current membership.
        ipam=n.get("IPAMConfig")
        if running and ipam and ipam.get("IPv4Address"):
            need(n["IPAddress"]==ipam["IPv4Address"],"Static IPv4 changed")
        if running and ipam and ipam.get("IPv6Address"):
            need(n["GlobalIPv6Address"]==ipam["IPv6Address"],"Static IPv6 changed")
        endpoints[name]={k:n.get(k) for k in
                        ("IPAMConfig","Aliases","Links","DriverOpts","GwPriority")}
    return digest({"id":cid,"name":obj["Name"],"image":obj["Image"],
                   "config":obj["Config"],"host":h,
                   "mounts":sorted(obj["Mounts"],key=digest),"endpoints":endpoints})

def profiles(ids,objects,running):
    validate_ids(ids)
    need(set(objects)==set(running)==set(ids),"Incomplete service inventory")
    return {name:profile(objects[name],cid,running[name]) for name,cid in ids.items()}

def verify_permanent(ids,expected,objects,running):
    need(profiles(ids,objects,running)==expected,"Permanent identity changed")

def data_epoch(ids,expected,objects,running,boot_id):
    """Return a candidate runtime receipt, never authorize rebinding.
    Data restarts must invalidate old receipts even on the same kernel boot.
    App lifecycle may legitimately change during a managed backup.
    """
    need(isinstance(boot_id,str) and re.fullmatch(BOOT_ID,boot_id)
         and boot_id==kernel_boot_id(),"Wrong kernel boot")
    verify_permanent(ids,expected,objects,running)
    epochs={}
    for name in DATA:
        s=objects[name]["State"]
        started=s["StartedAt"]
        need(running[name] is True and type(s["Pid"]) is int and s["Pid"]>1
             and isinstance(started,str) and not started.startswith("0001-")
             and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z",started),
             "Data service epoch unavailable")
        epochs[name]={"id":ids[name],"started_at":started,"pid":s["Pid"]}
    return {"schema":1,"boot_id":boot_id,"permanent":digest(expected),"data":epochs}

def verify_epoch(receipt,ids,expected,objects,running,boot_id):
    need(receipt==data_epoch(ids,expected,objects,running,boot_id),
         "Data runtime epoch changed")
