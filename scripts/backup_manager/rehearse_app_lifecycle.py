"""One-shot isolated application lifecycle rehearsal. Synthetic Frappe site only.
No production credentials, media, existing site, restore, external NIC or ports.
Preserve all new objects on any failure; never stop existing recovery services.
"""
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

D = ("docker", "--host", "unix:///var/run/docker.sock")
APP = "sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"
DB = "sha256:0584f8a9edf68610996bd212f9fa3c45fe4fb85f53f1569de3311a15990227b6"
REDIS = "sha256:55563f45704d59e891b6aa643014bb6b562abf21909a44b3b297502415b68e29"
P = "ccpc-lifecycle-7a06c"
NET = P + "-internal"
BRIDGE = "br-ccpclife"
SUBNET = "172.22.0.0/16"
FRONT = "172.22.0.7"
BENCH = "/home/frappe/frappe-bench"
SITE = "ccpcerp.local"
APPS = ("backend", "websocket", "frontend")
DATA = ("db", "cache", "queue")
SIGNALS = {"frontend": ("INT", 2), "websocket": ("TERM", 15), "backend": ("TERM", 15)}
PORTS = {"backend": 8000, "websocket": 9000, "frontend": 8080}
COMMANDS = {"frontend": ["nginx-entrypoint.sh"], "backend": ["start.sh"],
            "websocket": ["node", BENCH + "/apps/frappe/socketio.js"]}
ENVS = {"backend": ["GUNICORN_WORKERS=2", "GUNICORN_THREADS=4"], "websocket": [],
        "frontend": ["BACKEND=phase1-backend:8000", "SOCKETIO=phase1-websocket:9000",
                     "FRAPPE_SITE_NAME_HEADER=ccpcerp.local"]}
OLD = ("ccpc-recovery-mariadb", "ccpc-recovery-redis-cache",
       "ccpc-recovery-redis-queue", "ccpc-rollback-proof-mariadb-20261203")
WORK = Path("/var/tmp/" + P)


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def docker(*args, timeout=60):
    p = subprocess.run(D + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    need(p.returncode == 0, "Docker command failed: " + args[0])
    return p.stdout.decode().strip()


def inspect(cid):
    return json.loads(docker("inspect", cid))[0]


def fingerprint(obj):
    return [obj["Id"], obj["Image"], obj["State"]["StartedAt"],
            sorted(obj["Mounts"], key=lambda m: json.dumps(m, sort_keys=True))]


def existing():
    rows = [inspect(n) for n in OLD]
    need(all(o["State"]["Running"] and o["Name"] == "/" + n for n,o in zip(OLD,rows)),
         "Preserved recovery services changed")
    return [fingerprint(o) for o in rows]


def isolated(created=False):
    need(os.geteuid() == 0 and os.environ.get("SUDO_USER") == "ccpc-restore"
         and socket.gethostname().split(".")[0] == "ccpc-recovery"
         and Path("/sys/class/dmi/id/product_serial").read_text().strip() == "CCPC-PROD-REHEARSAL-20261202",
         "Wrong isolated guest")
    names = {x.name for x in Path("/sys/class/net").iterdir()}
    if not created:
        need(names == {"lo"}, "Unexpected initial guest interface")
    else:
        # Docker may add host-side veth devices. Admit only veths enslaved
        # to this exact new bridge, never a physical or external interface.
        links = json.loads(subprocess.check_output(("ip", "-j", "-d", "link", "show"), timeout=10))
        need({l["ifname"] for l in links} == names and {"lo", BRIDGE} <= names,
             "Unexpected guest interface inventory")
        for link in links:
            name = link["ifname"]
            if name == "lo":
                continue
            kind = link.get("linkinfo", {}).get("info_kind")
            if name == BRIDGE:
                need(kind == "bridge", "Unexpected test bridge type")
            else:
                need(kind == "veth" and (Path("/sys/class/net") / name / "master").resolve().name == BRIDGE,
                     "Unexpected external guest interface")
    need(docker("info", "--format", "{{.Name}}") == "ccpc-recovery"
         and docker("info", "--format", "{{.DockerRootDir}}") == "/var/lib/ccpc-recovery-docker",
         "Wrong local Docker daemon")


def wait(check, limit=90):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if check():
            return
        time.sleep(2)
    raise RuntimeError("Bounded readiness/exit timeout; no retry or forced kill")


def config_fingerprint(obj, name):
    c = obj["Config"]
    need(c["Cmd"] == COMMANDS[name] and c["Entrypoint"] == ["/usr/local/bin/entrypoint.sh"]
         and c["User"] == "1000:1000" and c["WorkingDir"] == BENCH, "Unexpected app launch command")
    return hashlib.sha256(json.dumps([obj["Image"], c["Cmd"], c["Entrypoint"],
                                    c["User"], c["WorkingDir"]], sort_keys=True).encode()).hexdigest()


def profile(obj, name):
    pid = obj["State"]["Pid"]
    need(type(pid) is int and pid > 1, "Invalid app PID")
    p = Path("/proc") / str(pid)
    fields = dict(l.split(":",1) for l in (p/"status").read_text().splitlines() if ":" in l)
    bit = 1 << (SIGNALS[name][1]-1)
    need(fields["NSpid"].split()[-1] == "1" and int(fields["SigCgt"],16)&bit
         and not (int(fields["SigIgn"],16)|int(fields["SigBlk"],16))&bit,
         "Selected signal is not caught and unblocked")
    exe = (p/"exe").readlink()
    argv = (p/"cmdline").read_bytes()
    ticks = int((p/"stat").read_text().rsplit(")",1)[1].split()[19])
    need(exe.is_absolute() and not str(exe).endswith(" (deleted)") and 0<len(argv)<=65536,
         "Unexpected process identity")
    result = {"config":config_fingerprint(obj,name), "exe":str(exe),
              "argv_sha256":hashlib.sha256(argv).hexdigest(), "signal":SIGNALS[name][0]}
    return (pid,obj["State"]["StartedAt"],ticks,result)


def main():
    need(sys.argv[1:] == ["DISPOSABLE-APP-LIFECYCLE-ONLY"], "Wrong rehearsal scope")
    isolated()
    baseline = existing()
    old_ids = {r[0] for r in baseline}
    need(set(docker("ps","-aq","--no-trunc").splitlines()) == old_ids, "Recovery inventory changed")
    for image in (APP,DB,REDIS):
        o = json.loads(docker("image","inspect",image))[0]
        need(o["Id"] == image and o["Architecture"] == "amd64" and o["Os"] == "linux",
             "Pinned image unavailable")
    need(not any(n.startswith(P) for n in docker("volume","ls","-q").splitlines()), "Test volume exists")
    for n in docker("network","ls","-q").splitlines():
        o=json.loads(docker("network","inspect",n))[0]
        need(o["Name"] != NET, "Test network exists")
        for c in o["IPAM"].get("Config") or []:
            if "Subnet" in c:
                ip=ipaddress.ip_network(c["Subnet"])
                need(ip.version != 4 or not ip.overlaps(ipaddress.ip_network(SUBNET)), "Subnet conflict")
    os.umask(0o077)
    WORK.mkdir(mode=0o700)
    (WORK/"existing-before.json").write_text(json.dumps(baseline,sort_keys=True))
    print("PASS: Exact offline guest, images and four preserved services; fresh test scope",flush=True)
    netid=docker("network","create","--internal","--subnet",SUBNET,"--opt",
                 "com.docker.network.bridge.name="+BRIDGE,"--label","ccpc.lifecycle="+P,NET)
    for v in ("sites","logs","db","cache","queue"):
        need(docker("volume","create","--label","ccpc.lifecycle="+P,P+"-"+v)==P+"-"+v,"Volume create failed")
    ids={}
    def create(name,image,args,cmd):
        cid=docker("create","--pull=never","--restart","no","--name",P+"-"+name,
                   "--network",NET,"--network-alias","phase1-"+name,"--label","ccpc.lifecycle="+P,
                   *args,image,*cmd)
        need(cid not in old_ids and cid not in ids.values(), "Unexpected container ID")
        ids[name]=cid
        (WORK/(name+".id")).write_text(cid+"\n")
        return cid

    def check(name,running):
        o=inspect(ids[name])
        image=APP if name in APPS or name=="setup" else DB if name=="db" else REDIS
        expected={"db":{(P+"-db","/var/lib/mysql")},"cache":{(P+"-cache","/data")},
                  "queue":{(P+"-queue","/data")}}
        mounts=expected.get(name,{(P+"-sites",BENCH+"/sites"),(P+"-logs",BENCH+"/logs")})
        need(o["Id"]==ids[name] and o["Name"]=="/"+P+"-"+name and o["Image"]==image
             and o["Config"]["Labels"].get("ccpc.lifecycle")==P and o["State"]["Running"] is running
             and set(o["NetworkSettings"]["Networks"])=={NET}
             and not o["HostConfig"].get("PortBindings") and not o["HostConfig"]["Privileged"]
             and o["HostConfig"]["RestartPolicy"]["Name"]=="no"
             and {(m.get("Name"),m["Destination"]) for m in o["Mounts"]}==mounts
             and all(m["Type"]=="volume" and m["RW"] for m in o["Mounts"]), "Unexpected disposable state: "+name)
        if name=="frontend":
            n=o["NetworkSettings"]["Networks"][NET]
            need((n.get("IPAMConfig") or {}).get("IPv4Address")==FRONT
                 and (not running or n["IPAddress"]==FRONT),"Frontend endpoint changed")
        return o

    def guard(running):
        isolated(True)
        need(existing()==baseline,"Existing recovery service changed")
        need(set(docker("ps","-aq","--no-trunc").splitlines())==old_ids|set(ids.values()),"Container inventory changed")
        n=json.loads(docker("network","inspect",netid))[0]
        need(n["Internal"] and n["Name"]==NET and n["Labels"].get("ccpc.lifecycle")==P
             and set(n["Containers"])=={ids[s] for s in running},"Unexpected test network membership")
        for name in ids:
            check(name,name in running)

    password=secrets.token_hex(24)
    create("db",DB,["--mount","type=volume,src="+P+"-db,dst=/var/lib/mysql",
                      "-e","MARIADB_ROOT_PASSWORD="+password,"-e","MARIADB_ROOT_HOST=%"],
           ["--event-scheduler=OFF","--character-set-server=utf8mb4","--collation-server=utf8mb4_unicode_ci"])
    for name in ("cache","queue"):
        create(name,REDIS,["--mount","type=volume,src="+P+"-"+name+",dst=/data"],[])
    running=set()
    for name in DATA:
        check(name,False)
        docker("start",ids[name]); running.add(name)
    guard(running)
    def db_ready():
        try:
            return docker("exec",ids["db"],"sh","-c",
                          'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb -uroot -N -e "SELECT @@event_scheduler"')=="OFF"
        except RuntimeError:
            return False
    wait(db_ready,120)
    for name in ("cache","queue"):
        need(docker("exec",ids[name],"redis-cli","PING")=="PONG","Synthetic Redis unavailable")
    mounts=["--user","1000:1000","--workdir",BENCH,
            "--mount","type=volume,src="+P+"-sites,dst="+BENCH+"/sites",
            "--mount","type=volume,src="+P+"-logs,dst="+BENCH+"/logs"]
    common={"db_host":"phase1-db","db_port":3306,"redis_cache":"redis://phase1-cache:6379",
            "redis_queue":"redis://phase1-queue:6379","redis_socketio":"redis://phase1-queue:6379",
            "socketio_port":9000,"pause_scheduler":1,"disable_scheduler":1,"maintenance_mode":0}
    setup='set -eu; test ! -e sites/ccpcerp.local; printf %s "$CCPC_COMMON" > sites/common_site_config.json; printf "frappe\\nerpnext\\nccpcerp\\n" > sites/apps.txt; bench new-site ccpcerp.local --db-name ccpc_lifecycle --db-host phase1-db --db-root-password "$CCPC_ROOT" --db-password "$CCPC_DB" --admin-password "$CCPC_ADMIN" --mariadb-user-host-login-scope=%; bench --site ccpcerp.local disable-scheduler'
    create("setup",APP,mounts+["--entrypoint","/bin/bash","-e","CCPC_COMMON="+json.dumps(common),
         "-e","CCPC_ROOT="+password,"-e","CCPC_DB="+secrets.token_hex(24),
         "-e","CCPC_ADMIN="+secrets.token_hex(24)],["-ec",setup])
    guard(running)
    with (WORK/"setup.log").open("xb") as log:
        result=subprocess.run(D+("start","-a",ids["setup"]),stdout=log,stderr=log,timeout=600)
        need(result.returncode==0,"Synthetic site setup failed; private setup.log retained")
    need(check("setup",False)["State"]["ExitCode"]==0,"Synthetic site setup failed")
    guard(running)
    data_before={s:fingerprint(check(s,True)) for s in DATA}
    print("PASS: Fresh synthetic Frappe site and isolated data services",flush=True)

    def start(name):
        guard(running)
        docker("start",ids[name]); running.add(name)
        def listening():
            check(name,True)
            p=subprocess.run(D+("exec",ids[name],BENCH+"/env/bin/python","-c",
                "import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),2); s.close()",
                str(PORTS[name])),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=6)
            return p.returncode==0
        wait(listening)
        guard(running)

    def ping():
        conn=http.client.HTTPConnection(FRONT,8080,timeout=5)
        try:
            conn.request("GET","/api/method/ping",headers={"Host":SITE})
            res=conn.getresponse()
            need(res.status==200 and json.loads(res.read(65536)).get("message")=="pong","Synthetic HTTP failed")
        finally:
            conn.close()

    for name in APPS:
        args=mounts+["--entrypoint","/usr/local/bin/entrypoint.sh"]
        if name=="frontend": args+=["--ip",FRONT]
        for e in ENVS[name]: args+=["-e",e]
        create(name,APP,args,COMMANDS[name]); start(name)
    ping()
    profiles={s:profile(check(s,True),s)[3] for s in APPS}
    (WORK/"profiles.json").write_text(json.dumps(profiles,sort_keys=True))
    print("PASS: All three exact-image app listeners and HTTP ping",flush=True)

    def stop(name):
        guard(running)
        first=profile(check(name,True),name)
        need(first[3]==profiles[name] and profile(check(name,True),name)==first,"Process profile changed")
        docker("kill","--signal="+SIGNALS[name][0],ids[name])
        def exited():
            o=inspect(ids[name])
            if o["State"]["Running"]:
                need(o["State"]["Pid"]==first[0] and o["State"]["StartedAt"]==first[1],"Unexpected restart")
                return False
            state=check(name,False)["State"]
            need(not state["OOMKilled"] and state["ExitCode"] in (0,128+SIGNALS[name][1]),"Unexpected exit; no escalation")
            return True
        wait(exited)
        running.remove(name); guard(running)
        print("PASS: bounded exit",name,flush=True)

    stop("frontend"); start("frontend"); ping()
    print("PASS: Partial-hold recovery of same frontend ID",flush=True)
    for name in reversed(APPS): stop(name)
    need(running==set(DATA),"Unexpected quiet test state")
    for name in APPS: start(name)
    ping()
    need(all(profile(check(s,True),s)[3]==profiles[s] for s in APPS),"Restarted process profile changed")
    need({s:fingerprint(check(s,True)) for s in DATA}==data_before,"Data services changed")
    guard(running)
    (WORK/"PASS").write_text(json.dumps(profiles,sort_keys=True)+"\n")
    print("PASS: Full same-ID stop/start, static endpoint, HTTP and preserved data services")
    print("REHEARSAL PROFILES:",json.dumps(profiles,sort_keys=True))
    print("HOLD: Synthetic guest objects retained; no production operation")


if __name__=="__main__":
    try: main()
    except Exception as exc:
        print("STOP: Preserve all test objects; no retry:",type(exc).__name__,
              str(exc) if isinstance(exc,RuntimeError) else "",flush=True)
        raise SystemExit(1)
