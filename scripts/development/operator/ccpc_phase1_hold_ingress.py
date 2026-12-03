#!/usr/bin/env python3
"""Hold original ingress and three app services only after explicit approval.
Never restarts, renames or removes any service. Preserve partial state on failure.
No backup, migration or candidate application startup.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time

CAPTURE_BLOB = "5d5cfe9f24a77776c8b57defbb398c3322c4384e"
RUN = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
OLD = "ccpc_prod_erpnext-"
NET = "ccpc_prod_erpnext_default"
UNITS = ("ccpc-erpnext-upstream.socket", "ccpc-erpnext-upstream.service")
ORDER = ("frontend", "websocket", "backend")


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def load():
    p = Path(__file__).resolve().with_name("ccpc_phase1_capture_backup.py")
    b = p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest() == CAPTURE_BLOB,
            "Capture script identity mismatch")
    ns = {"__name__": "verified_capture", "__file__": str(p)}
    exec(compile(b, str(p), "exec"), ns)
    return ns


def select_apps(before):
    names = {OLD + s + "-1" for s in ORDER}
    apps = {state[0].lstrip("/"): cid for cid, state in before.items()
            if state[0].lstrip("/") in names}
    require(set(apps) == names, "Original app identities missing")
    return [apps[OLD + s + "-1"] for s in ORDER]


def preflight(c):
    require(c["socket"].gethostname().split(".")[0] == "ccpcerp-prod" and os.geteuid() == 0
            and os.environ.get("SUDO_USER") == "ccpcadmin", "Wrong host/operator")
    docker, inspect, output, sql = (c[k] for k in ("docker", "inspect", "output", "sql"))
    require(docker("info", "--format", "{{.Name}}").split(".")[0] == "ccpcerp-prod", "Wrong daemon")
    for p in (RUN.parent, RUN):
        s = p.lstat()
        require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and stat.S_IMODE(s.st_mode) == 0o700,
                "Invalid private run directory")
    require((RUN / "empty-stage.pass").is_file(), "Missing empty-data stage")
    require(not (RUN / "maintenance-attempt.json").exists() and not (RUN / "fresh-backup").exists(),
            "Prior maintenance/capture attempt exists")
    before = json.loads((RUN / "before.json").read_text())
    new = json.loads((RUN / "candidate-ids.json").read_text())
    require(set(new) == {"db", "redis-cache", "redis-queue"}, "Missing candidate data identities")
    apps = select_apps(before)
    require(len(before) == 18 and set(docker("ps", "-q", "--no-trunc").splitlines()) == set(before) | set(new.values()),
            "Running inventory changed")
    for cid, state in before.items():
        obj = inspect(cid)
        require((obj["Name"], obj["Image"], obj["State"]["StartedAt"], obj["State"]["Running"]) == tuple(state),
                "Original service identity changed")
        if cid in apps:
            require(not obj["HostConfig"].get("PortBindings") and not obj["HostConfig"]["Privileged"],
                    "Unexpected original app access")
    for name, cid in new.items():
        obj = inspect(cid)
        require(obj["State"]["Running"] and obj["Name"] == "/ccpc_phase1_20261203-" + name
                and set(obj["NetworkSettings"]["Networks"]) == {"ccpc_phase1_20261203_data"},
                "Candidate data state changed")
    network = json.loads(docker("network", "inspect", NET))[0]
    require(network["Internal"] and {x["Name"] for x in network["Containers"].values()} ==
            {OLD + s + "-1" for s in ("db", "redis-cache", "redis-queue", *ORDER)},
            "Unexpected original network membership")
    states = {u: output(("systemctl", "show", "-p", "ActiveState", "--value", u)) for u in UNITS}
    require(states[UNITS[0]] == "active" and states[UNITS[1]] in ("active", "inactive"),
            "Unexpected original proxy state")
    require(output(("systemctl", "is-active", "caddy")) == "active", "Caddy not active")
    require(sql("SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND<>'Daemon';").splitlines() ==
            ["OFF", "0", "0"], "DB not idle")
    for pattern in ("rq:queue:*", "rq:wip:*", "rq:deferred:*", "rq:scheduled:*"):
        redis = OLD + "redis-queue-1"
        for key in docker("exec", redis, "redis-cli", "--scan", "--pattern", pattern).splitlines():
            kind = docker("exec", redis, "redis-cli", "TYPE", key)
            require(kind in ("none", "list", "zset", "set"), "Unexpected queue key type")
            if kind != "none":
                require(docker("exec", redis, "redis-cli", {"list":"LLEN","zset":"ZCARD","set":"SCARD"}[kind], key) == "0",
                        "Queue not empty")
    print("PASS: Exact original/candidate inventory, proxy and idle database/queue", flush=True)
    return apps, states


def hold(c):
    apps, states = preflight(c)
    lock = os.open(RUN / "maintenance.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        apps, states = preflight(c)
        with (RUN / "maintenance-attempt.json").open("x") as f:
            json.dump({"app_stop_order": apps, "proxy_states": states}, f)
            f.flush()
            os.fsync(f.fileno())
        output, docker, inspect = (c[k] for k in ("output", "docker", "inspect"))
        output(("systemctl", "stop", *UNITS))
        for u in UNITS:
            require(output(("systemctl", "show", "-p", "ActiveState", "--value", u)) == "inactive",
                    "Proxy did not stop")
        print("PASS: Ingress proxy held", flush=True)
        # Operator must have arranged a no-writer window; graceful stop closes existing HTTP/websocket
        # sessions. No claim that an arbitrary sleep proves request drain.
        for cid in apps:
            docker("stop", "--time", "45", cid)
            obj = inspect(cid)
            require(not obj["State"]["Running"] and obj["State"]["ExitCode"] != 137,
                    "Original app stop failed or forced kill; HOLD")
        c["check_quiet"]()
        (RUN / "maintenance-held.pass").touch(exist_ok=False)
        print("PASS: Original apps stopped; database/Redis and recovery services preserved")
        print("HOLD: Ingress closed; no backup or migration executed")
    finally:
        os.close(lock)


def self_test():
    fake = {"id-" + s: ["/" + OLD + s + "-1", "image", "time", True] for s in ORDER}
    require(select_apps(fake) == ["id-frontend", "id-websocket", "id-backend"], "Bad stop order")
    try:
        select_apps({"unrelated": ["/unrelated", "image", "time", True]})
    except RuntimeError:
        pass
    else:
        raise RuntimeError("Unrelated identity accepted")
    print("PASS: Exact stop order and missing-identity rejection (synthetic only)")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("self-test", "preflight", "hold"))
    parser.add_argument("--approval")
    args = parser.parse_args()
    try:
        c = load()
        if args.mode == "self-test":
            self_test()
        elif args.mode == "preflight":
            preflight(c)
            print("HOLD: Read-only preflight; no services stopped")
        else:
            require(args.approval == "HOLD-ORIGINAL-INGRESS-FOR-BACKUP", "Explicit maintenance approval required")
            hold(c)
    except Exception as exc:
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__,
              "; preserve state; do not retry or reopen ingress automatically", file=sys.stderr)
        raise SystemExit(1)
