"""One-shot continuation for existing offline 7A-06J disposable guest.
Operator approved websocket-only forced exit; never use in production."""
import base64
import gzip
import hashlib
from pathlib import Path

root=Path("/home/ccpc-restore/.ccpc-lifecycle-7a06c-transfer")
data=gzip.decompress(base64.b64decode(
    b"".join((root/f"{i:03d}").read_bytes() for i in range(15)),validate=True))
if hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()!="65ef098fc5130cc72c657ad8d1dc04e52c6e4b5d":
    raise SystemExit("STOP: Source mismatch")
__name__="ccpc_finish_helpers"
exec(compile(data,"verified.py","exec"),globals())
isolated(True)
os.umask(0o077)
need((WORK/"finish-7a06j.log").read_text().splitlines()==[
    "PASS: Isolated target, synthetic DB and no active websocket clients",
    "STOP: RuntimeError: Selected signal is not caught and unblocked"],
    "Unexpected prior attempt; no retry")
log=(WORK/"finish-7a06j-corrected.log").open("x")

def report(s):
    log.write(s+"\n")
    log.flush()
    os.fsync(log.fileno())
    print(s,flush=True)

def finish():
    baseline=json.loads((WORK/"existing-before.json").read_text())
    saved=json.loads((WORK/"profiles.json").read_text())
    ids={n:(WORK/(n+".id")).read_text().strip() for n in APPS+DATA+("setup",)}
    running=set(DATA)|{"backend","websocket"}
    before={n:fingerprint(inspect(ids[n])) for n in DATA+("setup",)}

    def identity(n):
        o=inspect(ids[n])
        pid=o["State"]["Pid"]
        need(o["State"]["Running"] and type(pid) is int and pid>1,"Invalid PID")
        p=Path("/proc")/str(pid)
        fields=dict(l.split(":",1) for l in (p/"status").read_text().splitlines() if ":" in l)
        need(fields["NSpid"].split()[-1]=="1","Not PID1")
        exe=(p/"exe").readlink()
        argv=(p/"cmdline").read_bytes()
        need(exe.is_absolute() and not str(exe).endswith(" (deleted)") and 0<len(argv)<=65536,"Invalid identity")
        ticks=int((p/"stat").read_text().rsplit(")",1)[1].split()[19])
        actual={"config":config_fingerprint(o,n),"exe":str(exe),
                "argv_sha256":hashlib.sha256(argv).hexdigest()}
        need(actual=={k:saved[n][k] for k in actual},"Runtime identity changed: "+n)
        return pid,o["State"]["StartedAt"],ticks

    def guard():
        isolated(True)
        need(existing()==baseline,"Recovery baseline changed")
        need(set(docker("ps","-aq","--no-trunc").splitlines())==set(ids.values())|{r[0] for r in baseline},"Inventory changed")
        net=json.loads(docker("network","inspect",NET))[0]
        need(net["Internal"] and net["Labels"].get("ccpc.lifecycle")==P
             and set(net["Containers"])=={ids[n] for n in running},"Network changed")
        for n,cid in ids.items():
            o=inspect(cid)
            image=APP if n in APPS+("setup",) else DB if n=="db" else REDIS
            mounts={"db":{(P+"-db","/var/lib/mysql")},
                    "cache":{(P+"-cache","/data")},"queue":{(P+"-queue","/data")}}.get(n,
                    {(P+"-sites",BENCH+"/sites"),(P+"-logs",BENCH+"/logs")})
            need(o["Id"]==cid and o["Name"]=="/"+P+"-"+n and o["Image"]==image
                 and o["Config"]["Labels"].get("ccpc.lifecycle")==P
                 and o["State"]["Running"]==(n in running)
                 and set(o["NetworkSettings"]["Networks"])=={NET}
                 and not o["HostConfig"].get("PortBindings") and not o["HostConfig"]["Privileged"]
                 and o["HostConfig"]["RestartPolicy"]["Name"]=="no"
                 and {(m.get("Name"),m["Destination"]) for m in o["Mounts"]}==mounts
                 and all(m["Type"]=="volume" and m["RW"] for m in o["Mounts"]),"Target changed: "+n)
            if n in APPS:
                need(config_fingerprint(o,n)==saved[n]["config"],"Config changed: "+n)
            if n=="frontend" and n in running:
                need(o["NetworkSettings"]["Networks"][NET]["IPAddress"]==FRONT,"Frontend IP changed")
        need(all(fingerprint(inspect(ids[n]))==before[n] for n in before),"Data identity changed")

    def sql(q):
        return docker("exec",ids["db"],"sh","-c",
            'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb -uroot -N -D ccpc_lifecycle -e "$1"',"sh",q)

    def counts():
        rows=sql("SELECT @@event_scheduler;"
            "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='ccpc_lifecycle' "
            "AND TABLE_NAME IN ('tabStock Entry','tabGL Entry','tabSales Invoice','tabPurchase Invoice');"
            "SELECT COUNT(*) FROM tabDocType;SELECT COUNT(*) FROM tabUser;").splitlines()
        need(len(rows)==4 and rows[:2]==["OFF","0"],"Wrong synthetic DB")
        return rows

    def stop(n,signal,accepted):
        guard()
        first=identity(n)
        if n=="backend":
            need(profile(inspect(ids[n]),n)[3]==saved[n],"Backend TERM profile changed")
        need(identity(n)==first,"Process changed")
        report("BEGIN: "+n+" "+signal)
        docker("kill","--signal="+signal,ids[n])
        def exited():
            s=inspect(ids[n])["State"]
            if s["Running"]:
                need((s["Pid"],s["StartedAt"])==first[:2],"Unexpected restart")
                return False
            need(s["ExitCode"] in accepted and not s["OOMKilled"],"Unexpected exit: "+n)
            return True
        wait(exited)
        running.remove(n)
        guard()
        report("PASS: "+n+" exit "+str(inspect(ids[n])["State"]["ExitCode"]))

    guard()
    state=inspect(ids["frontend"])["State"]
    need(state["ExitCode"]==0 and not state["OOMKilled"],"Frontend not cleanly stopped")
    initial=counts()
    identity("websocket")
    need(profile(inspect(ids["backend"]),"backend")[3]==saved["backend"],"Backend TERM preflight failed")
    probe="""from pathlib import Path
for n in ('tcp','tcp6'):
    p=Path('/proc/net')/n
    if p.exists():
        for l in p.read_text().splitlines()[1:]:
            f=l.split()
            if f[1].endswith(':2328') and f[3] not in ('0A','06'):
                raise SystemExit(1)
"""
    docker("exec",ids["websocket"],BENCH+"/env/bin/python","-c",probe)
    report("PASS: Exact isolated target, backend TERM preflight, no websocket clients")
    stop("websocket","KILL",(137,))
    stop("backend","TERM",(0,143))
    need(running==set(DATA),"Applications not quiet")
    need(sql("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND<>'Daemon';")=="0","DB connections remain")
    need(counts()==initial,"Synthetic metadata changed")
    report("PASS: DB quiet and metadata unchanged")
    for n in APPS:
        guard()
        report("BEGIN: Start "+n)
        docker("start",ids[n])
        running.add(n)
        def listening():
            return subprocess.run(D+("exec",ids[n],BENCH+"/env/bin/python","-c",
                "import socket,sys; socket.create_connection(('127.0.0.1',int(sys.argv[1])),2).close()",
                str(PORTS[n])),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=6).returncode==0
        wait(listening)
        guard()
        identity(n)
        report("PASS: Same-ID restart "+n)
    c=http.client.HTTPConnection(FRONT,8080,timeout=5)
    try:
        c.request("GET","/api/method/ping",headers={"Host":SITE})
        r=c.getresponse()
        need(r.status==200 and json.loads(r.read(65536)).get("message")=="pong","HTTP failed")
    finally:
        c.close()
    guard()
    need(counts()==initial,"Metadata changed")
    report("PASS: HTTP, metadata and recovery/data identities")
    report("PASS: COMPLETE ISOLATED APPLICATION LIFECYCLE; NO PRODUCTION OPERATION")

try:
    finish()
except Exception as e:
    report("STOP: "+type(e).__name__+(": "+str(e) if isinstance(e,RuntimeError) else ""))
    raise SystemExit(1)
finally:
    log.close()
