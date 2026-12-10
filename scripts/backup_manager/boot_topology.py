"""Review-only exact Docker network/volume topology verification.
No target discovery, host mount, writer exclusion or deployment authority.
"""
import ipaddress
from pathlib import Path
import re
from boot_identity import digest,profile
from hold_resume import validate_ids

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def hex_id(value):
    return isinstance(value,str) and re.fullmatch("[0-9a-f]{64}",value) is not None

def name_ok(value):
    return isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,254}",value)

def absolute(value):
    return isinstance(value,str) and Path(value).is_absolute() and ".." not in Path(value).parts

def evidence(ids,objects,running,network,volumes,network_name,volume_mounts):
    """Stable digest plus actual endpoint/mount mapping checks.
    Expected network and named volume destinations must be reviewed first.
    Non-volume mounts are still covered by the independent launch profile.
    """
    validate_ids(ids)
    need(set(objects)==set(running)==set(volume_mounts)==set(ids),"Incomplete topology")
    need(name_ok(network_name) and network["Name"]==network_name and hex_id(network["Id"])
         and network["Driver"]=="bridge" and network["Scope"]=="local"
         and network["Internal"] is True and network["Ingress"] is False,
         "Wrong isolated network")
    netid=network["Id"]
    members=network["Containers"] or {}
    need(set(members)=={ids[n] for n in ids if running[n] is True},
         "Unexpected network membership")
    wanted={v for spec in volume_mounts.values() for v in spec.values()}
    need(set(volumes)==wanted and all(name_ok(v) for v in wanted),
         "Unexpected volume inventory")
    stable_volumes={}
    for name,v in volumes.items():
        need(v["Name"]==name and v["Driver"]=="local" and v["Scope"]=="local"
             and not v.get("Options") and absolute(v["Mountpoint"])
             and isinstance(v.get("CreatedAt"),str) and v["CreatedAt"],
             "Wrong local volume identity")
        stable_volumes[name]={k:v.get(k) for k in
                              ("Name","Driver","Scope","Options","Mountpoint","CreatedAt","Labels")}
    need(len({v["Mountpoint"] for v in stable_volumes.values()})==len(stable_volumes),
         "Shared volume mountpoint")
    subnets=[ipaddress.ip_network(item["Subnet"]) for item in network["IPAM"]["Config"]
             if item.get("Subnet")]
    need(bool(subnets),"Missing network subnet")
    for n,cid in ids.items():
        obj=objects[n]
        profile(obj,cid,running[n])
        nets=obj["NetworkSettings"]["Networks"]
        need(set(nets)=={network_name},"Alternate container network")
        endpoint=nets[network_name]
        if running[n]:
            member=members[cid]
            need(endpoint["NetworkID"]==netid and hex_id(endpoint["EndpointID"])
                 and member["EndpointID"]==endpoint["EndpointID"]
                 and member["Name"]==obj["Name"].lstrip("/")
                 and member["MacAddress"]==endpoint["MacAddress"],
                 "Network endpoint identity mismatch")
            addresses=0
            for field,other in (("IPv4Address","IPAddress"),("IPv6Address","GlobalIPv6Address")):
                value=member.get(field)
                if value:
                    interface=ipaddress.ip_interface(value)
                    need(str(interface.ip)==endpoint.get(other)
                         and any(interface.version==net.version and interface.ip in net for net in subnets),
                         "Endpoint address outside enrolled network")
                    addresses+=1
                else:
                    need(not endpoint.get(other),"Unrecorded endpoint address")
            need(addresses>0,"Missing endpoint address")
        else:
            need(endpoint.get("NetworkID") in ("",netid)
                 and not endpoint.get("EndpointID"),"Stopped endpoint still attached")
        spec=volume_mounts[n]
        mounts=[m for m in obj["Mounts"] if m["Type"]=="volume"]
        need(len(mounts)==len(spec)
             and {m["Destination"]:m["Name"] for m in mounts}==spec,
             "Named volume mapping changed")
        for m in mounts:
            need(absolute(m["Destination"]) and m["Source"]==volumes[m["Name"]]["Mountpoint"]
                 and m["RW"] is True,"Named volume source/mode mismatch")
    net={k:network.get(k) for k in ("Id","Name","Created","Driver","Scope","Internal",
               "Ingress","Attachable","EnableIPv4","EnableIPv6","IPAM","Options","Labels",
               "ConfigOnly","ConfigFrom")}
    return digest({"network":net,"volumes":stable_volumes,"volume_mounts":volume_mounts})

def verify(expected,*args):
    need(hex_id(expected) and evidence(*args)==expected,"Enrolled topology changed")


def validate_runtime_scope(scope, pinned, ids):
    """Review scope combines independently pinned storage and topology.
    This is not yet a complete live route, legacy history or health scope.
    """
    validate_ids(ids)
    fields={"schema","ids","storage","topology","network_name","volume_mounts"}
    need(type(scope) is dict and type(scope.get("schema")) is int
         and scope["schema"] in (1,2,3,4,5,6),"Unknown runtime scope schema")
    if scope["schema"]>=2:
        fields.add("legacy")
    if scope["schema"]>=3:
        fields.add("daemons")
    if scope["schema"]>=4:
        fields.add("health")
    if scope["schema"]>=5:
        fields.add("public_route")
    if scope["schema"]==6:
        fields.add("installation")
    need(set(scope)==fields and scope["ids"]==ids and hex_id(pinned)
         and digest(scope)==pinned,"Runtime scope pin mismatch")
    if scope["schema"]>=2:
        need(hex_id(scope["legacy"]),"Invalid legacy history pin")
    if scope["schema"]>=3:
        need(hex_id(scope["daemons"]),"Invalid daemon scope pin")
    if scope["schema"]>=4:
        need(hex_id(scope["health"]),"Invalid frontend health scope pin")
    if scope["schema"]>=5:
        need(hex_id(scope["public_route"]),"Invalid public route scope pin")
    if scope["schema"]==6:
        need(hex_id(scope["installation"]),"Invalid installation scope pin")
    need(hex_id(scope["storage"]) and hex_id(scope["topology"])
         and name_ok(scope["network_name"]),"Invalid runtime scope")
    mounts=scope["volume_mounts"]
    need(type(mounts) is dict and set(mounts)==set(ids),"Incomplete volume scope")
    for spec in mounts.values():
        need(type(spec) is dict and all(absolute(p) and str(Path(p))==p
             and name_ok(n) for p,n in spec.items()),"Invalid volume scope")
    return scope


def verify_scope_topology(scope,pinned,ids,objects,running,network,volumes):
    validate_runtime_scope(scope,pinned,ids)
    verify(scope["topology"],ids,objects,running,network,volumes,
           scope["network_name"],scope["volume_mounts"])
