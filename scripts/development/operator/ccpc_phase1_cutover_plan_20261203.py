#!/usr/bin/env python3
"""Non-executing cutover/rollback command planner for the observed Phase 1 pilot.
No subprocess, Docker API, network or filesystem writes. NOT a deployment script.
"""
import argparse
import shlex

NET = "ccpc_prod_erpnext_default"
PREFIX = "ccpc_prod_erpnext-"
OLD = "sha256:4580454f7c43dd7c97b41f2fa1ac59b468e7d07759217a2e38e7ee711ee651d8"
NEW = "sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c"
BENCH = "/home/frappe/frappe-bench"
SERVICES = {
    "backend": ("172.20.0.5", ("GUNICORN_WORKERS=2", "GUNICORN_THREADS=4"), ("start.sh",)),
    "websocket": ("172.20.0.6", (), ("node", BENCH + "/apps/frappe/socketio.js")),
    "frontend": ("172.20.0.7", ("BACKEND=backend:8000", "SOCKETIO=websocket:9000", "FRAPPE_SITE_NAME_HEADER=ccpcerp.local"), ("nginx-entrypoint.sh",)),
}
START = tuple(SERVICES)
STOP = tuple(reversed(START))

def name(service):
    return PREFIX + service + "-1"

def held(service):
    return name(service) + "-prephase1"

def candidate(service):
    return name(service) + "-phase1-held"

def create(service):
    ip, env, cmd = SERVICES[service]
    args = ["docker", "create", "--pull=never", "--platform=linux/amd64",
            "--name", name(service), "--network", NET, "--ip", ip,
            "--network-alias", service, "--user", "1000:1000",
            "--workdir", BENCH, "--restart", "no"]
    for volume, target in (("sites", "sites"), ("logs", "logs")):
        args += ["--mount", "type=volume,src=ccpc_prod_erpnext_" + volume + ",dst=" + BENCH + "/" + target]
    for var in env:
        args += ["--env", var]
    return tuple(args + ["--entrypoint", "/usr/local/bin/entrypoint.sh", NEW, *cmd])

def replacement_plan():
    return [
        ("HOLD", "Separate live approval; record actual container identities/config and verified recovery point; quiesce ingress and all writers before STOP."),
        ("CMD", ("systemctl", "stop", "ccpc-erpnext-upstream.socket", "ccpc-erpnext-upstream.service")),
        ("HOLD", "Verify listener closed, no direct ingress or other writers; retain Caddy and original maintenance/scheduler flags."),
        *[("CMD", ("docker", "stop", "--time", "60", name(s))) for s in STOP],
        ("HOLD", "Verify app containers stopped and database idle. Obtain fresh consistent DB/site/config backup and independent NAS readback; verify local rollback checkpoint. No migration without recovery acceptance."),
        *[("CMD", ("docker", "rename", name(s), held(s))) for s in STOP],
        ("HOLD", "Verify old endpoints and aliases absent before assigning static IPs; if endpoint persists, stop for reviewed disconnect procedure. Old containers and image retained."),
        ("HOLD", "Set and verify maintenance/scheduler hold with ingress closed. Native candidate migration once, private log and attempt marker; exact migration command requires verified live site/DB/mount preconditions."),
        *[item for s in START for item in (
            ("CMD", create(s)),
            ("CMD", ("docker", "start", name(s))),
            ("HOLD", "Verify " + s + " identity, state and readiness before starting next service; avoid shared assets symlink race."))],
        ("HOLD", "Verify actual site, database and candidate, financial/master invariants, assets and local HTTP; user ingress remains closed. Separate approval for workers, scheduler and operational release."),
    ]

def rollback_plan():
    return [
        ("HOLD", "Separate rollback approval; ingress closed and all writers stopped. Determine whether migration was attempted. If attempted or state uncertain, require matching pre-cutover DB/site/config restore and independent reconciliation BEFORE old app startup. Do not overwrite or discard migrated data; preserve forensic/recovery copy."),
        *[("CMD", ("docker", "stop", "--time", "60", name(s))) for s in STOP],
        *[("CMD", ("docker", "rename", name(s), candidate(s))) for s in STOP],
        ("HOLD", "Check candidate endpoints/aliases absent; retain stopped candidate containers. Conditional handling of partial cutover is manual using saved identities, never blindly execute this full-state plan."),
        *[("CMD", ("docker", "rename", held(s), name(s))) for s in START],
        ("HOLD", "Verify old image and original network/alias/IP assignments, recover original maintenance/scheduler flags only from saved state. If any network endpoint/identity differs, stop and review."),
        *[item for s in START for item in (
            ("CMD", ("docker", "start", name(s))),
            ("HOLD", "Verify original " + s + " readiness and correct IP; sequential startup only."))],
        ("HOLD", "Verify restored DB/site/credential/attachment and local HTTP against old release. Start proxy socket only after separate owner acceptance; do not reopen ingress automatically."),
    ]

def self_test():
    assert START == ("backend", "websocket", "frontend")
    assert STOP == ("frontend", "websocket", "backend")
    assert len({name(s) for s in START}) == 3
    for s in START:
        args = create(s)
        assert args[:3] == ("docker", "create", "--pull=never")
        assert args[args.index("--ip")+1] == SERVICES[s][0]
        assert args[args.index("--network-alias")+1] == s
        assert args[args.index("--network")+1] == NET
        assert args[args.index("--name")+1] == name(s)
        assert args[-len(SERVICES[s][2])-1] == NEW
        assert len([a for a in args if a.startswith("type=volume,")]) == 2
        assert not set(args).intersection({"--privileged", "--publish", "-p", "--network=host"})
    for plan in (replacement_plan(), rollback_plan()):
        cmds = [item for kind, item in plan if kind == "CMD"]
        assert all(cmd[0] in {"docker", "systemctl"} for cmd in cmds)
        assert all(not set(cmd).intersection({"rm", "prune", "down", "restore", "migrate"}) for cmd in cmds)
        assert plan[0][0] == "HOLD" and plan[-1][0] == "HOLD"
    print("PASS: Pure command-plan invariants (not Docker runtime tests)")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("cutover-plan", "rollback-plan", "self-test"))
    mode = parser.parse_args().mode
    if mode == "self-test":
        self_test()
        return
    print("DRAFT ONLY — DO NOT EXECUTE; no live authorization or runtime validation")
    for kind, item in (replacement_plan() if mode == "cutover-plan" else rollback_plan()):
        print("HOLD: " + item if kind == "HOLD" else "PROPOSED: " + shlex.join(item))

if __name__ == "__main__":
    main()
