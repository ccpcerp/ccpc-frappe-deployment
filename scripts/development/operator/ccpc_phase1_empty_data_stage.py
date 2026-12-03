#!/usr/bin/env python3
"""Review candidate empty data-stage only. No original data access or app startup.
Default is read-only preflight. Creation requires separately authorized invocation.
Never rerun a partially completed creation; preserve resources for diagnosis.
"""
import argparse
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import time

BASE = Path("/var/lib/ccpc-phase1-private")
PLANNER_BLOB = "d0251f7065d355a6865a5bf2a802bdca3a570f9a"
OLD = "ccpc_prod_erpnext-"
OLD_IMAGE = "sha256:4580454f7c43dd7c97b41f2fa1ac59b468e7d07759217a2e38e7ee711ee651d8"
APP_IMAGE = "sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c"
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def call(args, label, timeout=60, stdin=None):
    p = subprocess.run(args, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout, check=False)
    require(p.returncode == 0, label + " failed")
    return p.stdout.decode("utf-8").strip()


def docker(*args, timeout=60, stdin=None):
    return call((*DOCKER, *args), "Docker " + args[0], timeout, stdin)


def load_planner():
    # Do not import unverified adjacent Python source.
    p = Path(__file__).resolve().with_name("ccpc_phase1_data_plan.py")
    b = p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest() == PLANNER_BLOB,
            "Planner source identity mismatch")
    ns = {"__name__": "verified_planner"}
    exec(compile(b, str(p), "exec"), ns)
    return ns


def inspect_container(name):
    return json.loads(docker("container", "inspect", name))[0]


def snapshot():
    ids = docker("ps", "-q", "--no-trunc").splitlines()
    return {i: (c["Name"], c["Image"], c["State"]["StartedAt"], c["State"]["Running"])
            for i in ids for c in [inspect_container(i)]}


def unchanged(before):
    current = snapshot()
    require(all(current.get(i) == state for i, state in before.items()),
            "An existing running container changed")


def existing_networks():
    ids = docker("network", "ls", "-q", "--no-trunc").splitlines()
    return json.loads(docker("network", "inspect", *ids))


def ranges(networks):
    return [ipaddress.ip_network(c["Subnet"], strict=False)
            for n in networks for c in (n.get("IPAM", {}).get("Config") or []) if c.get("Subnet")]


def check_network(n, prior_ranges):
    require(n["Driver"] == "bridge" and n["Internal"] and not n.get("EnableIPv6"),
            "Unexpected candidate network properties")
    nets = ranges([n])
    require(len(nets) == 1 and nets[0].version == 4, "Expected one candidate IPv4 subnet")
    require(not any(x.version == 4 and nets[0].overlaps(x) for x in prior_ranges),
            "Candidate network overlaps existing subnet")


def preflight(p):
    require(socket.gethostname().split(".")[0] == "ccpcerp-prod", "Wrong hostname")
    require(os.geteuid() == 0 and os.environ.get("SUDO_USER") == "ccpcadmin",
            "Require original authorized operator via sudo")
    require(stat.S_ISSOCK(os.stat("/var/run/docker.sock").st_mode), "Missing local Docker socket")
    require(docker("info", "--format", "{{.Name}}").split(".")[0] == "ccpcerp-prod",
            "Unexpected Docker daemon hostname")
    avail = int(re.search(r"^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1])
    require(avail >= 6 * 1024 * 1024, "Less than 6 GiB available memory")
    fs = os.statvfs(docker("info", "--format", "{{.DockerRootDir}}"))
    require(fs.f_bavail * fs.f_frsize >= 20 * 1024**3, "Less than 20 GiB Docker storage")
    before = snapshot()
    expected_rehearsal = {"ccpc_a3_restore_drill_20261112-" + suffix for suffix in (
        "frontend-completion1-1", "websocket-completion1-1", "backend-recovery1-1",
        "redis-queue-1", "redis-cache-1", "db-1")}
    expected_rehearsal.update(prefix + "-" + service + "-1"
        for prefix in ("ccpc_full_acceptance_20261107", "ccpc_restore_rehearsal_20261107")
        for service in ("redis-cache", "redis-queue", "db"))
    require(expected_rehearsal <= {state[0].lstrip("/") for state in before.values()},
            "Existing rehearsal container inventory changed")
    images = {"backend": OLD_IMAGE, "frontend": OLD_IMAGE, "websocket": OLD_IMAGE,
              "db": p["DB_IMAGE"], "redis-cache": p["REDIS_IMAGE"], "redis-queue": p["REDIS_IMAGE"]}
    old_mounts = {
        "backend": {"ccpc_prod_erpnext_sites", "ccpc_prod_erpnext_logs"},
        "frontend": {"ccpc_prod_erpnext_sites", "ccpc_prod_erpnext_logs"},
        "websocket": {"ccpc_prod_erpnext_sites", "ccpc_prod_erpnext_logs"},
        "db": {"ccpc_prod_erpnext_db-data"}, "redis-cache": set(),
        "redis-queue": {"ccpc_prod_erpnext_redis-queue-data"},
    }
    for service, image in images.items():
        c = inspect_container(OLD + service + "-1")
        require(c["State"]["Running"] and c["Image"] == image, "Original service mismatch: " + service)
        require({m["Name"] for m in c["Mounts"] if m["Type"] == "volume"} == old_mounts[service],
                "Original volume mismatch: " + service)
        require(set(c["NetworkSettings"]["Networks"]) == {"ccpc_prod_erpnext_default"},
                "Original network mismatch: " + service)
    for image, cmd in ((p["DB_IMAGE"], ["mariadbd"]), (p["REDIS_IMAGE"], ["redis-server"])):
        i = json.loads(docker("image", "inspect", image))[0]
        require(i["Id"] == image and i["Config"]["Entrypoint"] == ["docker-entrypoint.sh"]
                and i["Config"]["Cmd"] == cmd, "Data image metadata changed")
    require(docker("image", "inspect", "--format", "{{.Id}}", APP_IMAGE) == APP_IMAGE,
            "Candidate image missing")
    names = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    volumes = docker("volume", "ls", "-q").splitlines()
    networks = existing_networks()
    require(not any(n.startswith(p["PREFIX"]) for n in names + volumes + [n["Name"] for n in networks]),
            "Existing candidate objects; do not retry or reuse")
    routes = json.loads(call(("ip", "-j", "-4", "route", "show", "table", "all"), "Route inventory"))
    route_ranges = [ipaddress.ip_network(x["dst"], strict=False) for x in routes
                    if x.get("dst") and x["dst"] != "default"]
    unchanged(before)
    print("PASS: Host, original services/volumes, pinned images, capacity and unused candidate names", flush=True)
    return before, ranges(networks) + route_ranges


def create_empty(p):
    # Verify the host and original inventory before creating even a private directory.
    preflight(p)
    BASE.mkdir(mode=0o700, exist_ok=True)
    b = BASE.lstat()
    require(stat.S_ISDIR(b.st_mode) and b.st_uid == 0 and stat.S_IMODE(b.st_mode) == 0o700,
            "Unsafe private parent directory")
    lock = os.open(BASE / "creation.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before, prior_ranges = preflight(p)
        require(not any(BASE.glob("run-*")), "Prior private run exists; preserve it")
        run = BASE / ("run-" + secrets.token_hex(8))
        run.mkdir(mode=0o700)
        (run / "before.json").write_text(json.dumps(before))
        secret = run / "mariadb-root-password"
        with secret.open("x") as f:
            f.write(secrets.token_hex(32))
        secret.chmod(0o444)  # protected by root-only parents; container entrypoint can read
        label = "ccpc.run=" + run.name
        print("Private run:", run, flush=True)
        commands = p["plan"](str(secret))
        def checked_labels(obj):
            return obj.get("Labels", {}).get("ccpc.run") == run.name
        for i, cmd in enumerate(commands):
            argv = list(cmd[1:])
            argv[2:2] = ["--label", label]
            docker(*argv)
            if i == 0:
                n = json.loads(docker("network", "inspect", p["NETWORK"]))[0]
                require(checked_labels(n), "Candidate network label mismatch")
                check_network(n, prior_ranges)
            if 1 <= i <= 4:
                v = json.loads(docker("volume", "inspect", cmd[-1]))[0]
                require(checked_labels(v) and v["Driver"] == "local" and not v.get("Options"),
                        "Candidate volume mismatch")
        ids = {}
        for s in ("db", "redis-cache", "redis-queue"):
            c = inspect_container(p["PREFIX"] + "-" + s)
            expected_volumes = {"db": {p["VOLUMES"][0]}, "redis-cache": set(),
                                "redis-queue": {p["VOLUMES"][1]}}[s]
            require(c["Config"]["Labels"].get("ccpc.run") == run.name, "Candidate container label mismatch")
            require(not c["State"]["Running"] and c["HostConfig"]["RestartPolicy"]["Name"] == "no",
                    "Unexpected candidate lifecycle state")
            require(c["Image"] == (p["DB_IMAGE"] if s == "db" else p["REDIS_IMAGE"]), "Candidate image mismatch")
            require(set(c["NetworkSettings"]["Networks"]) == {p["NETWORK"]}, "Candidate network mismatch")
            require(not c["HostConfig"].get("PortBindings") and not c["HostConfig"]["Privileged"],
                    "Unexpected candidate access")
            require({m["Name"] for m in c["Mounts"] if m["Type"] == "volume"} == expected_volumes,
                    "Unexpected candidate volume")
            require({m["Destination"] for m in c["Mounts"] if m["Type"] == "bind"}
                    == ({"/run/secrets/mariadb-root-password"} if s == "db" else set()), "Unexpected bind mount")
            require(all(not m["RW"] and m["Source"] == str(secret) for m in c["Mounts"] if m["Type"] == "bind"),
                    "Invalid candidate secret mount")
            ids[s] = c["Id"]
        (run / "candidate-ids.json").write_text(json.dumps(ids))
        unchanged(before)
        for s in ("db", "redis-cache", "redis-queue"):
            docker("start", ids[s])
        sql = "SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');"
        ready = False
        for _ in range(90):
            try:
                docker("exec", ids["db"], "healthcheck.sh", "--connect", "--innodb_initialized")
                out = docker("exec", ids["db"], "sh", "-c",
                             'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb --protocol=socket -uroot -Nse "$1"',
                             "sh", sql)
                ready = out.splitlines() == ["OFF", "0"]
            except (RuntimeError, subprocess.TimeoutExpired):
                ready = False
            if ready:
                break
            time.sleep(2)
        require(ready, "Fresh database did not pass health/empty-schema checks")
        for s, aof in (("redis-cache", "no"), ("redis-queue", "yes")):
            require(docker("exec", ids[s], "redis-cli", "PING") == "PONG", "Redis health failed")
            out = docker("exec", ids[s], "redis-cli", "CONFIG", "GET", "port", "appendonly").splitlines()
            require(dict(zip(out[::2], out[1::2])) == {"port": "6379", "appendonly": aof},
                    "Redis persistence/port mismatch")
        unchanged(before)
        (run / "empty-stage.pass").touch(exist_ok=False)
        print("PASS: EMPTY CANDIDATE DATA SERVICES; previous running containers unchanged")
        print("HOLD: No site restore, migration, application startup or ingress change")
    finally:
        os.close(lock)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("self-test", "preflight", "create-empty"))
    parser.add_argument("--approval")
    args = parser.parse_args()
    try:
        p = load_planner()
        if args.mode == "self-test":
            p["self_test"]()
            check_network({"Driver": "bridge", "Internal": True, "IPAM": {"Config": [{"Subnet": "172.31.0.0/24"}]}},
                          [ipaddress.ip_network("172.20.0.0/16")])
            try:
                check_network({"Driver": "bridge", "Internal": True, "IPAM": {"Config": [{"Subnet": "172.20.0.0/24"}]}},
                              [ipaddress.ip_network("172.20.0.0/16")])
            except RuntimeError:
                print("PASS: Network overlap rejection (synthetic)")
            else:
                raise RuntimeError("Overlap accepted")
            return
        if args.mode == "preflight":
            preflight(p)
            print("HOLD: Read-only preflight; no candidate resources created")
            return
        require(args.approval == "EMPTY-DATA-SERVICES-ONLY", "Separate explicit operator approval required")
        create_empty(p)
    except Exception as exc:
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__,
              "; preserve any created objects, do not retry", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
