"""Step 8C: review-only init-aware lifecycle and replacement equivalence.

No CLI, Docker mutation, enrolment or live scheduler. Historical one-time
capture remains unchanged. A new target must be separately enrolled; the
legacy active_target.probe is intentionally not compatible with replacement.
"""
import hashlib
import json
from pathlib import Path
import re

import active_target as target
from hold_resume import APPS, DOCKER, signal_plan
from signal_lifecycle import config_fingerprint
from verified_lifecycle import LIVE_IMAGE, LIVE_PROFILES

WEBSOCKET = "websocket"
NODE = Path(LIVE_PROFILES[WEBSOCKET][1])
EXIT = {"backend": (0,), "frontend": (0,), "websocket": (0, 143)}


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def stop_command(ids, name):
    signal_plan(ids, name)
    if name == "frontend":
        return DOCKER + ("exec", ids[name], "nginx", "-s", "quit")
    return DOCKER + ("kill", "--signal=TERM", ids[name])


def acceptable_exit(state, name):
    need(name in EXIT and state["Running"] is False and state["Paused"] is False
         and state["OOMKilled"] is False and not state["Error"]
         and state["ExitCode"] in EXIT[name], "Unexpected recurring exit; no escalation")


def stable_bytes(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def replacement_profile(o, init):
    """Compare full immutable launch settings privately, excluding only
    automatic container hostname/endpoint identities and the deliberate Init
    change. Unknown differences stop review; not a docker-create generator.
    """
    cid = o["Id"]
    need(re.fullmatch("[0-9a-f]{64}", cid) is not None and o["Image"] == LIVE_IMAGE,
         "Unexpected candidate image/identity")
    hc = dict(o["HostConfig"])
    need((hc.get("Init") is True) if init else (hc.get("Init") in (None, False)),
         "Unexpected init mode")
    need(hc.get("Privileged") is False and not hc.get("PortBindings")
         and not hc.get("PublishAllPorts") and hc["RestartPolicy"]["Name"] == "no"
         and hc.get("NetworkMode") == target.NET, "Unexpected host launch settings")
    hc.pop("Init", None)
    cfg = dict(o["Config"])
    config_fingerprint(o, WEBSOCKET)
    need(cfg["User"] == "1000:1000" and cfg["WorkingDir"] == target.BENCH,
         "Unexpected websocket user/workdir")
    if cfg.get("Hostname") == cid[:12]:
        cfg["Hostname"] = "<automatic>"
    nets = o["NetworkSettings"]["Networks"]
    need(set(nets) == {target.NET}, "Unexpected websocket network")
    n = nets[target.NET]
    need(not (n.get("IPAMConfig") or {}).get("IPv4Address")
         and not (n.get("IPAMConfig") or {}).get("IPv6Address"),
         "Static websocket address requires separate review")
    endpoints = {k: n.get(k) for k in
                 ("NetworkID", "IPAMConfig", "Links", "DriverOpts", "GwPriority")}
    endpoints["Aliases"] = sorted(x for x in (n.get("Aliases") or [])
                                  if x not in (cid, cid[:12]))
    mounts = sorted(o["Mounts"], key=stable_bytes)
    need(len(mounts) == 2 and {(m.get("Name"), m["Destination"], m["RW"], m["Type"])
         for m in mounts} == {(target.PREFIX+"_sites", target.BENCH+"/sites", True, "volume"),
                             (target.PREFIX+"_logs", target.BENCH+"/logs", True, "volume")},
         "Unexpected websocket mounts")
    return hashlib.sha256(stable_bytes([o["Image"], cfg, hc, mounts, endpoints])).hexdigest()


def compare_replacement(original, candidate, record):
    """Before/after inspect comparison; never authorize creation or reversal."""
    old = record["services"][WEBSOCKET]["id"]
    new = candidate["Id"]
    need(original["Id"] == old and new != old
         and original["Name"] == candidate["Name"] == "/"+target.PREFIX+"-websocket",
         "Wrong replacement identity")
    need(target.identity(original, WEBSOCKET, old, original["State"]["Running"])
         == record["services"][WEBSOCKET], "Original enrollment differs")
    target.identity(candidate, WEBSOCKET, new, candidate["State"]["Running"])
    need(replacement_profile(original, False) == replacement_profile(candidate, True),
         "Replacement differs beyond init and automatic identities")
    return {"old_id": old, "new_id": new, "profile": replacement_profile(candidate, True),
            "action": "REVIEW_REENROLLMENT", "authorized": False}


def init_snapshot(cid, record, inspected, proc=Path("/proc")):
    """Read-only double snapshot of Docker init and exact Node child.

    inspected(cid) must query the enrolled local daemon, not cached data.
    record must be the NEW enrollment; proof of adoption remains separate.
    """
    need(record["services"][WEBSOCKET]["id"] == cid, "Wrong enrolled websocket")
    def once():
        o = inspected(cid)
        need(target.identity(o, WEBSOCKET, cid) == record["services"][WEBSOCKET]
             and o["HostConfig"].get("Init") is True
             and o["Image"] == LIVE_IMAGE
             and config_fingerprint(o, WEBSOCKET) == LIVE_PROFILES[WEBSOCKET][0],
             "Websocket init/runtime mismatch")
        pid = o["State"]["Pid"]
        need(type(pid) is int and pid > 1, "Invalid init PID")
        p = proc / str(pid)
        need((p/"exe").readlink().name == "docker-init", "Unexpected init executable")
        children = (p/"task"/str(pid)/"children").read_text().split()
        need(len(children) == 1 and children[0].isdecimal() and int(children[0]) != pid,
             "Unexpected init children")
        c = proc / children[0]
        def fields(path):
            return dict(l.split(":",1) for l in (path/"status").read_text().splitlines() if ":" in l)
        a,b = fields(p),fields(c)
        need(a.get("NSpid","").split()[-1:] == ["1"]
             and b.get("NSpid","").split()[-1:] not in ([],["1"])
             and b.get("PPid","").strip() == str(pid), "Unexpected PID namespace/parent")
        need((c/"exe").readlink() == NODE
             and hashlib.sha256((c/"cmdline").read_bytes()).hexdigest() == LIVE_PROFILES[WEBSOCKET][2],
             "Unexpected Node executable/arguments")
        ticks = lambda q: int((q/"stat").read_text().rsplit(")",1)[1].split()[19])
        return (pid,o["State"]["StartedAt"],ticks(p),int(children[0]),ticks(c),
                replacement_profile(o, True))
    first = once()
    need(once() == first, "Init/Node identity changed")
    return first


def recovery_decision(states, expected_stopped, ingress, boundary_released,
                      pending=None, local_verified=False, public_verified=False):
    """Conservative recurring recovery intent; no command or approval.

    A known stopped service can be resumed only after independent release of
    both barriers. An attempted-but-unconfirmed operation always needs
    inspection, never replay. Publication failure must not close live ingress.
    """
    need(set(states) == set(APPS) and ingress in ("active","inactive")
         and type(boundary_released) is bool and type(local_verified) is bool
         and type(public_verified) is bool, "Incomplete recovery evidence")
    need(all(type(states[n]["Running"]) is bool and states[n]["Paused"] is False for n in APPS),
         "Unknown or paused application state")
    stopped = tuple(n for n in reversed(APPS) if not states[n]["Running"])
    need(stopped == tuple(reversed(APPS))[:len(stopped)], "Unexpected stop order")
    if pending is not None:
        need(pending in {"hold","stop","capture","release","start","reopen"}, "Unknown attempted phase")
        return {"action":"INSPECT_PENDING_"+pending.upper(),"start":(),"authorized":False}
    need(stopped == tuple(expected_stopped), "Journal/live state mismatch")
    for n in stopped:
        acceptable_exit(states[n],n)
    if not boundary_released:
        return {"action":"VERIFY_BARRIER_RELEASE","start":(),"authorized":False}
    if ingress == "active":
        need(not stopped and public_verified, "Unverified open ingress")
        return {"action":"REVIEW_PUBLICATION_ONLY" if local_verified else "NO_CAPTURE_REPLAY",
                "start":(),"authorized":False}
    return {"action":"REVIEW_SAME_ID_RESUME","start":tuple(n for n in APPS if n in stopped),
            "authorized":False}
