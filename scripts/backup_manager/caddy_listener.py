"""Read-only boot-scoped Caddy process/listener and TLS file observation.

Independent pins must come from authenticated enrollment. The caller excludes
privileged changes and authenticates service identity and route completeness.
No signals, reload, discovery-based admission, credentials or key output.
Only the reviewed loopback TCP route is supported. Socket ownership is an
observation, not cryptographic peer authentication or continuous fencing.
"""
import hashlib
import os
import re
import stat
from pathlib import Path
from boot_identity import digest
from boot_evidence import BOOT_ID,kernel_boot_id
from storage_identity import process_identity
from caddy_route import validate as validate_route,verify as verify_route

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def sha(v):
    return isinstance(v,str) and re.fullmatch("[0-9a-f]{64}",v)

def number(v):
    return type(v) is int and v>0

def file_hash(path,limit,*,key=False):
    p=Path(path)
    need(p.is_absolute() and p.resolve(strict=True)==p,"Noncanonical Caddy file")
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and
             not st.st_mode&(0o077 if key else 0o022) and 0<st.st_size<=limit,
             "Unsafe Caddy file")
        h=hashlib.sha256()
        count=0
        while True:
            chunk=f.read(1024*1024)
            if not chunk: break
            count+=len(chunk)
            need(count<=limit,"Caddy file exceeds bound")
            h.update(chunk)
        def ident(s):
            return (s.st_dev,s.st_ino,s.st_mode,s.st_uid,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        need(count==st.st_size and ident(st)==ident(os.fstat(f.fileno()))==ident(p.lstat()),
             "Caddy file changed")
        return h.hexdigest(),[st.st_dev,st.st_ino]

def namespace(path):
    s=path.stat()
    return [s.st_dev,s.st_ino]

def sockets(proc):
    fds=list((proc/"fd").iterdir())
    need(len(fds)<=4096,"Caddy fd inventory exceeds bound")
    out=set()
    for fd in fds:
        try:
            target=fd.readlink()
        except FileNotFoundError:
            # HTTP connection descriptors can close concurrently. The
            # listening sockets must still appear in both snapshots.
            continue
        m=re.fullmatch(r"socket:\[([1-9][0-9]*)\]",str(target))
        if m: out.add(int(m[1]))
    return out

def rows(raw):
    lines=raw.splitlines()
    need(bool(lines) and "local_address" in lines[0] and "inode" in lines[0] and len(lines)<=16384,
         "Invalid or oversized network table")
    result=[]
    for line in lines[1:]:
        f=line.split()
        need(len(f)>=10 and re.fullmatch(r"[0-9A-F]{8}:[0-9A-F]{4}|[0-9A-F]{32}:[0-9A-F]{4}",f[1])
             and re.fullmatch("[0-9A-F]{2}",f[3]) and f[9].isdigit(),
             "Malformed network table")
        address,port=f[1].split(":")
        result.append((address,int(port,16),f[3],int(f[9])))
    return result

def listener_rows(tables,owned,ports):
    expected={("0100007F",p) for p in ports}
    hits=[]
    for kind,raw in tables.items():
        for address,port,state,inode in rows(raw):
            if kind.startswith("tcp") and state=="0A":
                if inode in owned or port in ports:
                    need(kind=="tcp" and (address,port) in expected and inode in owned,
                         "Unexpected or substitute Caddy listener")
                    hits.append((port,inode))
            elif kind.startswith("udp") and (inode in owned or port in ports):
                raise RuntimeError("Unexpected Caddy UDP socket")
    need(len(hits)==len(ports) and {p for p,_ in hits}==set(ports)
         and len({i for _,i in hits})==len(ports),"Missing or ambiguous Caddy listener")
    return [list(x) for x in sorted(hits)]

def observe(pid,ports,exe,cert,key):
    proc=Path("/proc")/str(pid)
    ident=list(process_identity(pid))
    net=namespace(proc/"ns/net")
    need(net==namespace(Path("/proc/self/ns/net")),"Caddy network namespace differs")
    need(namespace(proc/"root")==namespace(Path("/")),"Caddy root differs")
    uid=[x.split()[1:] for x in (proc/"status").read_text().splitlines() if x.startswith("Uid:")]
    need(len(uid)==1 and len(uid[0])==4 and all(x.isdigit() for x in uid[0]) and len(set(uid[0]))==1,
         "Unexpected Caddy process UID")
    need((proc/"exe").readlink()==Path(exe),"Unexpected Caddy executable")
    binary,binary_inode=file_hash(exe,128*1024*1024)
    need(namespace(proc/"exe")==binary_inode,"Caddy executable inode changed")
    argv=(proc/"cmdline").read_bytes()
    need(0<len(argv)<=65536 and argv.endswith(b"\0"),"Invalid Caddy arguments")
    certificate,ci=file_hash(cert,1024*1024)
    private,ki=file_hash(key,1024*1024,key=True)
    owned=sockets(proc)
    tables={name:(proc/"net"/name).read_text() for name in ("tcp","tcp6","udp","udp6")}
    listeners=listener_rows(tables,owned,ports)
    need(set(i for _,i in listeners)<=sockets(proc) and
         list(process_identity(pid))==ident and namespace(proc/"ns/net")==net and
         namespace(proc/"exe")==binary_inode and (proc/"cmdline").read_bytes()==argv,
         "Caddy process or listener changed")
    return {"process":ident,"net":net,"uid":int(uid[0][0]),"exe":exe,
            "binary":binary,"binary_inode":binary_inode,"argv":hashlib.sha256(argv).hexdigest(),
            "certificate":certificate,"cert_inode":ci,"key":private,"key_inode":ki,
            "listeners":listeners}

def validate(scope,pin,route,route_pin,public,public_pin):
    validate_route(route,route_pin,public,public_pin)
    need(type(scope) is dict and set(scope)=={"schema","boot","route","evidence"}
         and type(scope["schema"]) is int and scope["schema"]==1 and sha(pin)
         and digest(scope)==pin and scope["route"]==route_pin
         and isinstance(scope["boot"],str) and re.fullmatch(BOOT_ID,scope["boot"]),
         "Caddy custody scope mismatch")
    e=scope["evidence"]
    need(type(e) is dict and set(e)=={"process","net","uid","exe","binary","binary_inode",
         "argv","certificate","cert_inode","key","key_inode","listeners"},"Invalid Caddy evidence")
    for k,n in (("process",4),("net",2),("binary_inode",2),("cert_inode",2),("key_inode",2)):
        need(type(e[k]) is list and len(e[k])==n and all(number(x) for x in e[k]),
             "Invalid Caddy identity")
    need(type(e["uid"]) is int and e["uid"]>=0 and isinstance(e["exe"],str)
         and Path(e["exe"]).is_absolute() and str(Path(e["exe"]))==e["exe"] and
         all(sha(e[k]) for k in ("binary","argv","certificate","key")),"Invalid Caddy file evidence")
    ports=sorted((route["admin_port"],public["port"]))
    ls=e["listeners"]
    need(type(ls) is list and len(ls)==2 and all(type(x) is list and len(x)==2
         and all(number(v) for v in x) for x in ls) and [x[0] for x in ls]==ports
         and ls[0][1]!=ls[1][1],"Invalid listener inventory")
    return e,ports

def verify(scope,pin,route,route_pin,public,public_pin,ca,*,https=False):
    expected,ports=validate(scope,pin,route,route_pin,public,public_pin)
    def check():
        need(kernel_boot_id()==scope["boot"],"Caddy boot changed")
        actual=observe(expected["process"][0],ports,expected["exe"],route["cert"],route["key"])
        need(actual==expected and digest(scope)==pin,"Caddy process, listener or TLS file changed")
    check()
    result=verify_route(route,route_pin,public,public_pin,ca,https=https)
    check()
    result["enrolled_process_listeners_observed"]=True
    result["tls_file_pins_observed"]=True
    result["custody_scope"]=pin
    # Privileged administration and enrollment custody are separate.
    return result
