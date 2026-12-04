"""Read-only admitted target probe. Never stop, start, mount, save or enroll.

Returns a private candidate record to the caller; CLI prints status only.
A matching probe does not prove absence of external writers or authorize hold.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess

RUN = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
PREFIX = "ccpc_phase1_20261203"
NET = PREFIX + "_data"
BENCH = "/home/frappe/frappe-bench"
SITE = "ccpcerp.local"
APPS = ("backend", "websocket", "frontend")
DATA = ("db", "redis-cache", "redis-queue")
D = ("docker", "--host", "unix:///var/run/docker.sock")
DB_IMAGE = "sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4"
APP_IMAGES = ("sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c",
              "sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3")
UNIT = Path("/etc/systemd/system/ccpc-erpnext-upstream.service")
DROP = UNIT.with_name(UNIT.name + ".d") / "90-ccpc-phase1.conf"
SOCKET = "ccpc-erpnext-upstream.socket"


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def command(args, data=None):
    p = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=30)
    need(p.returncode == 0, "Read-only command failed: " + args[0])
    return p.stdout.decode().strip()


def docker(*args):
    return command(D + args)


def prop(unit, key):
    return command(("systemctl", "show", unit, "-p", key, "--value"))


def trusted_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == 0
             and not s.st_mode & 0o022 and s.st_size <= 1024 * 1024,
             "Untrusted receipt or config")
        return f.read()


def private_dir(path):
    s = path.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0
         and stat.S_IMODE(s.st_mode) == 0o700, "Wrong private directory")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_ids(ids):
    need(set(ids) == set(APPS + DATA) and len(set(ids.values())) == 6
         and all(isinstance(x, str) and re.fullmatch("[0-9a-f]{64}", x)
                 for x in ids.values()), "Invalid active receipts")


def proxy_target(value):
    match = re.fullmatch(r"\{\s*path=(\S+)\s*;\s*argv\[\]=(.*?)\s*;.*\}", value)
    need(match is not None, "Unexpected proxy command")
    exe, argv = match.groups()
    need(exe in ("/lib/systemd/systemd-socket-proxyd", "/usr/lib/systemd/systemd-socket-proxyd")
         and argv.split() == [exe, "172.22.0.7:8080"], "Wrong active proxy destination")
    return exe


def identity(obj, name, cid, running=True):
    need(obj["Id"] == cid and obj["Name"] == "/" + PREFIX + "-" + name
         and obj["State"]["Running"] is running
         and obj["Config"]["Labels"].get("ccpc.run") == RUN.name
         and set(obj["NetworkSettings"]["Networks"]) == {NET}
         and not obj["HostConfig"].get("PortBindings")
         and not obj["HostConfig"]["Privileged"]
         and obj["HostConfig"]["RestartPolicy"]["Name"] == "no",
         "Active service identity/state mismatch: " + name)
    mounts = obj["Mounts"]
    if name in APPS:
        need(obj["Image"] in APP_IMAGES
             and obj["Config"]["User"] == "1000:1000"
             and obj["Config"]["WorkingDir"] == BENCH
             and not any(e.startswith(("FRAPPE_DB_", "FRAPPE_REDIS_"))
                         for e in obj["Config"]["Env"])
             and len(mounts) == 2
             and {(m.get("Name"), m["Destination"], m["RW"], m["Type"])
                  for m in mounts} ==
                 {(PREFIX + "_sites", BENCH + "/sites", True, "volume"),
                  (PREFIX + "_logs", BENCH + "/logs", True, "volume")},
             "Active app image or mounts changed: " + name)
    if name == "frontend":
        n = obj["NetworkSettings"]["Networks"][NET]
        need((n.get("IPAMConfig") or {}).get("IPv4Address") == "172.22.0.7"
             and (not running or n["IPAddress"] == "172.22.0.7"),
             "Active frontend address changed")
    if name == "db":
        need(obj["Image"] == DB_IMAGE and len(mounts) == 2
             and any(m["Type"] == "volume" and m["Name"] == PREFIX + "_db-data"
                     and m["Destination"] == "/var/lib/mysql" and m["RW"] for m in mounts)
             and any(m["Type"] == "bind" and m["Destination"] == "/run/secrets/mariadb-root-password"
                     and m["Source"] == str(RUN / "mariadb-root-password") and not m["RW"]
                     for m in mounts), "Active DB image or mounts changed")
    return {"id": cid, "image": obj["Image"],
            **({"started_at": obj["State"]["StartedAt"]} if name in DATA else {}),
            "mounts": sorted(mounts, key=lambda m: json.dumps(m, sort_keys=True))}


def site_config(common, site):
    cfg = dict(common, **site)
    need(cfg.get("db_host") == "phase1-db" and cfg.get("db_port") == 3306
         and cfg.get("db_type") == "mariadb"
         and cfg.get("redis_cache") == "redis://phase1-cache:6379"
         and cfg.get("redis_queue") == cfg.get("redis_socketio") == "redis://phase1-queue:6379"
         and cfg.get("maintenance_mode") == 0 and cfg.get("pause_scheduler") == 1
         and cfg.get("disable_scheduler") == 1
         and not cfg.get("db_socket") and not cfg.get("extra_config")
         and isinstance(cfg.get("encryption_key"), str) and cfg["encryption_key"]
         and isinstance(cfg.get("db_password"), str) and cfg["db_password"],
         "Unexpected active site configuration")
    schema = cfg.get("db_name")
    need(isinstance(schema, str) and re.fullmatch("[A-Za-z0-9_]{1,64}", schema),
         "Invalid active schema")
    return schema


def probe(stopped=(), ingress="active"):
    need(set(stopped) <= set(APPS) and len(set(stopped)) == len(stopped)
         and ingress in ("active", "inactive"), "Invalid probe state")
    need(os.geteuid() == 0 and os.environ.get("SUDO_USER") == "ccpcadmin"
         and socket.gethostname().split(".")[0] == "ccpcerp-prod",
         "Wrong production host/operator")
    need(docker("info", "--format", "{{.Name}}").split(".")[0] == "ccpcerp-prod",
         "Wrong local daemon")
    for p in (RUN.parent, RUN, RUN / "startup-attempt", RUN / "proxy-attempt"):
        private_dir(p)
    for p in ("proxy-attempt/PUBLIC_ADMISSION_ATTEMPTED", "proxy-attempt/PROXY_PING_PASS",
              "startup-attempt/APPS_STARTED_PASS", "migration-attempt/ACCOUNTING_PERMISSION_ACCEPTED"):
        trusted_file(RUN / p)
    ids = json.loads(trusted_file(RUN / "candidate-ids.json"))
    need(set(ids) == set(DATA), "Missing data receipts")
    ids.update({name: trusted_file(RUN / "startup-attempt" / (name + ".id")).decode().strip()
                for name in APPS})
    validate_ids(ids)
    records = {name: identity(json.loads(docker("inspect", cid))[0], name, cid, name not in stopped)
               for name, cid in ids.items()}
    net = json.loads(docker("network", "inspect", NET))[0]
    need(net["Internal"] and set(net["Containers"]) == {cid for name, cid in ids.items() if name not in stopped}
         and {v["Subnet"] for v in net["IPAM"]["Config"]} == {"172.22.0.0/16"},
         "Candidate network membership changed")
    # Original app writers must remain stopped. Never start them.
    before = json.loads(trusted_file(RUN / "before.json"))
    old = {state[0]: cid for cid, state in before.items()}
    for name in APPS:
        expected = "/ccpc_prod_erpnext-" + name + "-1"
        obj = json.loads(docker("inspect", old[expected]))[0]
        need(obj["Name"] == expected and obj["Id"] == old[expected]
             and not obj["State"]["Running"], "Original application not held")
    volumes = {}
    for suffix in ("sites", "logs", "db-data"):
        name = PREFIX + "_" + suffix
        v = json.loads(docker("volume", "inspect", name))[0]
        need(v["Name"] == name and v["Driver"] == "local" and not v.get("Options")
             and v["Labels"].get("ccpc.run") == RUN.name, "Wrong active volume")
        root = Path(v["Mountpoint"])
        need(root.is_absolute() and root.resolve() == root
             and stat.S_ISDIR(root.lstat().st_mode), "Unsafe active volume path")
        volumes[suffix] = str(root)
    # Detect other running Docker writers, including bind mounts of the protected trees.
    protected = [Path(p) for p in volumes.values()]
    for cid in docker("ps", "-q", "--no-trunc").splitlines():
        if cid in ids.values():
            continue
        obj = json.loads(docker("inspect", cid))[0]
        for m in obj["Mounts"]:
            p = Path(m["Source"]).resolve()
            need(not m.get("RW") or not any(p == root or p in root.parents or root in p.parents
                                           for root in protected), "Unexpected active volume writer")
    need(trusted_file(UNIT) == trusted_file(RUN / "proxy-attempt/original-unit")
         and trusted_file(DROP) == trusted_file(RUN / "proxy-attempt/expected-override"),
         "Proxy unit bytes changed")
    need(prop(UNIT.name, "FragmentPath") == str(UNIT)
         and prop(UNIT.name, "DropInPaths") == str(DROP)
         and prop(SOCKET, "DropInPaths") == ""
         and prop(SOCKET, "Listen") == "127.0.0.1:8080 (Stream)"
         and prop(SOCKET, "ActiveState") == ingress
         and (prop(UNIT.name, "ActiveState") in ("active", "inactive") if ingress == "active"
              else prop(UNIT.name, "ActiveState") == "inactive")
         and prop("caddy", "ActiveState") == "active"
         and prop(UNIT.name, "PrivateNetwork") == "no"
         and not any(prop(UNIT.name, k) for k in
                     ("NetworkNamespacePath", "IPAddressAllow", "IPAddressDeny")),
         "Unexpected active proxy state")
    proxy_target(prop(UNIT.name, "ExecStart"))
    # Configs are owned by the application user, not root; inspect privately,
    # only after verifying the exact host volume. No config bytes in stdout.
    sites = Path(volumes["sites"])
    for p in (sites / SITE, sites / SITE / "public", sites / SITE / "private",
              sites / SITE / "public/files", sites / SITE / "private/files"):
        need(stat.S_ISDIR(p.lstat().st_mode) and p.resolve() == p, "Invalid attachment path")
    def config(p):
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            s = os.fstat(f.fileno())
            need(stat.S_ISREG(s.st_mode) and s.st_uid in (0, 1000)
                 and not s.st_mode & 0o022 and s.st_size < 1024 * 1024,
                 "Unsafe site config")
            return json.load(f)
    common = config(sites / "common_site_config.json")
    site = config(sites / SITE / "site_config.json")
    schema = site_config(common, site)
    sql = ("SELECT @@event_scheduler; SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
           "WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');")
    actual = command(D + ("exec", "-i", ids["db"], "sh", "-c",
                          'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; '
                          'exec mariadb --protocol=socket -uroot --binary-mode -N'), sql.encode())
    need(actual == "OFF\n" + schema, "Unexpected DB schema or event scheduler")
    for name in ("redis-cache", "redis-queue"):
        need(docker("exec", ids[name], "redis-cli", "PING") == "PONG", "Redis unavailable")
    return {"schema": 1, "site": SITE, "run": RUN.name, "services": records,
            "volumes": volumes, "database": schema, "network_id": net["Id"],
            "config_sha256": digest(json.dumps([common, site], sort_keys=True).encode()),
            "proxy_unit_sha256": digest(trusted_file(UNIT)),
            "proxy_override_sha256": digest(trusted_file(DROP)),
            "release": "8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2",
            "department_repair": "candidate-only applied; independent restore required"}


if __name__ == "__main__":
    try:
        probe()
        print("PASS: Active six service identities, original apps held, exact network, volumes, proxy and DB/Redis configuration")
        print("HOLD: Read-only probe only; no enrollment, maintenance, backup or NAS operation")
    except Exception as exc:
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)
        raise SystemExit(1)
