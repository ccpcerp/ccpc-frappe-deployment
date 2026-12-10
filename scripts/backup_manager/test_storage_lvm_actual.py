"""Hosted-only real LVM test using a newly allocated private loop file.

No existing VG/PV selection, host disks, production configuration or data.
Only the unique fixture VG may be removed. No force removal of a device.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import uuid
from storage_identity import verify_lvm_device, verify_linear_lv
from boot_evidence import verify_boot_mount
from sites_storage_review import dev


def run(*args):
    p = subprocess.run(args, capture_output=True, text=True, timeout=40,
                       env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
    if p.returncode:
        raise RuntimeError("Fixture command failed: "+args[0]+": "+p.stderr[-1500:])
    return p.stdout.strip()


def reject(fn):
    try:
        fn()
    except (RuntimeError, OSError):
        return
    raise AssertionError("Wrong fixture identity accepted")


from contextlib import contextmanager

@contextmanager
def fixture_network():
    from test_boot_topology_actual import call,one,unused_fixture_subnet
    stem="ccpc-held-review-"+uuid.uuid4().hex
    subnet=unused_fixture_subnet()
    net=call("network","create","--driver","bridge","--internal","--subnet",str(subnet),
             "--label","ccpc.fixture="+stem,stem)
    def exact():
        o=one("network","inspect",net)
        assert o["Id"]==net and o["Name"]==stem and o["Internal"] is True
        assert o["Labels"]["ccpc.fixture"]==stem and o["Driver"]=="bridge"
        assert [x["Subnet"] for x in o["IPAM"]["Config"] if ":" not in x["Subnet"]]==[str(subnet)]
        return o
    try:
        exact()
        print("PASS: Explicit isolated nonoverlapping fixture subnet",flush=True)
        yield stem,net
    finally:
        assert not exact()["Containers"],"Unexpected remaining network members"
        call("network","rm",net)


def verify_fixture_dns(call,base,cid,inspect):
    def listeners():
        found=[]
        for table in ("tcp","tcp6"):
            raw=call(*base,"exec",cid,"cat","/proc/net/"+table).stdout.decode()
            for line in raw.splitlines()[1:]:
                row=line.split()
                if row[3]=="0A":
                    found.append((table,row[1],row[9]))
        return sorted(found)
    def socket_fds(pid):
        result=set()
        for fd in Path("/proc",str(pid),"fd").iterdir():
            try:
                target=os.readlink(fd)
            except FileNotFoundError:
                continue
            if re.fullmatch(r"socket:\[\d+\]",target):
                result.add(target)
        return result
    db=inspect()["State"]["Pid"]
    assert db>1 and Path("/proc",str(db),"comm").read_text().strip()=="mariadbd"
    seen=listeners()
    if not seen:
        assert listeners()==seen and inspect()["State"]["Pid"]==db
        return
    resolver=call(*base,"exec",cid,"cat","/etc/resolv.conf").stdout.decode()
    names=[line.split()[1] for line in resolver.splitlines() if line.startswith("nameserver ")]
    assert names==["127.0.0.11"],"Unexpected fixture DNS resolver"
    assert len(seen)==1,"Unexpected DB namespace TCP listeners: "+repr(seen)
    family,address,inode=seen[0]
    assert family=="tcp" and re.fullmatch(r"0B00007F:[0-9A-Fa-f]{4}",address),repr(seen)
    assert int(address.split(":")[1],16) not in (0,3306,33060) and int(inode)>0,repr(seen)
    daemon=int(run("systemctl","show","docker.service","-p","MainPID","--value"))
    assert daemon>1 and daemon!=db
    assert Path("/proc",str(daemon),"comm").read_text().strip()=="dockerd"
    sock="socket:["+inode+"]"
    daemon_epoch=Path("/proc",str(daemon),"stat").read_text().split(") ",1)[1].split()[19]
    assert sock in socket_fds(daemon),"DNS listener not owned by exact dockerd: "+repr(seen)
    assert sock not in socket_fds(db),"Database owns unexpected TCP listener"
    assert listeners()==seen and inspect()["State"]["Pid"]==db
    assert int(run("systemctl","show","docker.service","-p","MainPID","--value"))==daemon
    assert Path("/proc",str(daemon),"stat").read_text().split(") ",1)[1].split()[19]==daemon_epoch
    assert sock in socket_fds(daemon) and sock not in socket_fds(db)
    print("PASS: Only exact dockerd-owned embedded DNS TCP socket; no database TCP listener",flush=True)


@contextmanager
def fixture_db(after_release,network):
    """One exact new isolated MariaDB container, never a live DB selector."""
    from fixture_db_ready import await_fixture
    from test_db_write_barrier_actual import call
    from db_write_barrier import GlobalReadLock
    from boot_identity import digest,profile
    from boot_evidence import kernel_boot_id
    from barrier_release import verify_db_release
    base=("/usr/bin/docker","--host","unix:///run/docker.sock")
    stem,net=network
    name=stem+"-db"
    label="ccpc.fixture="+stem
    # Same private bridge as the disposable application roles, but the
    # database must remain Unix-socket-only, including during initialization.
    cid=call(*base,"create","--name",name,"--label",label,"--network",net,
             "--restart=no","--tmpfs","/var/lib/mysql",
             "-e","MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1","mariadb:11.8","--skip-networking",
             timeout=120).stdout.decode().strip()
    assert re.fullmatch("[0-9a-f]{64}",cid)
    def inspect():
        o=json.loads(call(*base,"inspect",cid).stdout)[0]
        assert o["Id"]==cid and o["Name"]=="/"+name
        assert o["Config"]["Labels"]["ccpc.fixture"]==stem
        assert o["HostConfig"]["NetworkMode"] in (net,stem) and not o["HostConfig"].get("PortBindings")
        assert set(o["NetworkSettings"]["Networks"])=={stem}
        assert o["Config"]["Cmd"]==["--skip-networking"]
        # Docker may omit tmpfs from Mounts before startup (and from
        # the volume inventory generally). Authenticate the requested
        # configuration here, then prove the kernel mount after startup.
        hc=o["HostConfig"]
        assert set(hc.get("Tmpfs") or {})=={"/var/lib/mysql"}
        assert not hc.get("Binds") and not hc.get("Mounts")
        assert all(m["Type"]=="tmpfs" and m["Destination"]=="/var/lib/mysql"
                   for m in o["Mounts"])
        return o
    try:
        inspect()
        call(*base,"start",cid)
        client=base+("exec","-i",cid,"mariadb","--protocol=socket","-uroot",
                     "--skip-reconnect","--batch","--skip-column-names","--unbuffered")
        def sql(statement,check=True):
            return call(*client,"-e",statement,check=check,timeout=15)
        await_fixture(call,base,cid,sql)
        inspect()
        assert sql("SELECT @@skip_networking").stdout.strip()==b"1"
        # Embedded DNS is not a database listener, but must be authenticated.
        verify_fixture_dns(call,base,cid,inspect)
        print("PASS: Actual socket-only disposable database on enrolled internal bridge",flush=True)
        mountinfo=call(*base,"exec",cid,"cat","/proc/1/mountinfo").stdout.decode()
        rows=[line.split() for line in mountinfo.splitlines()]
        exact=[row for row in rows if row[4]=="/var/lib/mysql"]
        assert len(exact)==1
        row=exact[0]
        sep=row.index("-")
        assert row[3]=="/" and row[sep+1]=="tmpfs"
        assert "rw" in row[5].split(",") and "rw" in row[sep+3].split(",")
        assert not any(r[4].startswith("/var/lib/mysql/") for r in rows)
        print("PASS: Exact disposable DB configuration and actual writable tmpfs mount",flush=True)
        sql("CREATE DATABASE ccpc_fixture; CREATE TABLE ccpc_fixture.proof (id INT PRIMARY KEY); INSERT INTO ccpc_fixture.proof VALUES(1)")
        with GlobalReadLock(client) as lock:
            o=inspect()
            state=o["State"]
            db=dict(schema=1,container=cid,profile=profile(o,cid,True),
                    boot_id=kernel_boot_id(),pid=state["Pid"],started_at=state["StartedAt"],
                    connection_id=lock.connection_id)
            pin=digest(db)
            def held():
                lock.check()
                try:
                    verify_db_release(db,pin,quiet=True)
                except RuntimeError as e:
                    assert str(e)=="Exact DB lock session still present",str(e)
                else:
                    raise AssertionError("Live DB barrier accepted as released")
                blocked=sql("SET SESSION lock_wait_timeout=1; INSERT INTO ccpc_fixture.proof VALUES(2)",False)
                assert blocked.returncode!=0 and b"ERROR 1205" in blocked.stderr
                lock.check()
            yield held
        result=verify_db_release(db,pin,quiet=True)
        assert result["specific_session_absent"] and result["strict_quiet_observed"]
        assert result["all_barriers_clear"] is False and result["authorized"] is False
        assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"1"
        sql("INSERT INTO ccpc_fixture.proof VALUES(2)")
        assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"2"
        assert verify_db_release(db,pin,quiet=True)==result
        print("PASS: Actual same-epoch DB release, strict quiet, restored synthetic writing and no authority",flush=True)
        after_release(db,client)
    finally:
        # Remove only the exact verified disposable container; no prune.
        inspect()
        call(*base,"rm","-f","-v",cid)


@contextmanager
def fixture_ingress(root,network,db):
    """Actual isolated HTTP upstream and exact socket-proxyd units.
    The responder and gate policy are synthetic, not real ERPNext admission.
    No published ports, host-network container or existing target selection.
    """
    import hashlib
    from admission_review import admission_dependencies
    from test_admission_actual import closed,wait
    from test_caddy_route_actual import free_port,cert
    from test_frontend_health_actual import RESPONDER,stop_health
    from frontend_health import ping,route
    from test_boot_topology_actual import call,one
    from public_route import unit_properties,GATE_V2,SOCKET_V2,SERVICE
    import ipaddress
    from hold_resume import APPS,DATA
    stem,net=network
    tag="ccpc.fixture="+stem
    g,s,a=stem+"-gate.service",stem+".socket",stem+".service"
    dep=admission_dependencies(g,s)
    private=root/"ingress"
    private.mkdir(mode=0o700)
    script=Path(__file__).with_name("test_admission_actual.py").resolve()
    assert not any(c.isspace() for c in str(script)+str(private))
    responder=None
    ids={"db":db["container"]}
    created=[]
    def exact(n):
        cid=ids[n]
        o=one("inspect",cid)
        assert o["Id"]==cid and o["Config"]["Labels"]["ccpc.fixture"]==stem
        assert o["Name"]=="/"+stem+"-"+n
        assert not o["HostConfig"].get("PortBindings")
        assert o["HostConfig"]["NetworkMode"] in (stem,net)
        return o
    def stop_app(n):
        assert n in APPS
        o=exact(n)
        assert o["State"]["Running"]
        def term_ready():
            status=call("exec",ids[n],"cat","/proc/1/status")
            masks={line.split()[0]:int(line.split()[1],16)
                   for line in status.splitlines()
                   if line.startswith(("SigCgt:","SigBlk:"))}
            return bool(masks["SigCgt:"] & (1<<14)) and not bool(masks["SigBlk:"] & (1<<14))
        wait(term_ready)
        call("kill","--signal=TERM",ids[n])
        wait(lambda:not exact(n)["State"]["Running"])
        assert exact(n)["State"]["ExitCode"]==0
    def hold_apps():
        nonlocal responder
        stop_health(responder)
        responder=None
        for n in APPS:
            stop_app(n)
    try:
        network_object=one("network","inspect",net)
        assert network_object["Id"]==net and network_object["Internal"] is True
        assert network_object["Labels"]["ccpc.fixture"]==stem
        assert set(network_object["Containers"])=={ids["db"]}
        exact("db")
        subnet=next(ipaddress.ip_network(x["Subnet"]) for x in network_object["IPAM"]["Config"] if ":" not in x["Subnet"])
        static=str(subnet.broadcast_address-2)
        assert all(m["IPv4Address"].split("/")[0]!=static for m in network_object["Containers"].values())
        for n in ("frontend",)+tuple(n for n in DATA+APPS if n not in ("db","frontend")):
            args=["create","--name",stem+"-"+n,"--label",tag,"--network",net,
                  "--restart=no","--tmpfs","/var/lib/mysql","--entrypoint","/bin/sh"]
            if n=="frontend":
                args+=["--ip",static]
            ids[n]=call(*args,"mariadb:11.8","-c","trap 'exit 0' TERM; while :; do sleep 1 & wait $!; done")
            exact(n)
            call("start",ids[n])
        o=exact("frontend")
        assert o["State"]["Running"] and set(o["NetworkSettings"]["Networks"])=={stem}
        address=o["NetworkSettings"]["Networks"][stem]["IPAddress"]
        assert address==static
        bridge,source=route(address)
        health=dict(schema=1,frontend=ids["frontend"],network=stem,address=address,
                    source=source,bridge=bridge,port=8080,host="ccpcerp.local")
        responder=subprocess.Popen(("/usr/bin/nsenter","--target",str(o["State"]["Pid"]),
                                    "--net","/usr/bin/python3","-B","-c",RESPONDER,address))
        def ready():
            assert responder.poll() is None
            try:
                return ping(address,8080,"ccpcerp.local",source)
            except (OSError,RuntimeError):
                return False
        wait(ready)
        port=free_port()
        listener="127.0.0.1:"+str(port)
        upstream=address+":8080"
        contents={
            g:"[Service]\nType=notify\nNotifyAccess=main\nRestart=no\nWatchdogSec=30s\nTimeoutStartSec=8\nExecStart=/usr/bin/python3 -B "+str(script)+" gate "+str(private)+" heartbeat\n",
            s:dep["socket"]+"[Socket]\nListenStream="+listener+"\nAccept=no\nService="+a+"\n",
            a:dep["service"]+"[Service]\nExecStart=/usr/lib/systemd/systemd-socket-proxyd "+upstream+"\nRestart=no\n",
        }
        for name,content in contents.items():
            path=Path("/run/systemd/system")/name
            with path.open("x") as out:
                out.write(content)
            created.append(path)
        run("systemctl","daemon-reload")
        props={u:unit_properties(u,k) for u,k in ((g,GATE_V2),(s,SOCKET_V2),(a,SERVICE))}
        public_port=free_port()
        assert public_port!=port
        _,ca=cert(private,"initial","erp.example.test")
        files={str(path):hashlib.sha256(path.read_bytes()).hexdigest() for path in created+[ca]}
        public=dict(schema=2,host="erp.example.test",address="127.0.0.1",port=public_port,
                    ca=str(ca),files=files,gate=g,socket=s,service=a,properties=props,
                    upstream=upstream,listen=listener,watchdog_seconds=30)
        run("systemctl","start",s)
        assert ping("127.0.0.1",port,"ccpcerp.local","127.0.0.1")
        run("systemctl","stop",s,a)
        wait(lambda:closed(port))
        yield public,port,ids,health,hold_apps,stop_app
    finally:
        if len(created)==3:
            run("systemctl","stop",s,a,g)
        for path in created:
            path.unlink()
        if created:
            run("systemctl","daemon-reload")
        if responder is not None:
            stop_health(responder)
        for n in tuple(ids):
            if n!="db":
                exact(n)
                call("rm","-f","-v",ids[n])


@contextmanager
def fixture_caddy(root,public):
    """Exact disposable Caddy in a dedicated leaf, sharing the private LVM
    mount namespace. No unrelated host process is enrolled as a writer.
    """
    import hashlib
    import shutil
    import time
    from test_caddy_route_actual import cert,free_port
    from test_caddy_route import fixture
    from caddy_route import loaded
    from caddy_listener import observe
    from boot_identity import digest
    from boot_evidence import kernel_boot_id
    from public_route import PublicRoute
    from cgroup_writers import observe_leaf
    private=root/"held-caddy"
    private.mkdir(mode=0o700)
    binary=Path(os.environ["CCPC_CADDY_BIN"])
    assert binary.is_absolute() and binary.is_file()
    local=private/"caddy-bin"
    shutil.copyfile(binary,local)
    local.chmod(0o755)
    key,pem=cert(private,"trusted",public["host"])
    public=dict(public,ca=str(pem),files={**public["files"],str(pem):hashlib.sha256(pem.read_bytes()).hexdigest()})
    public_pin=digest(public)
    route=PublicRoute(public,public_pin)
    scope=fixture(public)
    admin=free_port()
    assert admin!=public["port"] and admin!=int(public["listen"].rsplit(":",1)[1])
    scope.update(admin_port=admin,cert=str(pem),key=str(key))
    cfg=scope["config"]
    cfg["admin"]["listen"]="127.0.0.1:"+str(admin)
    cfg["apps"]["tls"]["certificates"]["load_files"]=[{"certificate":str(pem),"key":str(key)}]
    cfgpath=private/"config.json"
    cfgpath.write_text(json.dumps(cfg))
    unit="ccpc-held-caddy-"+uuid.uuid4().hex+".service"
    try:
        run("systemd-run","--unit="+unit,"--property=Type=exec",
            "--property=Restart=no","--property=RuntimeMaxSec=150",
            "/usr/bin/nsenter","--mount=/proc/"+str(os.getpid())+"/ns/mnt","--",
            "/usr/bin/env","-i","PATH=/usr/bin:/bin","HOME="+str(private),
            "XDG_DATA_HOME="+str(private/"data"),"XDG_CONFIG_HOME="+str(private/"config"),
            "GOMAXPROCS=2",str(local),"run","--config",str(cfgpath))
        end=time.monotonic()+10
        while True:
            pid=int(run("systemctl","show",unit,"-p","MainPID","--value"))
            if pid>1:
                try:
                    if digest(loaded(admin))==digest(cfg):
                        break
                except (RuntimeError,OSError):
                    pass
            assert time.monotonic()<end,"Held Caddy readiness timeout"
            time.sleep(.1)
        evidence=observe(pid,sorted((admin,public["port"])),str(local),str(pem),str(key))
        custody=dict(schema=1,boot=kernel_boot_id(),route=digest(scope),evidence=evidence)
        group=run("systemctl","show",unit,"-p","ControlGroup","--value")
        leaf=observe_leaf(group)
        assert leaf["processes"]==[evidence["process"]]
        yield public,scope,custody,route,leaf
    finally:
        run("systemctl","stop",unit)


def exercise_review(root,storage,identity,db,client,fs,writers,network):
    from filesystem_release import observe
    from boot_identity import digest
    from cgroup_writers import verify_group_writers
    with fixture_ingress(root,network,db) as (public,port,ids,health,hold_apps,stop_app):
        with fixture_caddy(root,public) as caddy:
            public,scope,custody,route,leaf=caddy
            caddy_identity=custody["evidence"]["process"]
            identities=sorted([v["process"] for v in fs["views"]]+[caddy_identity])
            combined=observe(fs["root"],fs["protected"],"ext4",identities,"rw")
            groups=sorted(writers["groups"]+[leaf],key=lambda g:g["path"])
            combined_writers=dict(writers,filesystem=digest(combined),groups=groups)
            # Enrollment is fixture-specific and scoped; do not add host daemon
            # or broader cgroups to make the inventory pass.
            assert verify_group_writers(combined_writers,digest(combined_writers),combined,digest(combined))["enrolled_leaf_membership_verified"]
            exercise_held_review(root,storage,identity,db,client,combined,combined_writers,
                                 (public["socket"],public["service"],port),caddy,
                                 ids,health,hold_apps,stop_app)


def exercise_held_review(root,storage,identity,db,client,fs,writers,ingress,caddy,
                         ids,health,hold_apps,stop_app):
    """Actual review factory/providers; synthetic application roles, fixture
    daemon role and historical phases. Not production or full ERPNext proof.
    """
    from boot_identity import digest,data_epoch
    from runtime_binding import make_enrollment,enroll
    from runtime_inspector import inspect_containers,inspect_topology,daemon_observation
    from boot_topology import evidence
    from maintenance_admission import worker_receipt
    from boot_history import BOOT
    from test_legacy_history import LegacyTests
    from test_boot_topology_actual import call
    from frontend_health import FrontendHealth
    from deployment_preflight import build_binding
    from boot_identity import verify_permanent
    from boot_evidence import private,kernel_boot_id,read_markers,intent
    from boot_history import DAILY_HEAD,pair
    from hold_resume import Journal,exclusive_lock,APPS,DATA
    from recurring_capture import write_private
    from capture_local import encode,syncdir
    from storage_identity import StorageGuard
    from maintenance_release_review import review
    from db_write_barrier import GlobalReadLock
    review_root=root/"review-fixture"
    review_root.mkdir(mode=0o700)
    lock=review_root/"lock"
    lock.touch(mode=0o600)
    daily=review_root/"daily"
    daily.mkdir(mode=0o700)
    boots=review_root/"boots"
    boots.mkdir(mode=0o700)
    boot=kernel_boot_id()
    objects=inspect_containers(ids)
    running={n:True for n in ids}
    mounts={n:{} for n in ids}
    network,volumes=inspect_topology(health["network"],mounts)
    topology=evidence(ids,objects,running,network,volumes,health["network"],mounts)
    # The real fixture writer is a private-namespace systemd process,
    # not dockerd. Never enroll the runner's unrelated host daemon.
    leaf=next(g for g in writers["groups"] if identity in g["processes"])
    entry,actual=daemon_observation(Path(leaf["path"]).name)
    assert list(actual)==identity
    daemons=dict(schema=1,roles={"fixture":entry})
    legacy=LegacyTests("test_complete_history")
    legacy.setUp()
    try:
        exercise_bound_review(review_root,lock,daily,boots,boot,ids,objects,running,mounts,
                              topology,daemons,legacy,storage,identity,db,client,fs,writers,
                              ingress,caddy,health,hold_apps,stop_app)
    finally:
        legacy.doCleanups()


def exercise_bound_review(review_root,lock,daily,boots,boot,ids,objects,running,mounts,
                          topology,daemons,legacy,storage,identity,db,client,fs,writers,
                          ingress,caddy,health,hold_apps,stop_app):
    from boot_identity import digest,data_epoch
    from boot_evidence import private,read_markers,intent
    from runtime_binding import make_enrollment,enroll
    from runtime_inspector import inspect_containers
    from maintenance_admission import worker_receipt
    from boot_history import BOOT,DAILY_HEAD,pair
    from hold_resume import Journal,exclusive_lock,APPS,DATA
    from recurring_capture import write_private
    from capture_local import encode,syncdir
    from maintenance_release_review import review
    from db_write_barrier import GlobalReadLock
    from deployment_preflight import build_binding
    from frontend_health import FrontendHealth
    from test_boot_topology_actual import call
    public,caddy_scope,custody,route,_=caddy
    # Real private installation journal and completion receipts. This is
    # seeded historical fixture evidence, not an actual migration or NAS run.
    from installation_history import initialize,advance,restore_public,local_public_receipts,public_path
    from sites_storage_review import INSTALL_PHASES
    installation_journal=review_root/"installation"
    plan={"sites":storage["sites"]}
    history=dict(schema=1,journal=str(installation_journal),lock=str(lock),
                 plan=digest(plan),attempt="a"*64)
    hp=digest(history)
    anchor=initialize(history,hp)
    for phase in INSTALL_PHASES[1:5]:
        anchor=advance(history,hp,anchor,phase)
    fixture_remote=dict(anchor)
    def acknowledge(value):
        fixture_remote.clear()
        fixture_remote.update(value)
        return dict(fixture_remote)
    authorization=dict(schema=1,history=hp,latest=anchor,attempt="b"*64,route="c"*64)
    completed=restore_public(history,hp,authorization,digest(authorization),
        read_anchor=lambda:dict(fixture_remote),acknowledge=acknowledge,
        verify_held=lambda:None,open_ingress=lambda:None,
        verify_public=lambda:None,hold_on_failure=lambda:None)["anchor"]
    installation=dict(schema=1,history=history,history_pin=hp,plan=plan,
                      storage=digest(storage),anchor=completed,
                      completion=digest(local_public_receipts(installation_journal,hp,"complete")))
    rs=dict(schema=6,installation=digest(installation),ids=ids,storage=digest(storage),topology=topology,
            network_name=health["network"],volume_mounts=mounts,legacy=legacy.pin,
            daemons=digest(daemons),health=digest(health),public_route=digest(public))
    record=make_enrollment(ids,objects,running,digest(rs))
    assert record["profiles"]["db"]==db["profile"]
    epoch_record=data_epoch(ids,record["profiles"],objects,running,boot)
    epoch=digest(epoch_record)
    enrolled=digest(record)
    enroll(review_root,lock,record,enrolled,"ENROLL-REVIEWED-PERMANENT-IDENTITY")
    bd=boots/("boot-"+boot)
    bj=Journal(bd)
    write_private(bd/"intent.json",encode(dict(schema=2,enrollment=enrolled,boot_id=boot,ids=ids,
                  installation=digest(installation),completion=installation["completion"])))
    write_private(bd/"runtime-epoch.json",encode(epoch_record))
    write_private(bd/"admission-worker.json",encode(worker_receipt(epoch)))
    write_private(bd/"daemon-epoch.json",encode({"fixture":identity}))
    for phase in BOOT:
        bj.mark(phase)
    syncdir(bd)
    slot="2026-12-06"
    directory=daily/("daily-"+slot)
    journal=Journal(directory)
    record_intent=dict(schema=2,target=enrolled,slot=slot,ids=ids,
                       mode="recurring-review",epoch=epoch)
    write_private(directory/"intent.json",encode(record_intent))
    (directory/"candidate-quarantine").mkdir(mode=0o700)
    # The historical phase prefix is seeded test evidence, not a claim
    # that the synthetic app/ingress actions occurred.
    phases=DAILY_HEAD+("CAPTURE_REJECTED",)+pair("RELEASE",("files","db"))
    for phase in phases:
        journal.mark(phase)
    syncdir(directory)
    from test_admission_actual import closed,wait
    from public_route import tls_ping
    from caddy_route import loaded
    import copy
    import http.client
    socket_unit,service_unit,port=ingress
    public,caddy_scope,custody,route,_=caddy
    config=dict(schema=3,installation=installation,root=str(review_root),lock=str(lock),enrollment=enrolled,
                storage=storage,public=public,caddy=caddy_scope,caddy_listener=custody,
                runtime=rs,health=health,daemons=daemons,legacy=legacy.scope)
    ca=route.configuration()
    def public_ping():
        return tls_ping(public["host"],public["address"],public["port"],ca)
    def reload_fixture(config):
        # Exact isolated admin endpoint only; never a live Caddy service.
        con=http.client.HTTPConnection("127.0.0.1",caddy_scope["admin_port"],timeout=4)
        try:
            con.request("POST","/load",json.dumps(config),{"Content-Type":"application/json"})
            response=con.getresponse()
            assert response.status==200
            response.read()
        finally:
            con.close()
    cp=digest(config)
    scope=dict(schema=1,configuration=cp,slot=slot,journal=list(private(directory)),
               phases=list(phases),database=db,filesystem=fs,writers=writers)
    pin=digest(scope)
    binding=build_binding(config,cp)
    assert binding.record()==record
    assert binding.history(record)=={boot:epoch_record}
    assert binding.check_boot_epoch(bd,ids,boot,require_all=True)==epoch
    assert FrontendHealth(health,digest(health))(ids)
    run("systemctl","start",socket_unit)
    assert public_ping()
    run("systemctl","stop",socket_unit,service_unit)
    wait(lambda:closed(port))
    hold_apps()
    assert binding.check_boot_epoch(bd,ids,boot)==epoch
    assert binding.snapshot(record)[1]=={n:n in DATA for n in ids}
    print("PASS: Actual six-container enrolled identity/topology/data epoch, private HTTP/TLS, then application-only hold",flush=True)
    def snapshot():
        return {p.name:(p.stat().st_ino,p.read_bytes()) for p in directory.iterdir() if p.is_file()}
    before=snapshot()
    def invoke():
        return review(config,cp,scope,pin)
    def denied(fn,message):
        try:
            fn()
        except RuntimeError as e:
            assert str(e)==message,str(e)
        else:
            raise AssertionError("Expected coordinator denial: "+message)
    # Actual build_binding and every review provider execute without a mock.
    # Historical phases are seeded fixture evidence, not a live capture.
    result=invoke()
    assert result["status"]=="HELD_RELEASE_REVIEW_ONLY"
    assert result["installation_local_verified"] is True
    assert result["installation_nas_live_verified"] is False
    for key in ("specific_db_session_absent","strict_db_quiet_observed",
                "filesystem_rw_observed","enrolled_writer_observation_clear","journal_matches_pin"):
        assert result[key] is True
    for key in ("all_barriers_clear","complete_writer_exclusion","restart_authorized",
                "admission_authorized","publication_authorized","replay_authorized"):
        assert result[key] is False
    assert snapshot()==before
    assert closed(port)
    # Actual socket opened while all apps remain held. No HTTP success
    # is expected; the review must reject without stopping the socket.
    run("systemctl","start",socket_unit)
    assert run("systemctl","show",socket_unit,"-p","ActiveState","--value")=="active"
    denied(invoke,"Ingress stop not independently observed")
    assert run("systemctl","show",socket_unit,"-p","ActiveState","--value")=="active"
    assert snapshot()==before
    run("systemctl","stop",socket_unit,service_unit)
    wait(lambda:closed(port))
    assert invoke()==result
    # Actual unexpected app startup is denied without stopping it.
    call("start",ids["backend"])
    denied(invoke,"Apps not fully held")
    assert inspect_containers(ids)["backend"]["State"]["Running"]
    assert snapshot()==before
    stop_app("backend")
    assert invoke()==result
    with GlobalReadLock(client):
        denied(invoke,"Other database sessions present")
    assert invoke()==result
    with exclusive_lock(lock):
        try:
            invoke()
        except BlockingIOError:
            pass
        else:
            raise AssertionError("Concurrent reviewer accepted")
    assert snapshot()==before
    # Actual loaded-route drift while held. Keep the independent
    # enrollment pins unchanged and require rejection without repair.
    changed=copy.deepcopy(caddy_scope["config"])
    changed["apps"]["http"]["servers"]["ccpc"]["routes"].insert(0,
        {"match":[{"path":["/fixture-extra"]}],"handle":[{"handler":"static_response","body":"fixture"}]})
    reload_fixture(changed)
    assert digest(loaded(caddy_scope["admin_port"]))==digest(changed)
    try:
        invoke()
    except RuntimeError as exc:
        assert str(exc) in ("Loaded Caddy configuration drift","Caddy process, listener or TLS file changed"),str(exc)
    else:
        raise AssertionError("Actual Caddy drift accepted")
    assert digest(loaded(caddy_scope["admin_port"]))==digest(changed)
    assert snapshot()==before
    # Do not assume reload preserves listener identity: the original
    # pin is immutable, so further clean observations are not asserted.
    journal.mark("BOTH_BARRIERS_RELEASED")
    denied(invoke,"Held journal changed")
    assert read_markers(directory,"daily")==phases+("BOTH_BARRIERS_RELEASED",)
    assert intent(directory/"intent.json")==record_intent
    # Add an unexpected receipt ONLY to the disposable fixture directory.
    # No repair or retry: the reviewer must deny and preserve the evidence.
    unexpected=public_path(installation_journal)/"unexpected-fixture.json"
    write_private(unexpected,b"{}")
    after=snapshot()
    denied(invoke,"Incomplete public attempt; HOLD")
    assert unexpected.read_bytes()==b"{}" and snapshot()==after
    assert closed(port)
    print("PASS: Actual schema3 held-release review and local installation custody; six-container epoch/topology, DB/LV/ext4/cgroup/journal/flock/systemd/Caddy; ingress/app/DB/lock/route/journal and damaged installation receipt denial; synthetic application/daemon roles, seeded history, no live NAS proof",flush=True)


def exercise_release_writers(root,mount,storage):
    """Actual ext4 + exact cgroup + writer scan; no production daemon enrollment."""
    import time
    from boot_identity import digest
    from boot_evidence import kernel_boot_id
    from storage_identity import process_identity
    from filesystem_release import observe,verify as verify_fs
    from cgroup_writers import hierarchy,observe_leaf,verify_group_writers
    unit="ccpc-lvm-writer-"+uuid.uuid4().hex+".service"
    control=root/"writer-control"
    control.mkdir(mode=0o700)
    target=mount/"writer-fixture"
    target.write_bytes(b"fixture-only")
    # systemd starts in the host namespace. Enter only this existing private
    # hosted fixture mount namespace, never propagate its mount to the host.
    code=(
        "from pathlib import Path; import sys,time; "
        "p=Path(sys.argv[1]); target=Path(sys.argv[2]); (p/'ready').touch(); "
        "exec(\"while not (p/'open').exists(): time.sleep(.05)\\n"
        "with target.open('r+b') as f:\\n"
        " (p/'opened').touch()\\n"
        " while not (p/'close').exists(): time.sleep(.05)\\n"
        "(p/'closed').touch()\\n"
        "while True: time.sleep(.05)\")"
    )
    def await_file(name):
        end=time.monotonic()+8
        while time.monotonic()<end:
            if (control/name).is_file():
                return
            time.sleep(.05)
        raise RuntimeError("Writer fixture marker timeout: "+name)
    try:
        run("systemd-run","--unit="+unit,"--property=Type=exec",
            "--property=Restart=no","--property=RuntimeMaxSec=180",
            "/usr/bin/nsenter","--mount=/proc/"+str(os.getpid())+"/ns/mnt",
            "--","/usr/bin/python3","-B","-c",code,str(control),str(target))
        end=time.monotonic()+8
        while True:
            pid=int(run("systemctl","show",unit,"-p","MainPID","--value"))
            if pid>1:
                proc=Path("/proc")/str(pid)
                if (proc/"ns/mnt").stat().st_ino==Path("/proc/self/ns/mnt").stat().st_ino:
                    # nsenter exec must complete before enrolling stable FDs.
                    if (proc/"exe").resolve()==Path("/usr/bin/python3").resolve():
                        break
            assert time.monotonic()<end,"Private namespace writer not ready"
            time.sleep(.05)
        await_file("ready")
        group=run("systemctl","show",unit,"-p","ControlGroup","--value")
        identity=list(process_identity(pid))
        leaf=observe_leaf(group)
        assert leaf["processes"]==[identity]
        fs=observe(mount,root,"ext4",[identity],"rw")
        fp=digest(fs)
        writers=dict(schema=1,boot_id=kernel_boot_id(),hierarchy=hierarchy(),
                     filesystem=fp,groups=[leaf])
        wp=digest(writers)
        def clean():
            result=verify_group_writers(writers,wp,fs,fp)
            assert result["enrolled_leaf_membership_verified"]
            assert result["writable_handles_absent_in_observations"]
            for key in ("complete_writer_inventory_verified","writers_independently_excluded",
                        "all_barriers_clear","authorized"):
                assert result[key] is False
        clean()
        with fixture_network() as network:
            with fixture_db(lambda db,client:exercise_review(root,storage,identity,db,client,fs,writers,network),network) as held_db:
                run("mount","-o","remount,ro",str(mount))
                assert verify_fs(fs,fp,"ro")["readonly_observed"]
                reject(clean)
                held_db()
                # Both barriers independently observed in the same interval.
                assert verify_fs(fs,fp,"ro")["readonly_observed"]
                run("mount","-o","remount,rw",str(mount))
                clean()
                held_db()
        clean()
        print("PASS: Actual dedicated ext4 and DB barrier overlap; filesystem released before DB; both independently reverified",flush=True)
        (control/"open").touch()
        await_file("opened")
        try:
            clean()
        except RuntimeError as e:
            assert str(e)=="Writable descriptor or shared writable mapping present",str(e)
        else:
            raise AssertionError("Actual enrolled ext4 writer was accepted")
        (control/"close").touch()
        await_file("closed")
        clean()
        assert target.read_bytes()==b"fixture-only"
        print("PASS: Actual dedicated ext4 release and exact cgroup writer scan; RO and live writable descriptor denied, clean release reverified without authority",flush=True)
    finally:
        run("systemctl","stop",unit)


def main():
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert Path("/proc/self/ns/mnt").readlink()!=Path("/proc/1/ns/mnt").readlink()
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        f=row.split()
        assert not any(x.startswith("shared:") for x in f[6:f.index("-")])
    with tempfile.TemporaryDirectory(prefix="ccpc-lvm-ci-") as tmp:
        root=Path(tmp)
        image=root/"fresh.img"
        with image.open("xb") as f:
            f.truncate(192*1024**2)
        mount=root/"sites"; mount.mkdir()
        vg="ccpcci"+uuid.uuid4().hex
        lv="sites"
        loop=run("losetup","--find","--show",str(image))
        assert re.fullmatch(r"/dev/loop[0-9]+",loop)
        assert run("losetup","--noheadings","--output","BACK-FILE",loop)==str(image)
        assert stat.S_ISBLK(Path(loop).stat().st_mode)
        # All LVM commands limited to the exact freshly allocated loop device.
        config='devices { use_devicesfile=0 filter=["a|^'+loop+'$|","r|.*|"] global_filter=["a|^'+loop+'$|","r|.*|"] } backup { backup=0 archive=0 }'
        def lvm(command,*args):
            return run(command,"--devices",loop,"--config",config,*args)
        pv=False; group=False; volume=False; mounted=False
        try:
            lvm("pvcreate","--yes",loop); pv=True
            lvm("vgcreate",vg,loop); group=True
            lvm("lvcreate","--yes","--type","linear","--size","64M","--name",lv,vg); volume=True
            block=Path("/dev")/vg/lv
            run("udevadm","settle","--timeout=15")
            report=json.loads(lvm("lvs","--readonly","--reportformat","json",
                        "-o","vg_uuid,lv_uuid,lv_attr,segtype,devices",vg+"/"+lv))
            rows=report["report"][0]["lv"]
            assert len(rows)==1
            row=rows[0]
            assert row["segtype"]=="linear" and row["devices"].strip()==loop+"(0)"
            assert row["lv_attr"].startswith("-w")
            vgid,lvid=row["vg_uuid"],row["lv_uuid"]
            d=verify_lvm_device(block,vgid,lvid)
            slaves=list((Path("/sys/dev/block")/d/"slaves").iterdir())
            assert len(slaves)==1
            assert (slaves[0]/"dev").read_text().strip()==(Path("/sys/class/block")/Path(loop).name/"dev").read_text().strip()
            wrong=("A" if lvid[0]!="A" else "B")+lvid[1:]
            reject(lambda:verify_lvm_device(block,vgid,wrong))
            reject(lambda:verify_lvm_device(loop,vgid,lvid))
            pr=json.loads(lvm("pvs","--readonly","--reportformat","json",
                              "--units","s","--nosuffix","-o","pv_uuid,pe_start",loop))
            pvr=pr["report"][0]["pv"]
            assert len(pvr)==1
            from decimal import Decimal
            pe=Decimal(pvr[0]["pe_start"])
            assert pe==int(pe) and pe>0
            offset=int(pe)
            pvid=pvr[0]["pv_uuid"]
            sectors=64*1024**2//512
            assert verify_linear_lv(block,loop,vgid,lvid,pvid,offset,sectors)==d
            wrongpv=("A" if pvid[0]!="A" else "B")+pvid[1:]
            reject(lambda:verify_linear_lv(block,loop,vgid,lvid,wrongpv,offset,sectors))
            reject(lambda:verify_linear_lv(block,loop,vgid,lvid,pvid,offset+1,sectors))
            reject(lambda:verify_linear_lv(block,loop,vgid,lvid,pvid,offset,sectors-1))
            print("PASS: Actual exact linear mapping, scoped PV UUID and offset/length; wrong PV/offset/size rejected",flush=True)
            run("mkfs.ext4","-q",str(block))
            fsid=run("blkid","-p","-s","UUID","-o","value",str(block))
            from storage_identity import StorageGuard, MigrationStorageGuard, process_identity
            from boot_identity import digest
            from sites_storage_review import original_evidence,review_digest
            scope=dict(schema=1,sites=str(mount),block=str(block),pv=loop,vg_uuid=vgid,
                       lv_uuid=lvid,pv_uuid=pvid,offset=offset,sectors=sectors,fs_uuid=fsid,
                       protected_paths=["/",str(root)],daemon_roles=["fixture"])
            plan=dict(schema=1,sites=str(mount),retained=str(root/"retained"),
                      original=original_evidence(mount),device=d,protected=dev(root))
            provider=MigrationStorageGuard(scope,digest(scope),plan,review_digest(plan),
                                           lambda:{"fixture":process_identity(os.getpid())})
            assert provider.verify_block(block.resolve(),d,fsid) is None
            reject(lambda:provider.verify_block(block.resolve(),d,"0"*36))
            reject(lambda:provider.verify_block(Path(loop),d,fsid))
            reject(provider.verify_mounted)
            run("mount","-t","ext4","-o","nosuid,nodev",str(block),str(mount)); mounted=True
            assert verify_boot_mount(mount,block,("/",root),fsid)==d
            assert dev(mount)==d
            assert provider.verify_mounted() is None
            assert provider.verify_block(block.resolve(),d,fsid) is None
            print("PASS: Actual migration block provider before mount and mounted first-write evidence; wrong block, UUID and absent mount denied",flush=True)
            guard=StorageGuard(scope,digest(scope),lambda: {"fixture":process_identity(os.getpid())})
            assert guard()==guard()
            reject(lambda:StorageGuard(scope,"0"*64,lambda: {})())
            run("mount","-o","remount,ro",str(mount))
            reject(guard)
            reject(provider.verify_mounted)
            run("mount","-o","remount,rw",str(mount))
            assert guard()==guard()
            assert provider.verify_mounted() is None
            print("PASS: Actual pinned combined storage and process view; wrong scope and RO mount rejected",flush=True)
            exercise_release_writers(root,mount,scope)
            (mount/"fixture").write_bytes(b"disposable")
            print("PASS: Actual LVM VG/LV kernel UUID, single linear loop-backed fixture, ext4 mount; wrong LV and raw PV rejected",flush=True)
        finally:
            if mounted:
                run("umount",str(mount))
            if volume:
                lvm("lvremove","--yes",vg+"/"+lv)
            if group:
                lvm("vgremove","--yes",vg)
            if pv:
                lvm("pvremove","--yes",loop)
            assert run("losetup","--noheadings","--output","BACK-FILE",loop)==str(image)
            run("losetup","--detach",loop)
            print("PASS: Disposable LVM fixture removed",flush=True)


if __name__=="__main__":
    main()
