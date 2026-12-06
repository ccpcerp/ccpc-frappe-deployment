"""Read-only exact Caddy loaded-route observation, review only.

Fixed loopback administration listener, GET only. The independently pinned
configuration is deliberately a narrow single-server/single-route contract.
The caller must authenticate admin listener/process custody independently;
loopback HTTP is not an authenticated transport. No reload, config mutation,
DNS change, admission or complete route/fencing authority.
"""
import hashlib
import http.client
import json
import re
from pathlib import Path
from boot_identity import digest
from public_route import validate as validate_public,tls_ping
from runtime_inspector import unique

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def port(v):
    return type(v) is int and 1<=v<=65535

def path(v):
    return isinstance(v,str) and Path(v).is_absolute() and str(Path(v))==v and ".." not in Path(v).parts

def validate(scope,pin,public,public_pin):
    validate_public(public,public_pin)
    need(type(scope) is dict and set(scope)=={"schema","public","admin_port","config","cert","key","backend_host"}
         and type(scope["schema"]) is int and scope["schema"]==1
         and isinstance(pin,str) and re.fullmatch("[0-9a-f]{64}",pin) and digest(scope)==pin
         and scope["public"]==public_pin and public["schema"]==2,
         "Caddy route scope mismatch")
    need(port(scope["admin_port"]) and scope["admin_port"]!=public["port"]
         and public["address"]=="127.0.0.1" and path(scope["cert"]) and path(scope["key"])
         and scope["cert"]!=scope["key"] and
         isinstance(scope["backend_host"],str) and re.fullmatch("[A-Za-z0-9.-]{1,253}",scope["backend_host"]),
         "Unsupported Caddy route contract")
    admin="127.0.0.1:"+str(scope["admin_port"])
    expected={"admin":{"listen":admin,"config":{"persist":False}},
        "apps":{"http":{"servers":{"ccpc":{"listen":["127.0.0.1:"+str(public["port"])],
            "automatic_https":{"disable":True},"protocols":["h1","h2"],"tls_connection_policies":[{}],
            "routes":[{"match":[{"host":[public["host"]]}],"handle":[{
                "handler":"reverse_proxy","upstreams":[{"dial":public["listen"]}],
                "headers":{"request":{"set":{"Host":[scope["backend_host"]]}}}
            }],"terminal":True}]}}},
            "tls":{"certificates":{"load_files":[{"certificate":scope["cert"],"key":scope["key"]}]}}}}
    need(scope["config"]==expected and type(scope["config"]) is dict
         and digest(scope["config"])==digest(expected),"Unexpected Caddy route or config")
    return expected

def loaded(port_number):
    need(port(port_number),"Invalid local administration port")
    conn=http.client.HTTPConnection("127.0.0.1",port_number,timeout=3)
    try:
        conn.connect()
        need(conn.sock.getpeername()==("127.0.0.1",port_number),"Wrong administration peer")
        conn.request("GET","/config/",headers={"Host":"127.0.0.1:"+str(port_number),
                                              "Connection":"close"})
        response=conn.getresponse()
        need(response.status==200 and response.getheader("Content-Type","").split(";")[0].strip()=="application/json",
             "Caddy loaded config unavailable")
        data=response.read(1024*1024+1)
        need(0<len(data)<=1024*1024,"Caddy configuration exceeds reviewed bound")
        return json.loads(data,object_pairs_hook=unique)
    finally:
        conn.close()

def verify(scope,pin,public,public_pin,ca,*,https=False):
    expected=validate(scope,pin,public,public_pin)
    need(type(https) is bool,"Invalid public probe mode")
    def check():
        need(digest(loaded(scope["admin_port"]))==digest(expected),"Loaded Caddy configuration drift")
        need(digest(scope)==pin and digest(public)==public_pin,"Route scope changed")
    need(type(ca) is bytes and hashlib.sha256(ca).hexdigest()==public["files"][public["ca"]],
         "Caddy CA differs from reviewed public trust pin")
    check()
    if https:
        need(tls_ping(public["host"],public["address"],public["port"],ca) is True,
             "Caddy HTTPS health denied")
    check()
    return {"schema":1,"scope":pin,"loaded_route_verified":True,
            "https_observed":https,"admin_custody_verified":False,
            "complete_routes_verified":False,"authorized":False}
