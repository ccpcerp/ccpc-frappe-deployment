"""Review-only public ingress configuration and HTTPS verification.

Independent pin custody required. Pre-admission checks never connect to
public HTTPS; post-admission checks validate the pinned peer and CA with
normal TLS hostname verification. Loaded unit properties and file hashes
are observations, not proof of Caddy live config, firewall or all routes.
No install, restart, reload, enrollment or writes.
"""
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
from boot_identity import digest
from runtime_inspector import command,unique

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def sha(value):
    return isinstance(value,str) and re.fullmatch("[0-9a-f]{64}",value)

def path_ok(value):
    return isinstance(value,str) and Path(value).is_absolute() and str(Path(value))==value and ".." not in Path(value).parts

def trusted_bytes(path):
    p=Path(path)
    need(path_ok(str(p)) and p.resolve(strict=True)==p,"Noncanonical reviewed file")
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        before=os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_uid==0
             and not before.st_mode&0o022 and 0<before.st_size<=1024*1024,
             "Unsafe reviewed file")
        raw=f.read(1024*1024+1)
        fingerprint=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        need(len(raw)==before.st_size and fingerprint(before)==fingerprint(os.fstat(f.fileno()))
             ==fingerprint(p.lstat()),"Reviewed file changed")
    return raw

def stable_exec(value):
    """Exclude changing execution status, not the launch command.
    Reject multiple commands, ignored failures or ambiguous formatting.
    """
    m=re.fullmatch(r"\{\s*path=(\S+)\s*;\s*argv\[\]=(.*?)\s*;\s*ignore_errors=no\s*;[^{}]*\}",value)
    need(m is not None and m[2] and ";" not in m[2],"Unexpected loaded executable")
    return m[1]+" | "+m[2]

def unit_properties(unit,keys):
    need(isinstance(unit,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\.(service|socket)",unit),
         "Invalid reviewed unit")
    raw=command(("/usr/bin/systemctl","show",unit,"--no-pager",
                 *tuple("--property="+k for k in keys))).decode()
    result={}
    for line in raw.splitlines():
        key,sep,value=line.partition("=")
        need(sep and key in keys and key not in result,"Unexpected unit property")
        result[key]=stable_exec(value) if key=="ExecStart" else value
    need(set(result)==set(keys),"Missing loaded unit property")
    return result

COMMON=("Id","LoadState","NeedDaemonReload","FragmentPath","DropInPaths","BindsTo","After")
SOCKET=COMMON+("Listen","Accept","Service")
SERVICE=COMMON+("ExecStart","Restart","PrivateNetwork","NetworkNamespacePath","IPAddressAllow","IPAddressDeny")
GATE=COMMON+("ExecStart","Type","NotifyAccess","Restart","WatchdogUSec")

def validate(scope,pinned):
    fields={"schema","host","address","port","ca","files","gate","socket","service","properties"}
    need(type(scope) is dict and type(scope.get("schema")) is int and scope["schema"] in (1,2),
         "Unknown public route schema")
    if scope["schema"]==2:
        fields.update(("upstream","listen"))
    need(set(scope)==fields and sha(pinned) and digest(scope)==pinned,"Public route pin mismatch")
    host=scope["host"]
    need(isinstance(host,str) and "." in host and len(host)<=253
         and all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",p)
                 for p in host.split(".")),"Invalid HTTPS hostname")
    addr=ipaddress.IPv4Address(scope["address"])
    need(str(addr)==scope["address"] and not addr.is_unspecified and not addr.is_multicast
         and not addr.is_link_local and type(scope["port"]) is int and 1<=scope["port"]<=65535,
         "Invalid reviewed HTTPS peer")
    files=scope["files"]
    need(type(files) is dict and 1<=len(files)<=32 and all(path_ok(k) and sha(v) for k,v in files.items())
         and scope["ca"] in files,"Incomplete configuration/CA pins")
    g,s,a=(scope[x] for x in ("gate","socket","service"))
    need(isinstance(s,str) and re.fullmatch(r"ccpc-[a-z0-9-]+\.socket",s)
         and a==s.removesuffix(".socket")+".service" and isinstance(g,str)
         and re.fullmatch(r"ccpc-[a-z0-9-]+\.service",g) and g!=a,"Invalid unit pair")
    props=scope["properties"]
    need(type(props) is dict and set(props)=={g,s,a},"Missing unit inventory")
    for u,keys in ((g,GATE),(s,SOCKET),(a,SERVICE)):
        p=props[u]
        need(type(p) is dict and set(p)==set(keys) and all(isinstance(v,str) for v in p.values())
             and p["Id"]==u and p["LoadState"]=="loaded" and p["NeedDaemonReload"]=="no"
             and p["FragmentPath"] in files
             and all(x in files for x in p["DropInPaths"].split()),"Invalid unit configuration")
    need(g in props[s]["BindsTo"].split() and g in props[s]["After"].split()
         and {g,s}<=set(props[a]["BindsTo"].split()) and {g,s}<=set(props[a]["After"].split())
         and props[g]["Type"]=="notify" and props[g]["NotifyAccess"]=="main"
         and props[g]["Restart"]==props[a]["Restart"]=="no"
         and props[g]["WatchdogUSec"] not in ("","0","0us","infinity")
         and props[s]["Accept"]=="no" and props[s]["Service"]==a
         and props[a]["PrivateNetwork"]=="no" and not props[a]["NetworkNamespacePath"]
         and not props[a]["IPAddressAllow"] and not props[a]["IPAddressDeny"],
         "Required fail-closed unit policy missing")
    if scope["schema"]==2:
        def endpoint(value):
            need(type(value) is str and re.fullmatch(r"[0-9.]+:[0-9]+",value),"Invalid reviewed endpoint")
            ip,port=value.rsplit(":",1)
            addr=ipaddress.IPv4Address(ip)
            need(str(addr)==ip and str(int(port))==port and 1<=int(port)<=65535,
                 "Invalid reviewed endpoint")
            return addr,int(port)
        upstream,_=endpoint(scope["upstream"])
        listen,_=endpoint(scope["listen"])
        need(upstream.is_private and not upstream.is_loopback and not upstream.is_link_local
             and not upstream.is_unspecified and not upstream.is_multicast and str(listen)=="127.0.0.1",
             "Expected private upstream and loopback listener")
        need(props[s]["Listen"]==scope["listen"]+" (Stream)","Unexpected proxy listener")
        executables=("/usr/lib/systemd/systemd-socket-proxyd","/lib/systemd/systemd-socket-proxyd")
        need(any(props[a]["ExecStart"]==exe+" | "+exe+" "+scope["upstream"]
                 for exe in executables),"Unexpected proxy executable or destination")
    return scope

def tls_ping(host,address,port,ca_bytes):
    """Direct fixed IPv4 TCP connection; normal SNI, hostname and CA checks."""
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version=ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=ca_bytes.decode("ascii"))
    need(context.check_hostname and context.verify_mode==ssl.CERT_REQUIRED,"TLS verification required")
    conn=http.client.HTTPConnection(host,port,timeout=4)
    try:
        with socket.create_connection((address,port),timeout=4) as raw:
            need(raw.getpeername()==(address,port),"Wrong HTTPS peer")
            with context.wrap_socket(raw,server_hostname=host) as secure:
                conn.sock=secure
                conn.request("GET","/api/method/ping",headers={"Host":host,"Connection":"close"})
                response=conn.getresponse()
                need(response.status==200 and response.getheader("Content-Type","").split(";")[0].strip()=="application/json",
                     "Public ping status rejected")
                body=response.read(4097)
                need(len(body)<=4096 and json.loads(body,object_pairs_hook=unique)=={"message":"pong"},
                     "Public ping payload rejected")
    finally:
        conn.close()
    return True

class PublicRoute:
    def __init__(self,scope,pinned):
        validate(scope,pinned)
        self.scope,self.pinned=scope,pinned

    def configuration(self):
        s=validate(self.scope,self.pinned)
        def snapshot():
            files={p:trusted_bytes(p) for p in s["files"]}
            need(all(hashlib.sha256(data).hexdigest()==s["files"][p] for p,data in files.items()),
                 "Reviewed route file changed")
            for role,keys in (("gate",GATE),("socket",SOCKET),("service",SERVICE)):
                unit=s[role]
                need(unit_properties(unit,keys)==s["properties"][unit],"Loaded ingress policy changed")
            return files[s["ca"]]
        first=snapshot()
        need(snapshot()==first,"Route evidence changed")
        return first

    def public_verified(self):
        s=validate(self.scope,self.pinned)
        ca=self.configuration()
        def dns():
            answers={x[4][0] for x in socket.getaddrinfo(s["host"],s["port"],type=socket.SOCK_STREAM)}
            need(answers=={s["address"]},"Public DNS differs from enrolled peer")
        dns()
        need(tls_ping(s["host"],s["address"],s["port"],ca) is True,"HTTPS health denied")
        dns()
        need(self.configuration()==ca,"Public configuration changed")
        return True
