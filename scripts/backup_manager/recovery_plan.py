"""Read-only journal/state reconciliation; never issues a service command.

A plan is not permission to execute it. Caller must independently verify
the journal/run binding, ingress, enrolled identities, data services, writer
exclusion and fresh operator recovery scope under the maintenance lock.
"""
import os
from pathlib import Path
import re
import stat
from hold_resume import APPS
from verified_lifecycle import acceptable_exit

STOP_ORDER = tuple(reversed(APPS))
NORMAL = ("PREFLIGHT_PASS", "HOLD_ATTEMPTED", "INGRESS_HELD") + tuple(
    p for n in STOP_ORDER for p in ("STOP_"+n.upper()+"_ATTEMPTED","STOP_"+n.upper()+"_PASS")
) + ("LOCAL_CAPTURE_PASS",) + tuple(
    p for n in APPS for p in ("START_"+n.upper()+"_ATTEMPTED","START_"+n.upper()+"_PASS")
) + ("CANDIDATE_READY","REOPEN_ATTEMPTED","PUBLIC_RESUMED","NAS_ATTEMPTED","NAS_VERIFIED")
FAILURES = ("FAILURE_INGRESS_HELD","FAILURE_INGRESS_UNVERIFIED","NAS_FAILED_LOCAL_PRESERVED")

def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def read_journal(directory):
    p = Path(directory)
    need(p.is_absolute() and p.resolve() == p, "Unsafe journal path")
    fd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        s = os.fstat(fd)
        need(s.st_uid == os.geteuid() and stat.S_IMODE(s.st_mode) == 0o700,
             "Journal not private")
        names = sorted(os.listdir(fd))
        need(0 < len(names) <= len(NORMAL), "Invalid journal length")
        phases = []
        for i,name in enumerate(names,1):
            m = re.fullmatch(r"([0-9]{3})-([A-Z0-9_]+)",name)
            need(m is not None and int(m[1]) == i, "Invalid journal sequence")
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                   dir_fd=fd),"rb") as f:
                s = os.fstat(f.fileno())
                need(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid()
                     and not s.st_mode & 0o077 and s.st_nlink == 1
                     and f.read(2) == b"\n", "Invalid journal marker")
            phases.append(m[2])
        need(sorted(os.listdir(fd)) == names, "Journal changed during inspection")
        return tuple(phases)
    finally:
        os.close(fd)

def classify(phases, states, ingress):
    """Return a conservative action class and exact ordered stopped names.

    states are independently verified Docker State dictionaries of the three
    enrolled apps. ingress is verified active/inactive, not an assumption.
    A running service whose start was attempted but not confirmed requires
    independent readiness/identity inspection, never another blind start.
    """
    phases = tuple(phases)
    need(bool(phases) and set(states) == set(APPS), "Missing recovery evidence")
    failure = phases[-1] if phases[-1] in FAILURES else None
    prefix = phases[:-1] if failure else phases
    need(bool(prefix) and prefix == NORMAL[:len(prefix)], "Unexpected journal sequence")
    if failure == "NAS_FAILED_LOCAL_PRESERVED":
        need(prefix[-1] == "NAS_ATTEMPTED", "Invalid NAS failure phase")
    elif failure:
        need("HOLD_ATTEMPTED" in prefix and "PUBLIC_RESUMED" not in prefix,
             "Invalid hold failure phase")
    need(ingress in ("active","inactive"), "Ingress not verified")
    stopped = tuple(n for n in STOP_ORDER if states[n]["Running"] is False)
    need(all(type(states[n]["Running"]) is bool for n in APPS), "Invalid running state")
    need(stopped == STOP_ORDER[:len(stopped)], "Unexpected stopped application set")
    expected = ()
    for phase in prefix:
        for n in APPS:
            if phase == "STOP_"+n.upper()+"_PASS":
                expected += (n,)
            if phase == "START_"+n.upper()+"_PASS":
                expected = tuple(x for x in expected if x != n)
    possibilities = [expected]
    last = prefix[-1]
    for n in APPS:
        if last == "STOP_"+n.upper()+"_ATTEMPTED":
            possibilities.append(expected+(n,))
        if last == "START_"+n.upper()+"_ATTEMPTED":
            possibilities.append(tuple(x for x in expected if x != n))
    need(stopped in possibilities, "Actual service state contradicts journal")
    for n in stopped:
        acceptable_exit(states[n],n)
    if "PUBLIC_RESUMED" in prefix:
        need(not stopped and ingress == "active", "Resumed state not verified")
        return {"action":"COMPLETE" if last == "NAS_VERIFIED" else "REVIEW_LOCAL_NAS_ONLY",
                "start":(), "local_capture_recorded":True}
    if failure == "FAILURE_INGRESS_UNVERIFIED" or ingress != "inactive":
        return {"action":"INSPECT_INGRESS", "start":(), "local_capture_recorded":"LOCAL_CAPTURE_PASS" in prefix}
    if last.startswith("STOP_") and last.endswith("_ATTEMPTED") and stopped == expected:
        return {"action":"INSPECT_PENDING_STOP", "start":(), "local_capture_recorded":False}
    if last.startswith("START_") and last.endswith("_ATTEMPTED"):
        return {"action":"INSPECT_PENDING_START", "start":(), "local_capture_recorded":True}
    return {"action":"REVIEW_SAME_ID_RESUME", "start":tuple(n for n in APPS if n in stopped),
            "local_capture_recorded":"LOCAL_CAPTURE_PASS" in prefix}
