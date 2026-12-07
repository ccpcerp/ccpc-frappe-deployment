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
def fixture_db(after_release):
    """One exact new isolated MariaDB container, never a live DB selector."""
    from fixture_db_ready import await_fixture
    from test_db_write_barrier_actual import call
    from db_write_barrier import GlobalReadLock
    from boot_identity import digest,profile
    from boot_evidence import kernel_boot_id
    from barrier_release import verify_db_release
    base=("/usr/bin/docker","--host","unix:///run/docker.sock")
    name="ccpc-lvm-db-"+uuid.uuid4().hex
    label="ccpc.fixture="+name
    cid=call(*base,"create","--name",name,"--label",label,"--network","none",
             "--restart=no","--tmpfs","/var/lib/mysql",
             "-e","MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1","mariadb:11.8",
             timeout=120).stdout.decode().strip()
    assert re.fullmatch("[0-9a-f]{64}",cid)
    def inspect():
        o=json.loads(call(*base,"inspect",cid).stdout)[0]
        assert o["Id"]==cid and o["Name"]=="/"+name
        assert o["Config"]["Labels"]["ccpc.fixture"]==name
        assert o["HostConfig"]["NetworkMode"]=="none" and not o["HostConfig"].get("PortBindings")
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
def fixture_ingress(root):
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
    stem="ccpc-held-review-"+uuid.uuid4().hex
    tag="ccpc.fixture="+stem
    g,s,a=stem+"-gate.service",stem+".socket",stem+".service"
    dep=admission_dependencies(g,s)
    private=root/"ingress"
    private.mkdir(mode=0o700)
    script=Path(__file__).with_name("test_admission_actual.py").resolve()
    assert not any(c.isspace() for c in str(script)+str(private))
    net=cid=responder=None
    created=[]
    try:
        net=call("network","create","--driver","bridge","--internal","--label",tag,stem)
        network=one("network","inspect",net)
        assert network["Id"]==net and network["Internal"] is True
        assert network["Labels"]["ccpc.fixture"]==stem
        cid=call("create","--name",stem+"-http","--label",tag,"--network",net,
                 "--restart=no","--tmpfs","/var/lib/mysql","--entrypoint","/bin/sh",
                 "mariadb:11.8","-c","exec sleep 180")
        def exact():
            o=one("inspect",cid)
            assert o["Id"]==cid and o["Config"]["Labels"]["ccpc.fixture"]==stem
            assert not o["HostConfig"].get("PortBindings")
            assert o["HostConfig"]["NetworkMode"] in (stem,net)
            return o
        exact()
        call("start",cid)
        o=exact()
        assert o["State"]["Running"] and set(o["NetworkSettings"]["Networks"])=={stem}
        address=o["NetworkSettings"]["Networks"][stem]["IPAddress"]
        bridge,source=route(address)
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
        yield public,port
    finally:
        if len(created)==3:
            run("systemctl","stop",s,a,g)
        for path in created:
            path.unlink()
        if created:
            run("systemctl","daemon-reload")
        if responder is not None:
            stop_health(responder)
        if cid is not None:
            exact()
            call("rm","-f","-v",cid)
        if net is not None:
            assert one("network","inspect",net)["Labels"]["ccpc.fixture"]==stem
            call("network","rm",net)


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


def exercise_review(root,storage,identity,db,client,fs,writers):
    from filesystem_release import observe
    from boot_identity import digest
    from cgroup_writers import verify_group_writers
    with fixture_ingress(root) as (public,port):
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
                                 (public["socket"],public["service"],port),caddy)


def exercise_held_review(root,storage,identity,db,client,fs,writers,ingress,caddy):
    """Hybrid coordinator test: real journal, lock, DB, LV, ext4, writer,
    systemd and Caddy observations; synthetic runtime enrollment remains.
    Not an end-to-end deployment or full runtime acceptance test.
    """
    from types import SimpleNamespace
    from unittest.mock import patch
    from boot_identity import digest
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
    boot=kernel_boot_id()
    ids={n:format(i+1,"064x") for i,n in enumerate(APPS+DATA)}
    ids["db"]=db["container"]
    profiles={n:"a"*64 for n in ids}
    profiles["db"]=db["profile"]
    record={"ids":ids,"profiles":profiles}
    epoch_record={"data":{"db":{"pid":db["pid"],"started_at":db["started_at"]}}}
    epoch=digest(epoch_record)
    enrolled="b"*64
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
    config=dict(schema=2,storage=storage,public=public,caddy=caddy_scope,
                caddy_listener=custody,runtime={"public_route":digest(public)},
                health={"host":"ccpcerp.local"})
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
    guard=StorageGuard(storage,digest(storage),lambda:{"fixture":tuple(identity)})
    runtime=SimpleNamespace(check_boot_storage=guard,daemon_epoch=lambda:{"fixture":identity},public_route=route)
    binding=SimpleNamespace(root=review_root,lock=lock,pinned=enrolled,runtime_scope=runtime,
        record=lambda:record,history=lambda r:{boot:epoch_record},
        check_boot_epoch=lambda *a:epoch,snapshot=lambda r:({}, {n:n in DATA for n in ids}))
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
    # Only runtime binding is simulated. Actual observe_caddy executes
    # its full independent public-scope, process/listener and TLS checks.
    with patch("maintenance_release_review.build_binding",return_value=binding):
        result=invoke()
        assert result["status"]=="HELD_RELEASE_REVIEW_ONLY"
        for key in ("specific_db_session_absent","strict_db_quiet_observed",
                    "filesystem_rw_observed","enrolled_writer_observation_clear","journal_matches_pin"):
            assert result[key] is True
        for key in ("all_barriers_clear","complete_writer_exclusion","restart_authorized",
                    "admission_authorized","publication_authorized","replay_authorized"):
            assert result[key] is False
        assert snapshot()==before
        assert closed(port)
        # Negative case: actual ingress active. Review must deny without
        # closing it or altering its journal; fixture owns the later stop.
        run("systemctl","start",socket_unit)
        assert public_ping()
        denied(invoke,"Ingress stop not independently observed")
        assert public_ping()
        assert snapshot()==before
        run("systemctl","stop",socket_unit,service_unit)
        wait(lambda:closed(port))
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
    print("PASS: HYBRID held-release coordinator with actual DB/LV/ext4/cgroup/journal/flock/systemd ingress/Caddy; actual open ingress, extra DB session, lock contention, Caddy route drift and changed journal denied; runtime binding synthetic",flush=True)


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
        with fixture_db(lambda db,client:exercise_review(root,storage,identity,db,client,fs,writers)) as held_db:
            run("mount","-o","remount,ro",str(mount))
            assert verify_fs(fs,fp,"ro")["readonly_observed"]
            reject(clean)
            held_db()
            # Both barriers were independently observed in the same interval.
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
            run("mount","-t","ext4","-o","nosuid,nodev",str(block),str(mount)); mounted=True
            assert verify_boot_mount(mount,block,("/",root),fsid)==d
            assert dev(mount)==d
            from storage_identity import StorageGuard, process_identity
            from boot_identity import digest
            scope=dict(schema=1,sites=str(mount),block=str(block),pv=loop,vg_uuid=vgid,
                       lv_uuid=lvid,pv_uuid=pvid,offset=offset,sectors=sectors,fs_uuid=fsid,
                       protected_paths=["/",str(root)],daemon_roles=["fixture"])
            guard=StorageGuard(scope,digest(scope),lambda: {"fixture":process_identity(os.getpid())})
            assert guard()==guard()
            reject(lambda:StorageGuard(scope,"0"*64,lambda: {})())
            run("mount","-o","remount,ro",str(mount))
            reject(guard)
            run("mount","-o","remount,rw",str(mount))
            assert guard()==guard()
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
