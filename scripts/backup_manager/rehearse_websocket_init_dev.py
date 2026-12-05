"""Step 8B: DEVELOPMENT-host synthetic websocket TERM proof only.
No existing data mounts, production target, published port or forced kill.
Internal test network, limited resources, no real data. Retain evidence.
Not a recurring backup adapter or a recovery-VM executor.
"""
import ipaddress
import json
import os
from pathlib import Path
import socket
import shutil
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
SCOPE = "DEVELOPMENT-DISPOSABLE-WEBSOCKET-INIT-TERM-ONLY"


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def docker(*args, timeout=60):
    p = subprocess.run(D+args, capture_output=True, timeout=timeout)
    need(p.returncode == 0, "Docker command failed: "+args[0])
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


def capacity():
    root=Path(docker("info","--format","{{.DockerRootDir}}"))
    need(root.is_absolute() and root.is_dir() and shutil.disk_usage(root).free>=2*1024**3,
         "Insufficient Docker storage")
    info=dict(l.split(":",1) for l in Path("/proc/meminfo").read_text().splitlines() if ":" in l)
    need(int(info["MemAvailable"].split()[0])>=2*1024**2,"Insufficient available host RAM")
    for route in json.loads(subprocess.check_output(["ip","-4","-j","route","show","table","all"],timeout=10)):
        dst=route.get("dst","default")
        if dst!="default":
            need(not ipaddress.ip_network(dst,strict=False).overlaps(ipaddress.ip_network(SUBNET)),
                 "Host route overlaps test subnet")
    need(not (Path("/sys/class/net")/BRIDGE).exists(),"Test bridge already exists")


def mounts(o):
    return sorted(o["Mounts"],key=lambda m:json.dumps(m,sort_keys=True))


def fingerprint(o):
    s=o["State"]
    return (o["Id"],o["Image"],s["Running"],s["Paused"],s["StartedAt"],s["Pid"],mounts(o))


def preserved():
    ids=set(docker("ps","-aq","--no-trunc").splitlines())
    result={cid:fingerprint(obj("container",cid)) for cid in ids}
    need(set(docker("ps","-aq","--no-trunc").splitlines())==ids,"Changing DEVELOPMENT inventory")
    need(all(not obj("container",cid)["Name"].startswith("/"+P+"-") for cid in ids),
         "Prior disposable container exists")
    return result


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
    need(sys.argv[1:]==[SCOPE],"Wrong disposable scope")
    isolated()
    old=preserved()
    capacity()
    need(not os.path.lexists(WORK),"Prior test exists; preserve")
    for image in (APP,REDIS):
        o=obj("image",image)
        need(o["Id"]==image and o["Architecture"]=="amd64" and o["Os"]=="linux","Wrong image")
    need(not any(n.startswith(P) for n in docker("volume","ls","-q").splitlines()),"Prior volume exists")
    for nid in docker("network","ls","-q").splitlines():
        o=obj("network",nid)
        need(o["Name"]!=NET,"Prior network exists")
        for c in o["IPAM"].get("Config") or []:
            if "Subnet" in c:
                ip=ipaddress.ip_network(c["Subnet"])
                need(ip.version!=4 or not ip.overlaps(ipaddress.ip_network(SUBNET)),"Subnet overlap")
    os.umask(0o077)
    WORK.mkdir(mode=0o700)
    ids={}
    (WORK/"before.json").write_text(json.dumps(old,sort_keys=True)+"\n")
    print("PASS: Exact DEVELOPMENT host, baseline, capacity and fresh disposable scope",flush=True)
    net=docker("network","create","--internal","--subnet",SUBNET,"--opt","com.docker.network.bridge.name="+BRIDGE,
               "--label","ccpc.rehearsal="+P,NET)
    def volume_guard(v):
        o=obj("volume",P+"-"+v)
        need(o["Name"]==P+"-"+v and o["Driver"]=="local"
             and not o.get("Options") and o["Labels"].get("ccpc.rehearsal")==P,
             "Wrong disposable volume")

    for v in ("sites","logs","redis"):
        need(docker("volume","create","--label","ccpc.rehearsal="+P,P+"-"+v)==P+"-"+v,"Volume create failed")
        volume_guard(v)

    def guard():
        isolated()
        need(set(docker("ps","-aq","--no-trunc").splitlines())==set(old)|set(ids.values()),"Inventory changed")
        need(all(fingerprint(obj("container",c))==row for c,row in old.items()),"Preserved container changed")
        n=obj("network",net)
        need(n["Name"]==NET and n["Internal"] and n["Driver"]=="bridge" and n["Labels"].get("ccpc.rehearsal")==P
             and set(n["Containers"])<=set(ids.values()),"Test network changed")
        need({c.get("Subnet") for c in n["IPAM"]["Config"]}=={SUBNET},"Test subnet changed")
        for v in ("sites","logs","redis"):
            volume_guard(v)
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
                 and all(m["Type"]=="volume" and m["RW"] for m in o["Mounts"]),"Test container changed")
            if name=="websocket":
                need(o["HostConfig"]["Init"] is True and o["Config"]["Cmd"]==["node",BENCH+"/apps/frappe/socketio.js"]
                     and o["Config"]["Entrypoint"]==["/usr/local/bin/entrypoint.sh"],"Wrong init launch")

    def create(name,args):
        guard()
        cid=docker(*args)
        need(len(cid)==64 and cid not in old and cid not in ids.values(),"Wrong new ID")
        ids[name]=cid
        (WORK/(name+".id")).write_text(cid+"\n")
        guard()

    create("redis",create_args("redis",NET)+("--network-alias","phase1-queue","--mount",
           "type=volume,src="+P+"-redis,dst=/data",REDIS))
    guard()
    docker("start",ids["redis"])
    def redis_ready():
        need(obj("container",ids["redis"])["State"]["Running"],"Synthetic Redis exited")
        p=subprocess.run(D+("exec",ids["redis"],"redis-cli","PING"),capture_output=True,timeout=5)
        return p.returncode==0 and p.stdout.strip()==b"PONG"
    wait(redis_ready,"Redis")
    common=json.dumps({"redis_queue":"redis://phase1-queue:6379","redis_socketio":"redis://phase1-queue:6379",
                       "redis_cache":"redis://phase1-queue:6379","socketio_port":9000,"pause_scheduler":1,"disable_scheduler":1})
    create("setup",create_args("setup","none")+app_mounts()+("--entrypoint","/bin/bash",APP,
           "-ec",'test ! -e sites/common_site_config.json; printf %s "$1" > sites/common_site_config.json',"bash",common))
    guard()
    docker("start","-a",ids["setup"])
    need(obj("container",ids["setup"])["State"]["ExitCode"]==0,"Synthetic config setup failed")
    create("websocket",websocket_args())
    cid=ids["websocket"]
    for cycle in range(2):
        guard()
        docker("start",cid)
        def listening():
            need(obj("container",cid)["State"]["Running"],"Websocket exited before readiness")
            p=subprocess.run(D+("exec",cid,BENCH+"/env/bin/python","-c",
                "import socket; s=socket.create_connection(('127.0.0.1',9000),2); s.close()"),capture_output=True,timeout=5)
            return p.returncode==0
        wait(listening,"Websocket listener")
        guard()
        o=obj("container",cid)
        identity=process_identity(o)
        pid=identity[0]
        quiet="from pathlib import Path\nfor n in ('tcp','tcp6'):\n p=Path('/proc/net')/n\n if p.exists():\n  for line in p.read_text().splitlines()[1:]:\n   f=line.split()\n   if f[1].endswith(':2328') and f[3] not in ('0A','06'): raise SystemExit(1)"
        docker("exec",cid,BENCH+"/env/bin/python","-c",quiet)
        guard()
        need(process_identity(obj("container",cid))==identity,"Init or Node process changed")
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
    (WORK/"PASS").write_text("two TERM cycles; same disposable websocket ID; all test containers stopped\n")
    print("PASS: Preserved DEVELOPMENT container identities; no RECOVERY or PRODUCTION operation. HOLD: Test objects retained",flush=True)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        print("HOLD: Preserve test objects; no retry or forced kill",flush=True)
        sys.exit(1)
