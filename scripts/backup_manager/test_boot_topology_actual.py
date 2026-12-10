"""Actual disposable isolated bridge and named volume topology proof."""
import ipaddress
import json
import os
import subprocess
import time
import uuid
from boot_topology import evidence,verify,verify_scope_topology
from boot_identity import digest
from hold_resume import DATA,APPS,DOCKER

def call(*args):
    result=subprocess.run(DOCKER+args,capture_output=True,timeout=30)
    if result.returncode:
        print("FIXTURE DOCKER ERROR:",args[0],result.stderr.decode(errors="replace")[:1200],flush=True)
        result.check_returncode()
    return result.stdout.decode().strip()

def one(*args):
    return json.loads(call(*args))[0]

def reject(fn):
    try:
        fn()
    except RuntimeError:
        return
    raise AssertionError("Unsafe topology accepted")

def unused_fixture_subnet():
    # Hosted disposable networks only; no host route or existing network changes.
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    occupied=[]
    for netid in call("network","ls","-q","--no-trunc").splitlines():
        for entry in one("network","inspect",netid)["IPAM"]["Config"] or []:
            if entry.get("Subnet") and ":" not in entry["Subnet"]:
                occupied.append(ipaddress.ip_network(entry["Subnet"]))
    routes=json.loads(subprocess.run(("ip","-j","-4","route","show","table","all"),
                        check=True,capture_output=True,timeout=10).stdout)
    for route in routes:
        if route.get("dst") and route["dst"]!="default":
            occupied.append(ipaddress.ip_network(route["dst"],strict=False))
    candidates=(ipaddress.ip_network("10.253."+str(i)+".0/24") for i in range(1,255))
    subnet=next(n for n in candidates if not any(n.overlaps(o) for o in occupied))
    return subnet

def exercise_sites_restart(image):
    """Actual same-ID Docker restart on a switched disposable named volume.

    Use only the disposable GitHub-hosted runner's own labeled volume and
    exact new loop device. This is intentionally in the daemon's mount
    namespace, not the separate private storage-switch fixture. No ERPNext,
    production storage, anchor custody, or continuous writer fence.
    """
    import tempfile
    from pathlib import Path
    from sites_storage_review import dev, verify_mount
    from storage_identity import process_identity, verify_container_sites
    from attachment_write_barrier import parse_mountinfo

    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.geteuid() == 0

    def cmd(*args):
        return subprocess.run(args, check=True, capture_output=True,
                              timeout=30).stdout.decode().strip()

    ns = Path("/proc/self/ns/mnt").readlink()
    for unit in ("docker.service", "containerd.service"):
        pid = int(cmd("systemctl","show",unit,"-p","MainPID","--value"))
        assert pid > 1 and Path(f"/proc/{pid}/ns/mnt").readlink() == ns

    prefix = "ccpc-sites-restart-ci-" + uuid.uuid4().hex
    tag = "ccpc.fixture=" + prefix
    dest = "/home/frappe/frappe-bench/sites"
    with tempfile.TemporaryDirectory(prefix=prefix+"-") as temp:
        img = Path(temp) / "sites.img"
        with img.open("xb") as out:
            out.truncate(64*1024**2)
        cid = None
        volume = False
        loop = None
        mounted = False
        point = None
        device = None
        try:
            assert call("volume","create","--label",tag,prefix) == prefix
            volume = True
            def enrolled_volume():
                v = one("volume","inspect",prefix)
                assert v["Name"] == prefix and v["Driver"] == "local"
                assert v["Scope"] == "local" and not v.get("Options")
                assert v["Labels"]["ccpc.fixture"] == prefix
                path = Path(v["Mountpoint"])
                assert path.is_absolute() and path.resolve() == path
                assert path.name == "_data" and path.parent.name == prefix
                return path
            point = enrolled_volume()
            assert point.is_dir() and not any(point.iterdir())
            protected = dev(point)
            old = point / "original-marker"
            old.write_bytes(b"original fixture")
            cid = call("create","--name",prefix,"--label",tag,
                       "--network","none","--restart","no",
                       "--tmpfs","/var/lib/mysql","--entrypoint","/bin/sh",
                       "--mount","type=volume,source="+prefix+",target="+dest+",volume-nocopy",
                       image,"-c","exec sleep 300")
            def enrolled(running):
                o = one("inspect",cid)
                assert o["Id"] == cid and o["Config"]["Labels"]["ccpc.fixture"] == prefix
                assert o["HostConfig"]["NetworkMode"] == "none"
                assert o["HostConfig"]["RestartPolicy"]["Name"] == "no"
                assert o["State"]["Running"] is running
                m = [x for x in o["Mounts"] if x["Destination"] == dest]
                assert len(m) == 1 and m[0]["Type"] == "volume" and m[0]["Name"] == prefix
                assert m[0]["Source"] == str(point) and m[0]["RW"] is True
                assert enrolled_volume() == point
                return o["State"]["Pid"]
            call("start",cid)
            first = process_identity(enrolled(True))
            assert call("exec",cid,"cat",dest+"/original-marker") == "original fixture"
            # Fixture sleep has no business data or graceful-shutdown requirement.
            call("kill","--signal=KILL",cid)
            enrolled(False)
            cmd("mkfs.ext4","-q","-F",str(img))
            loop = cmd("losetup","--find","--show",str(img))
            assert cmd("losetup","--noheadings","--output","BACK-FILE",loop) == str(img)
            st = Path(loop).stat()
            device = "%d:%d" % (os.major(st.st_rdev),os.minor(st.st_rdev))
            assert device != protected
            rows = parse_mountinfo(Path("/proc/self/mountinfo").read_text())
            assert not any(m.device == device or m.point == point or point in m.point.parents for m in rows)
            assert enrolled_volume() == point and old.read_bytes() == b"original fixture"
            cmd("mount","--no-mtab","-t","ext4","-o","rw,nosuid,nodev",loop,str(point))
            mounted = True
            verify_mount(point,device,protected,"rw")
            (point/"new-marker").write_bytes(b"dedicated fixture")
            assert not old.exists()
            call("start",cid)
            second = process_identity(enrolled(True))
            assert first != second
            assert verify_container_sites(point,device,protected,dest,(second,))[0][0] == second
            stale = (second[0],second[1]+1,second[2],second[3])
            reject(lambda: verify_container_sites(point,device,protected,dest,(stale,)))
            assert call("exec",cid,"cat",dest+"/new-marker") == "dedicated fixture"
            call("exec",cid,"test","!","-e",dest+"/original-marker")
            call("kill","--signal=KILL",cid)
            enrolled(False)
            call("start",cid)
            third = process_identity(enrolled(True))
            assert third != second
            assert verify_container_sites(point,device,protected,dest,(third,))[0][0] == third
            print("PASS: Actual same-ID Docker named-volume restart sees dedicated ext4; stale process and original path denied",flush=True)
        finally:
            if cid:
                o = one("inspect",cid)
                assert o["Id"] == cid and o["Config"]["Labels"]["ccpc.fixture"] == prefix
                call("rm","-f","-v",cid)
            if mounted:
                verify_mount(point,device,protected,"rw")
                cmd("umount","--no-mtab",str(point))
                assert old.read_bytes() == b"original fixture"
            if loop:
                assert cmd("losetup","--noheadings","--output","BACK-FILE",loop) == str(img)
                cmd("losetup","-d",loop)
            if volume:
                assert one("volume","inspect",prefix)["Labels"]["ccpc.fixture"] == prefix
                call("volume","rm",prefix)
        print("PASS: Disposable Docker volume original bytes preserved after dedicated unmount",flush=True)


def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    prefix="ccpc-topology-ci-"+uuid.uuid4().hex
    tag="ccpc.fixture="+prefix
    names={n:prefix+"-"+n for n in ("sites","logs","db-data")}
    ids={}
    made=[]
    network=None
    outsider=None
    image=one("image","inspect","mariadb:11.8")["Id"]
    exercise_sites_restart(image)
    spec={n:{} for n in DATA+APPS}
    for n in APPS:
        spec[n]={"/home/frappe/frappe-bench/sites":names["sites"],
                 "/home/frappe/frappe-bench/logs":names["logs"]}
    spec["db"]={"/var/lib/mysql":names["db-data"]}
    try:
        subnet=unused_fixture_subnet()
        network=call("network","create","--driver","bridge","--internal","--subnet",str(subnet),
                     "--label",tag,prefix)
        net=one("network","inspect",network)
        assert net["Id"]==network and net["Labels"]["ccpc.fixture"]==prefix
        ipv4=next(ipaddress.ip_network(x["Subnet"]) for x in net["IPAM"]["Config"]
                  if ":" not in x["Subnet"])
        static=str(ipv4.network_address+7)
        for name in names.values():
            assert call("volume","create","--label",tag,name)==name
            made.append(name)
        # Reserve static frontend endpoint before dynamic addresses are allocated.
        for n in ("frontend",)+tuple(n for n in DATA+APPS if n!="frontend"):
            args=["create","--name",prefix+"-"+n,"--label",tag,"--network",network,
                  "--network-alias","fixture-"+n,"--restart","no","--entrypoint","/bin/sh"]
            if n=="frontend":
                args+=["--ip",static]
            if n!="db":
                args+=["--tmpfs","/var/lib/mysql"]
            for dest,name in spec[n].items():
                args+=["--mount","type=volume,source="+name+",target="+dest]
            ids[n]=call(*args,image,"-c","trap 'exit 0' TERM; while :; do sleep 1 & wait $!; done")
        def args():
            objects={n:one("inspect",cid) for n,cid in ids.items()}
            running={n:o["State"]["Running"] for n,o in objects.items()}
            volumes={name:one("volume","inspect",name) for name in made}
            return (ids,objects,running,one("network","inspect",network),volumes,prefix,spec)
        pin=evidence(*args())
        scope=dict(schema=1,ids=ids,storage="a"*64,topology=pin,network_name=prefix,volume_mounts=spec)
        scope_pin=digest(scope)
        def scoped():
            a=args()
            return verify_scope_topology(scope,scope_pin,*a[:5])
        scoped()
        # Actual ordered migrated startup on the existing unique fixture
        # named volume. Only this hosted runner's disposable volume is mounted.
        from runtime_binding import MigrationAppStartup
        from boot_identity import profiles,data_epoch
        from boot_evidence import kernel_boot_id
        from sites_storage_review import dev,verify_mount
        from pathlib import Path
        import tempfile
        assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
        assert os.geteuid()==0
        for n in DATA:
            call("start",ids[n])
        v=one("volume","inspect",names["sites"])
        assert v["Labels"]["ccpc.fixture"]==prefix and v["Name"]==names["sites"]
        point=Path(v["Mountpoint"])
        assert point.resolve()==point and point.parent.name==names["sites"] and point.name=="_data"
        protected=dev(point)
        with tempfile.TemporaryDirectory(prefix=prefix+"-startup-") as tmp:
            img=Path(tmp)/"sites.img"
            with img.open("xb") as out:
                out.truncate(64*1024**2)
            def command(*argv):
                return subprocess.run(argv,check=True,capture_output=True,timeout=30).stdout.decode().strip()
            ns=Path("/proc/self/ns/mnt").readlink()
            for unit in ("docker.service","containerd.service"):
                pid=int(command("systemctl","show",unit,"-p","MainPID","--value"))
                assert pid>1 and Path(f"/proc/{pid}/ns/mnt").readlink()==ns
            command("mkfs.ext4","-q","-F",str(img))
            loop=command("losetup","--find","--show",str(img))
            mounted=False
            try:
                assert command("losetup","--noheadings","--output","BACK-FILE",loop)==str(img)
                st=Path(loop).stat()
                device="%d:%d"%(os.major(st.st_rdev),os.minor(st.st_rdev))
                from attachment_write_barrier import parse_mountinfo
                assert device!=protected and not any(m.device==device or m.point==point or point in m.point.parents
                    for m in parse_mountinfo(Path("/proc/self/mountinfo").read_text()))
                command("mount","--no-mtab","-t","ext4","-o","rw,nosuid,nodev",loop,str(point))
                mounted=True
                (point/"startup-marker").write_bytes(b"fixture")
                objects,running=args()[1:3]
                pp=profiles(ids,objects,running)
                ss=dict(schema=1,ids=ids,profiles=pp,topology=pin,network=prefix,mounts=spec,
                        sites=str(point),device=device,protected=protected,
                        destination="/home/frappe/frappe-bench/sites",
                        data_epoch=data_epoch(ids,pp,objects,running,kernel_boot_id()))
                calls=[]
                def storage():
                    verify_mount(point,device,protected,"rw")
                def held(started):
                    # Fixture network only; no public proxy yet.
                    assert one("network","inspect",network)["Internal"] is True
                def start(cmd,cid):
                    assert cmd==DOCKER+("start",cid) and cid in [ids[n] for n in APPS]
                    assert read()["seq"]==5 and (work/"journal"/"005.json").is_file()
                    calls.append(cid)
                    call("start",cid)
                def ready(n,cid):
                    assert ids[n]==cid
                    assert call("exec",cid,"cat",ss["destination"]+"/startup-marker")=="fixture"
                startup=MigrationAppStartup(ss,digest(ss),verify_storage=storage,
                                             verify_held=held,start=start,ready=ready)
                # Actual Docker startup is driven by the bound first-write
                # coordinator. Independent journal readback uses a separate
                # local fixture directory here (not SMB hardware).
                import installation_history as hist
                from capture_local import syncdir
                from sites_storage_review import review_digest
                work=Path(tmp)/"custody"; work.mkdir(mode=0o700)
                remote=Path(tmp)/"fixture-anchors"; remote.mkdir(mode=0o700)
                lock=work/"lock"; lock.touch(mode=0o600)
                plan=dict(schema=1,sites=str(point),device=device,protected=protected,
                          original={},retained=str(work/"retained"))
                hs=dict(schema=1,journal=str(work/"journal"),lock=str(lock),
                        plan=review_digest(plan),attempt="a"*64)
                hp=review_digest(hs)
                latest=hist.initialize(hs,hp)
                def ack(value):
                    with (remote/hist.name(value["seq"])).open("xb") as out:
                        out.write(hist.encode(value)); out.flush(); os.fsync(out.fileno())
                    syncdir(remote)
                    return dict(value)
                def read():
                    return json.loads(sorted(remote.iterdir())[-1].read_bytes())
                ack(latest)
                from sites_storage_review import INSTALL_PHASES
                for phase in INSTALL_PHASES[1:4]:
                    latest=hist.advance(hs,hp,latest,phase); ack(latest)
                auth=dict(schema=2,history=hp,latest=latest,attempt="b"*64,startup=startup.pin)
                def hold_failure():
                    raise AssertionError("Unexpected fixture failure")
                def invoke(auth):
                    return hist.first_write(hs,hp,auth,review_digest(auth),read_anchor=read,
                        acknowledge=ack,hold_on_failure=hold_failure,startup=startup,plan=plan)
                reject(lambda:invoke(dict(auth,startup="0"*64)))
                assert not calls and read()["seq"]==4
                result=invoke(auth)
                assert result["anchor"]["seq"]==5 and not result["public_authorized"]
                assert read()==result["anchor"]
                startup.verify_started()
                reject(lambda:invoke(auth))
                reject(lambda:startup.start_apps(checkpoint=lambda:None))
                assert calls==[ids[n] for n in APPS]
                print("PASS: Actual ordered Docker startup bound to durable phase5 and independently pinned startup scope",flush=True)
                print("PASS: Actual ordered three-app startup on dedicated ext4 with exact six-service topology and data epoch",flush=True)
            finally:
                if mounted:
                    for n in APPS:
                        obj=one("inspect",ids[n])
                        assert obj["Id"]==ids[n] and obj["Config"]["Labels"]["ccpc.fixture"]==prefix
                        if obj["State"]["Running"]:
                            # Graceful TERM (fixture shell traps it), no forced exit
                            # so permanent-profile and later existing tests stay valid.
                            deadline=time.monotonic()+10
                            while True:
                                status=call("exec",ids[n],"cat","/proc/1/status")
                                caught=int(next(x.split()[1] for x in status.splitlines() if x.startswith("SigCgt:")),16)
                                if caught & (1<<14):
                                    break
                                assert time.monotonic()<deadline
                                time.sleep(.1)
                            call("kill","--signal=TERM",ids[n])
                            deadline=time.monotonic()+10
                            while one("inspect",ids[n])["State"]["Running"]:
                                assert time.monotonic()<deadline
                                time.sleep(.1)
                    verify_mount(point,device,protected,"rw")
                    command("umount","--no-mtab",str(point))
                assert command("losetup","--noheadings","--output","BACK-FILE",loop)==str(img)
                command("losetup","-d",loop)
        for n in APPS:
            call("start",ids[n])
        verify(pin,*args())
        scoped()
        reject(lambda:verify_scope_topology(dict(scope,storage="b"*64),scope_pin,*args()[:5]))
        print("PASS: Actual pinned runtime topology across start; wrong storage scope pin rejected",flush=True)
        print("PASS: Actual isolated bridge, static frontend endpoint and shared named volumes matched through start",flush=True)
        outsider=call("run","-d","--name",prefix+"-unexpected","--label",tag,
                      "--network",network,"--tmpfs","/var/lib/mysql","--entrypoint","/bin/sh",
                      image,"-c","exec sleep 60")
        reject(lambda:verify(pin,*args()))
        reject(scoped)
        obj=one("inspect",outsider)
        assert obj["Id"]==outsider and obj["Config"]["Labels"]["ccpc.fixture"]==prefix
        call("rm","-f","-v",outsider)
        outsider=None
        verify(pin,*args())
        import copy
        a=list(args())
        fake=copy.deepcopy(a[4])
        fake[names["sites"]]["Mountpoint"]="/wrong-volume"
        a[4]=fake
        reject(lambda:verify(pin,*a))
        a=list(args())
        a[3]=dict(a[3],Internal=False)
        reject(lambda:verify(pin,*a))
        print("PASS: Unexpected actual network member, wrong volume mountpoint and non-internal network rejected",flush=True)
        cid=ids["backend"]
        deadline=time.monotonic()+10
        while True:
            status=call("exec",cid,"cat","/proc/1/status")
            caught=int(next(x.split()[1] for x in status.splitlines() if x.startswith("SigCgt:")),16)
            if caught & (1<<14):
                break
            assert time.monotonic()<deadline
            time.sleep(0.1)
        call("kill","--signal=TERM",cid)
        deadline=time.monotonic()+10
        while one("inspect",cid)["State"]["Running"]:
            assert time.monotonic()<deadline
            time.sleep(0.1)
        verify(pin,*args())
        call("start",cid)
        verify(pin,*args())
        scoped()
        print("PASS: Exact network membership and volume identity survive actual application stop and same-ID restart",flush=True)
        from test_frontend_health_actual import exercise_health
        exercise_health(ids,network,prefix)
        from test_public_route_actual import exercise_proxy
        exercise_proxy(ids,network,prefix)
        from test_scoped_admission_actual import exercise
        exercise(ids,network,prefix,spec,pin)
    finally:
        for cid in list(ids.values())+([outsider] if outsider else []):
            obj=one("inspect",cid)
            assert obj["Id"]==cid and obj["Config"]["Labels"]["ccpc.fixture"]==prefix
            call("rm","-f","-v",cid)
        for name in made:
            assert one("volume","inspect",name)["Labels"]["ccpc.fixture"]==prefix
            call("volume","rm",name)
        if network:
            assert one("network","inspect",network)["Labels"]["ccpc.fixture"]==prefix
            call("network","rm",network)

if __name__=="__main__":
    main()
