"""One-shot private equipment lab. Run as the authorized DEVELOPMENT host user.

All Docker commands bind to the local Unix socket. No network bridge, host
bind mount, public port, production endpoint, scheduler, worker or cleanup of
existing objects. Keep private logs and stopped lab objects for review.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import time

D = ("docker", "-H", "unix:///var/run/docker.sock")
P = "ccpc-equipment-lab-20261211-r2"
B = "/home/frappe/frappe-bench"
LIVE = "frappe_docker_devcontainer-frappe-1"
LB = "/workspace/development/frappe-bench"
SITE = "ccpc-equipment-rehearsal.localhost"
DB = "ccpc_equipment_rehearsal"
APP_SHA = "c55ee4dea61b23baf65291b928ff35132aa6a5cb"
FRAPPE_SHA = "988e54f3c4c291e2077a83809663f123731abe76"
ERP_SHA = "4048fb70e14d1843956fcdabb7c3cca75a1cbcdd"
HARNESS_BLOB = "6ee4e60d2b7e81ec98a78ef4f327fffa51c5799c"
IMAGES = {
    "app": ("ccpcerp:phase1-8b05ebe-candidate", {
        "sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c",
        "sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"}),
    "db": ("mariadb:11.8", {
        "sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4",
        "sha256:0584f8a9edf68610996bd212f9fa3c45fe4fb85f53f1569de3311a15990227b6"}),
    "cache": ("redis:alpine", {
        "sha256:9d317178eceac8454a2284a9e6df2466b93c745529947f0cd42a0fa9609d7005",
        "sha256:55563f45704d59e891b6aa643014bb6b562abf21909a44b3b297502415b68e29"}),
}
IMAGES["queue"] = IMAGES["cache"]
PATCHES = {
    "ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json":
        ("956fc17244eca20c50ef093170822e48e7c933a9", "b9ff26b8de5f665b97db552f58f0e72e2dee6ce8"),
    "ccpcerp/setup.py":
        ("818ba064c535c54064a4bd8a3286c4dd1f11f293", "98f99219c095a41bcba5a23c8ecb2ec2f4e4ab0b"),
}
VOLUMES = {
    "app": {"sites": B + "/sites", "logs": B + "/logs"},
    "db": {"db": "/var/lib/mysql"}, "cache": {"cache": "/data"},
    "queue": {"queue": "/data"},
}
MEMORY = {"app": "3g", "db": "3g", "cache": "256m", "queue": "256m"}


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def blob(b):
    return hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest()


def docker(*args, data=None, timeout=60):
    r = subprocess.run(D + args, input=data, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=timeout)
    need(r.returncode == 0, "Docker " + args[0] + " failed; inspect only private lab evidence")
    return r.stdout


def out(*args, **kw):
    return docker(*args, **kw).decode().strip()


def inspect(cid):
    return json.loads(docker("inspect", "--type", "container", cid))[0]


def names(kind):
    return out(kind, "ls", "-q").splitlines()


def live_snapshot():
    # Exact live site, read-only query, no raw data returned to host receipt.
    code = """
import frappe, json, hashlib
frappe.init(site='development.localhost', sites_path='.')
try:
    frappe.connect()
    frappe.set_user('Administrator')
    rows = frappe.get_all('Equipment Registry', fields=['*'], order_by='name asc')
    if len(rows) != 17:
        raise RuntimeError('Unexpected live equipment count')
    print(hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest())
finally:
    frappe.db.rollback()
    frappe.destroy()
"""
    for app, sha in (("frappe", FRAPPE_SHA), ("erpnext", ERP_SHA), ("ccpcerp", APP_SHA)):
        need(out("exec", LIVE, "git", "-C", LB + "/apps/" + app, "rev-parse", "HEAD") == sha,
             "Unexpected DEVELOPMENT source revision")
    v = out("exec", "-i", "-w", LB + "/sites", LIVE, LB + "/env/bin/python", "-B", "-",
            data=code.encode())
    need(len(v) == 64 and all(c in "0123456789abcdef" for c in v),
         "Unexpected DEVELOPMENT snapshot receipt")
    return v


def fingerprint(o):
    return (o["Id"], o["Name"], o["Image"], o["State"]["Running"],
            o["State"]["StartedAt"], o["State"]["FinishedAt"], sorted(json.dumps(m, sort_keys=True, separators=(",", ":")) for m in o["Mounts"]),
            o["NetworkSettings"]["Networks"])


def baseline():
    return {cid: fingerprint(inspect(cid))
            for cid in out("ps", "-aq", "--no-trunc").splitlines()}


def private_file(p):
    s = p.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid()
         and not (s.st_mode & 0o077), "Input must be owner-private regular file")
    need(0 < s.st_size <= 1024 * 1024, "Input size out of bounds")
    return p.read_bytes()


def run(args):
    need(os.getuid() != 0 and socket.gethostname().split(".")[0] == "ccpcerpserver",
         "Wrong DEVELOPMENT host/user")
    need(args.approval == "PRIVATE-DISPOSABLE-EQUIPMENT-111-RETRY2", "Wrong scope")
    info = json.loads(docker("info", "--format", "{{json .}}"))
    need(info["Name"] == "ccpcerpserver" and info["DockerRootDir"] == "/var/lib/docker",
         "Wrong local Docker daemon")
    mem = int(next(x.split()[1] for x in Path("/proc/meminfo").read_text().splitlines()
                   if x.startswith("MemAvailable:")))
    need(mem >= 10 * 1024 * 1024 and shutil.disk_usage("/var/lib/docker").free >= 20 * 1024**3,
         "Insufficient current lab capacity")
    raw = private_file(args.csv)
    need(hashlib.sha256(raw).hexdigest() == args.sha256, "Private CSV digest mismatch")
    harness_bytes = private_file(args.harness)
    need(blob(harness_bytes) == HARNESS_BLOB, "Harness blob mismatch")
    compile(harness_bytes, str(args.harness), "exec")
    spec = importlib.util.spec_from_file_location("ccpc_harness", args.harness)
    h = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    records = h.rows_from_bytes(raw)
    need(len(records) == 111, "Unexpected candidate count")
    patch_bytes = {}
    for p, (_, want) in PATCHES.items():
        b = docker("exec", LIVE, "git", "-C", LB + "/apps/ccpcerp", "show", APP_SHA + ":" + p)
        need(blob(b) == want, "Git feature source mismatch")
        if p.endswith(".py"):
            compile(b, p, "exec")
        patch_bytes[p] = b
    old = baseline()
    before = live_snapshot()
    need(not any(inspect(cid)["Name"].lstrip("/").startswith(P+"-") for cid in old),
         "Prior lab container exists")
    need(not any(n.startswith(P+"-") for n in names("volume")), "Prior lab volume exists")
    for key, (tag, allowed) in IMAGES.items():
        im = json.loads(docker("image", "inspect", tag))[0]
        need(im["Id"] in allowed and im["Os"] == "linux" and im["Architecture"] == "amd64",
             "Pinned local image unavailable: " + key)
    work = Path.home() / (".ccpc-" + P + "-receipt")
    work.mkdir(mode=0o700)
    (work/"baseline.json").write_text(json.dumps({"containers": old, "equipment_digest": before}, sort_keys=True))
    print("PASS: exact local host, image pins, 111 private CSV rows and live 17-row baseline", flush=True)
    ids = {}

    def verify_old():
        current = baseline()
        need(set(current) == set(old) | set(ids.values()), "Container inventory changed")
        fields = ("id", "name", "image", "running", "started", "finished", "mounts", "networks")
        differences = [(state[1], field) for cid, state in old.items()
                       for field, a, b in zip(fields, state, current[cid]) if a != b]
        if differences:
            with (work/"differences.jsonl").open("a") as f:
                f.write(json.dumps(differences)+"\n")
        need(not differences, "Preexisting container identity/state changed: "+str(differences))

    def create(key, extra, command):
        image, allowed = IMAGES[key]
        mounts = []
        for suffix, dest in VOLUMES[key].items():
            name = P + "-" + suffix
            need(out("volume", "create", "--label", "ccpc.private-lab=" + P, name) == name,
                 "Volume creation failed")
            mounts += ["--mount", "type=volume,src=" + name + ",dst=" + dest]
        mode = "none" if key == "app" else "container:" + ids["app"]
        cid = out("create", "--pull=never", "--restart=no", "--name", P+"-"+key,
                  "--label", "ccpc.private-lab="+P, "--network", mode,
                  "--memory", MEMORY[key], "--memory-swap", MEMORY[key],
                  "--cpus", "2" if key in {"app", "db"} else "0.5",
                  "--pids-limit", "512" if key in {"app", "db"} else "128",
                  "--security-opt", "no-new-privileges", "--cap-drop", "NET_RAW",
                  *mounts, *extra, image, *command)
        need(cid not in old and cid not in ids.values(), "Unexpected new container ID")
        ids[key] = cid
        (work/(key+".id")).write_text(cid+"\n")
        check(key, False)
        out("start", cid)
        check(key, True)

    def check(key, running):
        o = inspect(ids[key])
        hc = o["HostConfig"]
        expected = {(P+"-"+s, d) for s, d in VOLUMES[key].items()}
        need(o["Name"] == "/"+P+"-"+key and o["Image"] in IMAGES[key][1]
             and o["Config"]["Labels"]["ccpc.private-lab"] == P
             and o["State"]["Running"] is running
             and hc["NetworkMode"] == ("none" if key == "app" else "container:"+ids["app"])
             and not hc["Privileged"] and not hc.get("PortBindings") and not hc.get("Binds")
             and not hc.get("Devices") and not hc.get("DeviceRequests")
             and not hc.get("CapAdd") and hc["RestartPolicy"]["Name"] == "no"
             and hc.get("PidMode", "") not in {"host"} and hc.get("IpcMode", "") not in {"host"}
             and hc.get("Memory") == (3*1024**3 if key in {"app","db"} else 256*1024**2)
             and hc.get("MemorySwap") == hc.get("Memory")
             and hc.get("PidsLimit") == (512 if key in {"app","db"} else 128)
             and bool({"NET_RAW","ALL"} & {x.removeprefix("CAP_") for x in hc.get("CapDrop", [])})
             and (key != "app" or "ALL" in hc.get("CapDrop", []))
             and any(x in {"no-new-privileges","no-new-privileges=true"} for x in hc.get("SecurityOpt", []))
             and {(m.get("Name"), m["Destination"]) for m in o["Mounts"]} == expected
             and all(m["Type"] == "volume" and m["RW"] for m in o["Mounts"]),
             "Lab container guard failed: " + key)
        if running:
            need(out("exec", ids[key], "sh", "-c", "ls -1 /sys/class/net") == "lo",
                 "Non-loopback lab interface")
            need(out("exec", ids[key], "readlink", "/proc/self/ns/net") ==
                 out("exec", ids["app"], "readlink", "/proc/self/ns/net"),
                 "Lab namespace mismatch")
        return o

    def app(*command, data=None, cwd=B, timeout=60):
        return docker("exec", "-i", "--user", "1000:1000", "-w", cwd,
                      ids["app"], *command, data=data, timeout=timeout)

    def write_app(path, data, exclusive=True):
        code = ("import os,pathlib,sys; os.umask(0o077); p=pathlib.Path(sys.argv[1]); "
                "p.open(sys.argv[2]).write(sys.stdin.buffer.read())")
        app(B+"/env/bin/python", "-B", "-c", code, path,
            "xb" if exclusive else "wb", data=data)
        need(app("cat", path) == data, "Disposable file readback mismatch")

    def log_app(label, *command, data=None, cwd=B, timeout=600):
        with (work/(label+".log")).open("xb") as log:
            r = subprocess.run(D+("exec","-i","--user","1000:1000","-w",cwd,ids["app"],*command),
                               input=data, stdout=log, stderr=log, timeout=timeout)
        need(r.returncode == 0, label+" failed; retain private log")

    def wait(fn, seconds=150):
        deadline = time.monotonic()+seconds
        while time.monotonic() < deadline:
            try:
                if fn():
                    return
            except RuntimeError:
                pass
            time.sleep(2)
        raise RuntimeError("Lab readiness timeout; no blind retry")

    os.umask(0o077)
    password = secrets.token_hex(24)
    try:
        create("app", ["--user","1000:1000","--workdir",B,"--cap-drop","ALL",
                       "--entrypoint","/bin/sleep"], ["infinity"])
        need(out("exec",ids["app"],"readlink","/proc/self/ns/net") !=
             out("exec",LIVE,"readlink","/proc/self/ns/net"),"Lab shares DEVELOPMENT network namespace")
        app(B+"/env/bin/python","-B","-c",
            "from pathlib import Path; assert all(x.split()[0]=='lo' for x in Path('/proc/net/route').read_text().splitlines()[1:] if x.strip())")
        # Fresh image sites must not contain any existing site's configuration.
        app(B+"/env/bin/python","-B","-c",
            "from pathlib import Path; assert not list(Path('sites').glob('*/site_config.json'))")
        for p, (base, _) in PATCHES.items():
            target = B+"/apps/ccpcerp/"+p
            need(blob(app("cat",target)) == base, "Image base source mismatch")
            write_app(target,patch_bytes[p],exclusive=False)
        for p,want in h.PINS.items():
            need(blob(app("cat",B+"/"+p)) == want, "Disposable source pin mismatch")
        create("db", ["-e","MARIADB_ROOT_PASSWORD="+password,
                      "-e","MARIADB_ROOT_HOST=%"],
               ["--bind-address=127.0.0.1","--event-scheduler=OFF",
                "--character-set-server=utf8mb4","--collation-server=utf8mb4_unicode_ci"])
        for key,port in (("cache",13000),("queue",11000)):
            create(key, [], ["redis-server","--bind","127.0.0.1","--port",str(port),
                             "--save","","--appendonly","no"])
        wait(lambda: isinstance(docker("exec",ids["db"],"healthcheck.sh","--connect","--innodb_initialized"),bytes))
        # Check actual SQL readiness as well, not healthcheck output alone.
        wait(lambda: out("exec",ids["db"],"sh","-c",
                         'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb -uroot -N -e "SELECT @@event_scheduler"')=="OFF")
        for key,port in (("cache",13000),("queue",11000)):
            need(out("exec",ids[key],"redis-cli","-p",str(port),"PING")=="PONG",
                 "Redis readiness failed")
        for key in ids:
            check(key,True)
        verify_old()
        print("PASS: fresh loopback-only app/DB/Redis namespace, pinned patched source",flush=True)
        common = {"db_host":"127.0.0.1","db_port":3306,
                  "redis_cache":"redis://127.0.0.1:13000",
                  "redis_queue":"redis://127.0.0.1:11000",
                  "redis_socketio":"redis://127.0.0.1:11000",
                  "pause_scheduler":1,"disable_scheduler":1}
        # This file belongs solely to the new named sites volume.
        write_app(B+"/sites/common_site_config.json",json.dumps(common).encode(),False)
        write_app(B+"/sites/apps.txt",b"frappe\nerpnext\nccpcerp\n",False)
        log_app("site","bench","new-site",SITE,"--db-name",DB,"--db-host","127.0.0.1",
                "--db-root-password",password,"--db-password",secrets.token_hex(24),
                "--admin-password",secrets.token_hex(24),"--mariadb-user-host-login-scope=%",
                timeout=900)
        log_app("erpnext","bench","--site",SITE,"install-app","erpnext",timeout=1200)
        log_app("ccpcerp","bench","--site",SITE,"install-app","ccpcerp",timeout=1200)
        print("PASS: fresh isolated Frappe/ERPNext/CCPC site installed",flush=True)
        for key in ids:
            check(key,True)
        verify_old()
        # Transfer actual CSV only after isolation and app installation are proven.
        write_app("/tmp/ccpc-equipment-rehearsal.csv",raw)
        write_app("/tmp/ccpc_equipment_private_batch_rehearsal.py",harness_bytes)
        # Minimal fixture only: avoid Company.on_update creating accounts,
        # warehouses and regional defaults unrelated to this equipment test.
        seed = r'''
import csv
import frappe
from pathlib import Path
frappe.init(site="ccpc-equipment-rehearsal.localhost",sites_path=".")
try:
    assert frappe.conf.db_name=="ccpc_equipment_rehearsal"
    assert frappe.conf.db_host=="127.0.0.1"
    assert {p.name for p in Path("/sys/class/net").iterdir()}=={"lo"}
    frappe.connect()
    frappe.set_user("Administrator")
    assert frappe.db.sql("SELECT DATABASE()")[0][0]=="ccpc_equipment_rehearsal"
    assert not frappe.db.count("Equipment Registry")
    with open("/tmp/ccpc-equipment-rehearsal.csv",encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    company,department=next(iter({(r["Company"],r["Department"]) for r in rows}))
    abbr=department.rsplit(" - ",1)[1]
    assert len({(r["Company"],r["Department"]) for r in rows})==1
    assert not frappe.db.exists("Company",company)
    c=frappe.new_doc("Company")
    c.update({"name":company,"company_name":company,"abbr":abbr,
              "country":"Philippines","default_currency":"PHP","is_group":0})
    c.db_insert()
    assert not frappe.db.exists("Department",department)
    d=frappe.new_doc("Department")
    d.update({"name":department,"department_name":department.rsplit(" - ",1)[0],
              "company":company,"is_group":0,"disabled":0})
    d.db_insert()
    for section in sorted({r["Section"] for r in rows}):
        assert section.endswith(" - "+department)
        assert not frappe.db.exists("CCPC Section",section)
        s=frappe.get_doc({"doctype":"CCPC Section","section_name":section[:-(len(department)+3)],
                          "department":department,"company":company,"disabled":0}).insert()
        assert s.name==section
    from ccpcerp.setup import ensure_equipment_import_permission
    ensure_equipment_import_permission()
    frappe.db.commit()
    print("PASS: minimal disposable Company/Department and ten native Sections")
finally:
    frappe.db.rollback()
    frappe.destroy()
'''
        log_app("fixtures",B+"/env/bin/python","-B","-",data=seed.encode(),cwd=B+"/sites")
        print("PASS: minimal organization fixtures; not accounting setup",flush=True)
        log_app("import",B+"/env/bin/python","-B","/tmp/ccpc_equipment_private_batch_rehearsal.py",
                "--approval","PRIVATE-DISPOSABLE-EQUIPMENT-111-ONLY","--sha256",args.sha256,
                "--csv","/tmp/ccpc-equipment-rehearsal.csv",cwd=B+"/sites",timeout=600)
        receipt=(work/"import.log").read_text()
        for marker in ("PASS: empty equipment baseline and all ten organizational links",
                       "PASS: 111 native payloads, no blocking warnings",
                       "PASS: 111 native success logs and 111 stored equipment records",
                       "PASS: 1998 imported fields reconciled",
                       "PASS: PRIVATE FULL-BATCH REHEARSAL"):
            need(any(line.startswith(marker) for line in receipt.splitlines()),"Missing native import receipt")
        for line in receipt.splitlines():
            if line.startswith("PASS: ") and any(line.startswith(m) for m in (
                "PASS: empty equipment baseline","PASS: 111 native payloads",
                "PASS: 111 native success logs","PASS: 1998 imported fields",
                "PASS: PRIVATE FULL-BATCH REHEARSAL")):
                print(line,flush=True)
        verify_old()
        need(live_snapshot()==before,"Live DEVELOPMENT equipment changed")
        print("PASS: live DEVELOPMENT 17-record full snapshot unchanged",flush=True)
        print("PASS: existing container identities unchanged",flush=True)
    except Exception as e:
        with (work/"primary-error.txt").open("x") as f:
            f.write(type(e).__name__ + (": "+str(e) if type(e) is RuntimeError else "")+"\n")
        print("PRIMARY STOP:", type(e).__name__ + (": "+str(e) if type(e) is RuntimeError else ""), file=sys.stderr, flush=True)
        raise
    finally:
        # Never delete anything. Stop only fresh, recorded exact IDs in order;
        # if a guard fails, retain state and require operator review.
        for key in ("queue","cache","db","app"):
            if key in ids:
                o=inspect(ids[key])
                if o["State"]["Running"]:
                    check(key,True)
                    out("stop","--timeout","60",ids[key],timeout=90)
        verify_old()
        need(live_snapshot()==before,"Live DEVELOPMENT equipment changed")
        print("HOLD: private lab objects and logs retained, no deletion",flush=True)


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--approval",required=True)
    ap.add_argument("--csv",required=True,type=Path)
    ap.add_argument("--sha256",required=True)
    ap.add_argument("--harness",required=True,type=Path)
    args=ap.parse_args()
    os.umask(0o077)
    try:
        run(args)
    except Exception as e:
        # Do not expose raw CSV values, private paths, credentials or commands.
        print("STOP:",type(e).__name__ + (": "+str(e) if type(e) is RuntimeError else ""),
              file=sys.stderr)
        sys.exit(1)


if __name__=="__main__":
    main()
