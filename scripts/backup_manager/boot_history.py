"""Read-only Step 9C journal classification; no recovery execution.

Only exact complete normal paths clear historical journal classification.
Independent target binding, inventory completeness, current boot, actual
barrier release and ingress hold remain mandatory. Never replay publication,
capture, mount or service commands from these results.
"""
import os
import re
import stat
from pathlib import Path
from hold_resume import APPS
from boot_review import ORDER

def pair(prefix, names):
    return tuple(prefix+"_"+n.upper()+"_"+s for n in names
                 for s in ("ATTEMPTED","PASS"))

BOOT = ("PREFLIGHT_PASS",)+pair("START",ORDER)+(
    "CANDIDATE_READY","ADMISSION_ATTEMPTED","PUBLIC_VERIFIED")
ADOPT = ("ADOPTION_ATTEMPTED","ADOPTION_RUNTIME_VERIFIED",
         "ADMISSION_ATTEMPTED","PUBLIC_VERIFIED")
DAILY_HEAD = ("PREFLIGHT_PASS","HOLD_ATTEMPTED","INGRESS_HELD")+pair(
    "STOP",reversed(APPS))+pair("ACQUIRE",("db","files"))+("CAPTURE_ATTEMPTED",)
DAILY_TAIL = pair("RELEASE",("files","db"))+("BOTH_BARRIERS_RELEASED",)+pair(
    "START",APPS)+("CANDIDATE_READY","REOPEN_ATTEMPTED","PUBLIC_RESUMED")
DAILY_OK = DAILY_HEAD+("CAPTURE_VERIFIED",)+DAILY_TAIL
DAILY_BAD = DAILY_HEAD+("CAPTURE_REJECTED",)+DAILY_TAIL
LEGACY = ("PREFLIGHT_PASS","HOLD_ATTEMPTED","INGRESS_HELD")+pair(
    "STOP",reversed(APPS))+("LOCAL_CAPTURE_PASS",)+pair("START",APPS)+(
    "CANDIDATE_READY","REOPEN_ATTEMPTED","PUBLIC_RESUMED","NAS_ATTEMPTED","NAS_VERIFIED")
TERMINAL = {
    "legacy": {LEGACY:"CLEAR_HISTORY"},
    "boot": {BOOT:"CLEAR_HISTORY",ADOPT:"CLEAR_HISTORY"},
    "daily": {
        DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED"):"CLEAR_HISTORY",
        DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_FAILED_LOCAL_PRESERVED"):"CLEAR_HISTORY_ALERT",
        DAILY_OK+("LOCAL_REVERIFY_FAILED",):"CLEAR_HISTORY_ALERT",
        DAILY_BAD+("CAPTURE_FAILED_PUBLIC_RESUMED",):"CLEAR_HISTORY_ALERT",
    },
}
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def read_markers(path, kind):
    """Read only bounded private immutable markers, reject unknown entries.
    Daily sidecars are recognized, not authenticated here. The live adapter
    must independently validate intent, custody and receipts before admission.
    """
    need(kind in TERMINAL,"Unknown journal kind")
    p=Path(path)
    need(p.is_absolute() and p.resolve()==p,"Unsafe journal path")
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        s=os.fstat(fd)
        need(s.st_uid==os.geteuid() and stat.S_IMODE(s.st_mode)==0o700,
             "Nonprivate journal")
        names=sorted(os.listdir(fd))
        need(len(names)<=80,"Oversized journal")
        phases=[]
        for name in names:
            if (kind=="daily" and name in ("intent.json","candidate-quarantine",
                    "local-verified.json","publication-eligible.json","admission-worker.json")
                    or kind=="boot" and name in ("intent.json","runtime-epoch.json","admission-worker.json","daemon-epoch.json","adoption.json")):
                side=os.stat(name,dir_fd=fd,follow_symlinks=False)
                need(side.st_uid==os.geteuid() and not side.st_mode&0o077
                     and (stat.S_ISDIR(side.st_mode) if name=="candidate-quarantine"
                          else stat.S_ISREG(side.st_mode) and side.st_nlink==1),
                     "Unsafe daily sidecar")
                continue
            m=re.fullmatch(r"([0-9]{3})-([A-Z0-9_-]+)",name)
            need(m is not None and int(m[1])==len(phases)+1,"Invalid marker sequence")
            with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,
                                   dir_fd=fd),"rb") as f:
                s=os.fstat(f.fileno())
                need(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
                     and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1
                     and f.read(2)==b"\n","Invalid marker")
            phases.append(m[2])
        need(sorted(os.listdir(fd))==names,"Journal changed")
        return tuple(phases)
    finally:
        os.close(fd)

def classify(kind, phases):
    need(kind in TERMINAL,"Unknown journal kind")
    phases=tuple(phases)
    return {"action":TERMINAL[kind].get(phases,"HOLD_RECONCILE"),
            "replay_authorized":False}

def inspect_history(entries, *, inventory_verified, binding_verified,
                    barriers_clear, ingress_held):
    """Review-only aggregation of independently inventoried and bound entries.
    Missing roots/unknown journal schemas must fail the caller's inventory gate.
    A terminal marker alone is not proof of release or current health.
    """
    for flag in (inventory_verified,binding_verified,barriers_clear,ingress_held):
        need(type(flag) is bool and flag,"Unverified history prerequisite")
    results=tuple(classify(kind,read_markers(path,kind))["action"]
                  for kind,path in entries)
    return {"journals_clear":all(x!="HOLD_RECONCILE" for x in results),
            "alert_required":"CLEAR_HISTORY_ALERT" in results,
            "replay_authorized":False}
