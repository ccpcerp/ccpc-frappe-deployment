"""Read-only direct frontend health observation, independent of public ingress.

The reviewed scope pins static private frontend, host bridge route and Host
header. Ping is liveness evidence only, not business transaction, release
barrier or public TLS/proxy proof. No service mutation.
"""
import http.client
import ipaddress
import json
import re
from boot_identity import digest
from boot_topology import name_ok
from hold_resume import validate_ids
from runtime_inspector import inspect_containers, command, unique

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def ipv4(value):
    need(isinstance(value,str),"Invalid route address")
    address=ipaddress.IPv4Address(value)
    need(str(address)==value and address.is_private and not address.is_loopback
         and not address.is_link_local and not address.is_unspecified
         and not address.is_multicast and not address.is_reserved,"Expected private IPv4")
    return address

def validate(scope,pinned):
    need(type(scope) is dict and set(scope)=={"schema","frontend","network","address",
         "source","bridge","port","host"} and type(scope["schema"]) is int
         and scope["schema"]==1 and isinstance(pinned,str)
         and re.fullmatch("[0-9a-f]{64}",pinned) and digest(scope)==pinned,
         "Frontend route scope pin mismatch")
    need(isinstance(scope["frontend"],str) and re.fullmatch("[0-9a-f]{64}",scope["frontend"])
         and name_ok(scope["network"]) and isinstance(scope["bridge"],str)
         and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}",scope["bridge"])
         and type(scope["port"]) is int and 1<=scope["port"]<=65535
         and isinstance(scope["host"],str) and len(scope["host"])<=253
         and all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",p)
                 for p in scope["host"].split(".")),"Invalid frontend route scope")
    need(ipv4(scope["address"])!=ipv4(scope["source"]),"Frontend and gateway coincide")
    return scope

def route(address):
    ipv4(address)
    rows=json.loads(command(("/usr/sbin/ip","-j","-4","route","get",address)),
                    object_pairs_hook=unique)
    need(type(rows) is list and len(rows)==1,"Ambiguous frontend route")
    row=rows[0]
    need(row.get("dst")==address and not row.get("gateway")
         and row.get("type","unicast")=="unicast" and name_ok(row.get("dev"))
         and isinstance(row.get("prefsrc"),str),"Unexpected routed frontend")
    ipv4(row["prefsrc"])
    return (row["dev"],row["prefsrc"])

def ping(address,port,host,source):
    """Fixed read-only endpoint; no DNS, redirect, proxy, credentials or retry."""
    c=http.client.HTTPConnection(address,port,timeout=2,source_address=(source,0))
    try:
        c.connect()
        need(c.sock.getpeername()==(address,port) and c.sock.getsockname()[0]==source,
             "Frontend connection identity mismatch")
        c.request("GET","/api/method/ping",headers={"Host":host,"Connection":"close"})
        r=c.getresponse()
        need(r.status==200 and r.getheader("Content-Type","").split(";")[0].strip()=="application/json",
             "Frontend ping response rejected")
        raw=r.read(4097)
        need(len(raw)<=4096 and json.loads(raw,object_pairs_hook=unique)=={"message":"pong"},
             "Frontend ping payload rejected")
    finally:
        c.close()
    return True

class FrontendHealth:
    def __init__(self,scope,pinned):
        validate(scope,pinned)
        self.scope,self.pinned=scope,pinned

    def __call__(self,ids):
        validate_ids(ids)
        s=validate(self.scope,self.pinned)
        need(ids["frontend"]==s["frontend"],"Wrong frontend ID")
        def snapshot():
            o=inspect_containers(ids)["frontend"]
            n=o["NetworkSettings"]["Networks"]
            need(o["Id"]==s["frontend"] and o["State"]["Running"] is True
                 and not o["State"]["Paused"] and set(n)=={s["network"]},
                 "Frontend not running on enrolled network")
            e=n[s["network"]]
            need(e.get("IPAddress")==s["address"]
                 and (e.get("IPAMConfig") or {}).get("IPv4Address")==s["address"]
                 and isinstance(e.get("EndpointID"),str) and re.fullmatch("[0-9a-f]{64}",e["EndpointID"]),
                 "Static frontend endpoint changed")
            need(route(s["address"])==(s["bridge"],s["source"]),"Enrolled bridge route changed")
            return (o["State"]["Pid"],o["State"]["StartedAt"],e["EndpointID"])
        first=snapshot()
        need(ping(s["address"],s["port"],s["host"],s["source"]) is True
             and snapshot()==first,"Frontend changed during health check")
        return True
