"""Resume only the failed DEVELOPMENT disposable setup (exit 1).
Preserve original failed setup, Redis, volumes, bridge and original config.
No live mounts, fresh network, forced kill, replay or production action.
"""
import ipaddress
import json
import os
from pathlib import Path
import socket
import stat
import re
import subprocess
import sys
import time

D = ("docker", "--host", "unix:///var/run/docker.sock")
APP = "sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c"
REDIS = "sha256:9d317178eceac8454a2284a9e6df2466b93c745529947f0cd42a0fa9609d7005"
BENCH = "/home/frappe/frappe-bench"
P = "ccpc-dev-ws-init-8b"
NET = P+"-internal"
BRIDGE = "br-ccpcdev8b"
SUBNET = "172.24.0.0/24"
WORK = Path("/var/lib")/P
SCOPE = "DEVELOPMENT-DISPOSABLE-WEBSOCKET-RESUME-ONLY"
DIAGNOSTICS = False


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def docker(*args, timeout=60):
    p = subprocess.run(D+args, capture_output=True, timeout=timeout)
    if p.returncode:
        if DIAGNOSTICS:
            write_private("resume-docker-error.log",(args[0]+" exit "+str(p.returncode)+"\n").encode()+p.stderr[:32768]+b"\n")
        raise RuntimeError("Docker command failed: "+args[0]+"; private diagnostic retained if continuation started")
    return p.stdout.decode().strip()


def obj(kind, name):
    rows = json.loads(docker(kind, "inspect", name))
    need(len(rows) == 1, "Ambiguous inspected object")
    return rows[0]


def isolated():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==0
         and os.environ.get("SUDO_USER")=="gani"
         and socket.gethostname().split(".")[0]=="ccpcerpserver","Wrong DEVELOPMENT host")
    need(docker("info","--format","{{.Name}}").split(".")[0]=="ccpcerpserver",
         "Wrong local Docker daemon")



def mounts(o):
    return sorted(o["Mounts"],key=lambda m:json.dumps(m,sort_keys=True))


def fingerprint(o):
    s=o["State"]
    return (o["Id"],o["Image"],s["Running"],s["Paused"],s["StartedAt"],s["Pid"],mounts(o))


def private_work():
    s=WORK.lstat()
    need(WORK.resolve()==WORK and stat.S_ISDIR(s.st_mode) and s.st_uid==0
         and stat.S_IMODE(s.st_mode)==0o700,"Unsafe retained work directory")


def read_private(name,limit=1048576):
    with os.fdopen(os.open(WORK/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1
             and not s.st_mode&0o077 and s.st_size<=limit,"Unsafe retained receipt")
        data=f.read(limit+1)
        need(len(data)==s.st_size,"Receipt size changed")
        return data


def syncdir(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_private(name,data):
    with os.fdopen(os.open(WORK/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    syncdir(WORK)


def synthetic_config():
    return json.dumps({"redis_queue":"redis://phase1-queue:6379",
                       "redis_socketio":"redis://phase1-queue:6379",
                       "redis_cache":"redis://phase1-queue:6379",
                       "socketio_port":9000,"pause_scheduler":1,"disable_scheduler":1},sort_keys=True).encode()+b"\n"


def config_receipt(path):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and (s.st_uid,s.st_gid)==(1000,1000)
             and stat.S_IMODE(s.st_mode)==0o644 and s.st_nlink==1 and 0<s.st_size<=65536,
             "Unexpected inherited config identity")
        data=f.read(65537)
        need(len(data)==s.st_size and isinstance(json.loads(data),dict),"Invalid inherited config")
        return data,(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)


def replace_config(site,guard):
    path=site/"common_site_config.json"
    original,identity=config_receipt(path)
    temp=site/".ccpc-ws-init-8b-config"
    need(not os.path.lexists(temp),"Prior replacement staging exists")
    write_private("inherited-config.json",original)
    with os.fdopen(os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
        os.fchown(f.fileno(),1000,1000)
        os.fchmod(f.fileno(),0o644)
        f.write(synthetic_config())
        f.flush()
        os.fsync(f.fileno())
    guard()
    need(config_receipt(path)==(original,identity),"Inherited configuration changed")
    need(config_receipt(temp)[0]==synthetic_config(),"Staged config changed")
    os.replace(temp,path)
    syncdir(site)
    need(config_receipt(path)[0]==synthetic_config(),"Synthetic config verification failed")


def app_mounts():
    return ("--user","1000:1000","--workdir",BENCH,
            "--mount","type=volume,src="+P+"-sites,dst="+BENCH+"/sites",
            "--mount","type=volume,src="+P+"-logs,dst="+BENCH+"/logs")


def create_args(name,network):
    return ("create","--pull=never","--restart=no","--name",P+"-"+name,
            "--label","ccpc.rehearsal="+P,"--network",network,
            "--memory","512m","--memory-swap","512m","--cpus","1","--pids-limit","128",
            "--security-opt","no-new-privileges=true")


def websocket_args():
    return create_args("websocket",NET)+("--init",)+app_mounts()+(
        "--entrypoint","/usr/local/bin/entrypoint.sh",APP,"node",BENCH+"/apps/frappe/socketio.js")


def process_identity(o, proc=Path("/proc")):
    pid=o["State"]["Pid"]
    need(type(pid) is int and pid>1,"Invalid init PID")
    p=proc/str(pid)
    need((p/"exe").readlink().name=="docker-init","PID1 not Docker init")
    children=(p/"task"/str(pid)/"children").read_text().split()
    need(len(children)==1 and children[0].isdecimal(),"Unexpected init child inventory")
    child=proc/children[0]
    argv=(child/"cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    need((child/"exe").readlink().name=="node" and len(argv)==2
         and Path(os.fsdecode(argv[0])).name=="node"
         and argv[1]==os.fsencode(BENCH+"/apps/frappe/socketio.js"),"Unexpected Node process")
    ticks=lambda path:int((path/"stat").read_text().rsplit(")",1)[1].split()[19])
    return pid,o["State"]["StartedAt"],ticks(p),int(children[0]),ticks(child)


def check_exit(s):
    need(s["Running"] is False and s["Paused"] is False and s["OOMKilled"] is False
         and s["ExitCode"] in (0,143),"TERM exit unacceptable; no escalation")


def wait(fn,label,seconds=60):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        if fn():
            return
        time.sleep(1)
    raise RuntimeError(label+" timeout; no escalation")


def main():
    global DIAGNOSTICS
    need(sys.argv[1:]==[SCOPE],"Wrong disposable scope")
    isolated()
    os.umask(0o077)
    private_work()
    need(set(p.name for p in WORK.iterdir())=={"before.json","redis.id","setup.id"},
         "Unexpected retained stage; no replay")
    old=json.loads(read_private("before.json"))
    need(isinstance(old,dict) and all(re.fullmatch("[0-9a-f]{64}",k) and
         isinstance(v,list) and len(v)==7 and v[0]==k for k,v in old.items()),"Invalid original baseline")
    old={k:tuple(v) for k,v in old.items()}
    ids={n:read_private(n+".id",128).decode().strip() for n in ("redis","setup")}
    need(len(set(ids.values()))==2 and all(re.fullmatch("[0-9a-f]{64}",c) and c not in old
         for c in ids.values()),"Invalid retained IDs")
    for image in (APP,REDIS):
        o=obj("image",image)
        need(o["Id"]==image and o["Architecture"]=="amd64" and o["Os"]=="linux","Wrong image")
    net=obj("network",NET)["Id"]
    need(re.fullmatch("[0-9a-f]{64}",net) is not None,"Invalid retained network")
    root=Path(docker("info","--format","{{.DockerRootDir}}"))
    need(root.resolve()==root and root.is_dir(),"Wrong Docker root")
    def volume_guard(v):
        o=obj("volume",P+"-"+v)
        need(o["Name"]==P+"-"+v and o["Driver"]=="local"
             and not o.get("Options") and o["Labels"].get("ccpc.rehearsal")==P,
             "Wrong disposable volume")
        path=root/"volumes"/(P+"-"+v)/"_data"
        need(Path(o["Mountpoint"])==path and path.resolve()==path and path.is_dir(),"Wrong disposable volume path")
        return path

    def guard():
        isolated()
        need(set(docker("ps","-aq","--no-trunc").splitlines())==set(old)|set(ids.values()),"Inventory changed")
        need(all(fingerprint(obj("container",c))==row for c,row in old.items()),"Preserved container changed")
        n=obj("network",net)
        need(n["Id"]==net and n["Name"]==NET and n["Internal"] and n["Driver"]=="bridge"
             and n["Options"].get("com.docker.network.bridge.name")==BRIDGE
             and n["Labels"].get("ccpc.rehearsal")==P
             and set(n["Containers"])<=set(ids.values()),"Test network changed")
        need({c.get("Subnet") for c in n["IPAM"]["Config"]}=={SUBNET},"Test subnet changed")
        for v in ("sites","logs","redis"):
            path=volume_guard(v)
            need(all(not any(m.get("Name")==P+"-"+v or Path(m["Source"]).is_relative_to(path.parent)
                 or path.is_relative_to(Path(m["Source"])) for m in row[-1]) for row in old.values()),
                 "Disposable volume overlaps existing container mount")
        for name,cid in ids.items():
            o=obj("container",cid)
            expected={("redis","/data")} if name=="redis" else {("sites",BENCH+"/sites"),("logs",BENCH+"/logs")}
            need(o["Id"]==cid and o["Name"]=="/"+P+"-"+name
                 and (o["Image"]==REDIS if name=="redis" else o["Image"] in (APP,"sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"))
                 and o["Config"]["Labels"].get("ccpc.rehearsal")==P
                 and not o["HostConfig"]["Privileged"] and not o["HostConfig"].get("PortBindings")
                 and o["HostConfig"]["Memory"]==512*1024**2 and o["HostConfig"]["MemorySwap"]==512*1024**2
                 and o["HostConfig"]["NanoCpus"]==10**9 and o["HostConfig"]["PidsLimit"]==128
                 and not o["HostConfig"].get("PublishAllPorts")
                 and not o["HostConfig"].get("Devices") and not o["HostConfig"].get("CapAdd")
                 and o["HostConfig"]["RestartPolicy"]["Name"]=="no"
                 and set(o["NetworkSettings"]["Networks"])==({"none"} if name=="setup" else {NET})
                 and {(m.get("Name"),m["Destination"]) for m in o["Mounts"]}=={(P+"-"+v,d) for v,d in expected}
                 and all(m["Type"]=="volume" and m["RW"] and m["Source"]==str(root/"volumes"/m["Name"]/"_data")
                         for m in o["Mounts"]),"Test container changed")
            if name=="websocket":
                need(o["HostConfig"]["Init"] is True and o["Config"]["Cmd"]==["node",BENCH+"/apps/frappe/socketio.js"]
                     and o["Config"]["Entrypoint"]==["/usr/local/bin/entrypoint.sh"],"Wrong init launch")

    def create(name,args):
        guard()
        cid=docker(*args)
        need(len(cid)==64 and cid not in old and cid not in ids.values(),"Wrong new ID")
        ids[name]=cid
        write_private(name+".id",(cid+"\n").encode())
        guard()

    guard()
    setup=obj("container",ids["setup"])
    redis=obj("container",ids["redis"])
    need(setup["State"]["Status"]=="exited" and setup["State"]["ExitCode"]==1
         and not setup["State"]["OOMKilled"] and not setup["State"]["Error"]
         and setup["Config"]["Entrypoint"]==["/bin/bash"]
         and setup["Config"]["Cmd"][:2]==["-ec",'test ! -e sites/common_site_config.json; printf %s "$1" > sites/common_site_config.json'],
         "Wrong failed setup stage")
    need(redis["State"]["Running"] is True and set(obj("network",net)["Containers"])=={ids["redis"]}
         and docker("exec",ids["redis"],"redis-cli","PING")=="PONG","Retained Redis not ready")
    site=volume_guard("sites")
    st=site.lstat()
    need((st.st_uid,st.st_gid)==(1000,1000) and stat.S_IMODE(st.st_mode)==0o755,
         "Unexpected disposable site root")
    # No actual site configuration is allowed in this synthetic mount.
    for folder,dirs,files in os.walk(site,followlinks=False):
        need("site_config.json" not in files and "site_config.json" not in dirs,"Unexpected actual site configuration")
    config_receipt(site/"common_site_config.json")
    guard()
    write_private("resume-attempted",b"approved continuation; no replay\n")
    DIAGNOSTICS=True
    print("PASS: Retained failed setup, Redis, original DEVELOPMENT baseline and disposable mount identities",flush=True)
    replace_config(site,guard)
    print("PASS: Inherited configuration preserved privately; exact synthetic configuration installed",flush=True)
    print("BEGIN: Create only disposable init websocket",flush=True)
    create("websocket",websocket_args())
    cid=ids["websocket"]
    for cycle in range(2):
        guard()
        print("BEGIN: Websocket start cycle",cycle+1,flush=True)
        docker("start",cid)
        def listening():
            need(obj("container",cid)["State"]["Running"],"Websocket exited before readiness")
            p=subprocess.run(D+("exec",cid,BENCH+"/env/bin/python","-c",
                "import socket; s=socket.create_connection(('127.0.0.1',9000),2); s.close()"),capture_output=True,timeout=5)
            return p.returncode==0
        wait(listening,"Websocket listener")
        print("PASS: Websocket listener cycle",cycle+1,flush=True)
        guard()
        o=obj("container",cid)
        identity=process_identity(o)
        pid=identity[0]
        quiet="from pathlib import Path\nfor n in ('tcp','tcp6'):\n p=Path('/proc/net')/n\n if p.exists():\n  for line in p.read_text().splitlines()[1:]:\n   f=line.split()\n   if f[1].endswith(':2328') and f[3] not in ('0A','06'): raise SystemExit(1)"
        docker("exec",cid,BENCH+"/env/bin/python","-c",quiet)
        guard()
        need(process_identity(obj("container",cid))==identity,"Init or Node process changed")
        print("BEGIN: Websocket TERM cycle",cycle+1,flush=True)
        docker("kill","--signal=TERM",cid)
        def exited():
            state=obj("container",cid)["State"]
            if state["Running"]:
                need(state["Pid"]==pid and state["StartedAt"]==o["State"]["StartedAt"],"Unexpected restart")
                return False
            check_exit(state)
            return True
        wait(exited,"Websocket TERM")
        guard()
        print("PASS: Actual-image websocket init TERM cycle",cycle+1,"exit",obj("container",cid)["State"]["ExitCode"],flush=True)
    need(docker("exec",ids["redis"],"redis-cli","PING")=="PONG","Redis changed")
    guard()
    # Finish with no running test container; retain all objects and evidence.
    docker("kill","--signal=TERM",ids["redis"])
    def redis_exited():
        s=obj("container",ids["redis"])["State"]
        if s["Running"]:
            return False
        check_exit(s)
        return True
    wait(redis_exited,"Synthetic Redis TERM")
    guard()
    need(all(not obj("container",c)["State"]["Running"] for c in ids.values()),"Test service still running")
    write_private("PASS",b"two TERM cycles; same disposable websocket ID; all test containers stopped\n")
    print("PASS: Preserved DEVELOPMENT container identities; no RECOVERY or PRODUCTION operation. HOLD: Test objects retained",flush=True)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        print("HOLD: Preserve test objects; no retry or forced kill",flush=True)
        sys.exit(1)
