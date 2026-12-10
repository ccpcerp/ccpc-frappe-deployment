"""Step 8E: sanitized durable notification outbox, review library only.

No network transport, SMTP account, recipient, service or scheduler.
A separately approved adapter delivers a fixed structured event and returns
the exact event ID on acknowledged acceptance. Acceptance is not proof of
human receipt. Ambiguous delivery is held for review, never blindly resent.
"""
from datetime import datetime,date,time
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from capture_local import encode, private_dir, syncdir
from daily_policy import aware, slot
from hold_resume import exclusive_lock
from backup_set import unique

EVENTS={
    "REVIEW_PUBLICATION_ONLY":("warning","Local backup verified; NAS copy requires review."),
    "REVIEW_LOCAL_MISSING":("warning","NAS backup verified; local copy is missing."),
    "REVIEW_PREVIOUS_ATTEMPT":("critical","Previous backup attempt requires reconciliation."),
    "MISSED_WINDOW_REVIEW":("warning","Daily backup window missed; no daytime capture authorized."),
    "CAPTURE_FAILED_PUBLIC_RESUMED":("warning","Backup rejected; application resumption verified."),
    "LOCAL_REVERIFY_FAILED":("critical","Local backup failed re-verification; publication blocked."),
    "NAS_FAILED_LOCAL_PRESERVED":("warning","NAS publication failed; verified local backup retained."),
    "FAILURE_INGRESS_HELD":("critical","Backup interrupted; ingress held for reviewed recovery."),
    "FAILURE_INGRESS_UNVERIFIED":("critical","Backup interrupted; application availability uncertain."),
    "PUBLIC_RESUME_RECHECK_FAILED":("critical","Public access could not be reverified after resumption; reconciliation required."),
    "UNRESOLVED_ATTEMPT":("critical","Interrupted attempt requires inspection; no automatic replay."),
    "INVENTORY_UNVERIFIED":("critical","Backup inventory or storage provenance could not be verified."),
    "RETENTION_HOLD":("warning","Retention preview held; preserve all backups."),
    "HISTORICAL_NAS_COPY_MISSING":("critical","An independently enrolled historical NAS backup is absent; reconciliation required."),
    "EXPECTED_LOCAL_COPY_MISSING":("warning","An expected local backup copy is absent."),
    "EXPECTED_NAS_COPY_MISSING":("warning","An expected NAS backup copy is absent."),
    "EXPECTED_BACKUP_BOTH_MISSING":("critical","Both expected backup copies are absent; reconciliation required."),
}
QUIET={"CURRENT_PAIR_VERIFIED","REVIEW_CAPTURE_ELIGIBILITY","COMPLETE"}


def need(ok,msg):
    if not ok:
        raise ValueError(msg)


def event(target,due,code):
    """Only fixed status codes and target digest/slot; no errors, paths, secrets."""
    need(isinstance(target,str) and re.fullmatch("[0-9a-f]{64}",target),"Invalid alert target")
    due=aware(due)
    need(due==slot(due),"Invalid daily alert slot")
    if code in QUIET:
        return None
    need(code in EVENTS,"Unknown alert code")
    severity,message=EVENTS[code]
    identity={"schema":1,"target":target,"slot":due.isoformat(),"code":code}
    return dict(identity,event_id=hashlib.sha256(encode(identity)).hexdigest(),
                severity=severity,message=message)


def event_from_daily_history(target,due,phases):
    """Translate independently verified daily journal markers to a fixed alert.

    Caller must authenticate complete inventory, target, slot and evidence
    before using this function. This is pure classification, not delivery,
    current health proof, authorization to restart or permission to replay.
    Unknown and incomplete histories always require reconciliation.
    """
    from boot_history import TERMINAL
    paths=TERMINAL["daily"]
    need(type(phases) in (list,tuple) and len(phases)<=80
         and all(type(p) is str and re.fullmatch("[A-Z0-9_-]{1,80}",p)
                 for p in phases),"Invalid daily marker sequence")
    phases=tuple(phases)
    if phases in paths:
        code="COMPLETE" if paths[phases]=="CLEAR_HISTORY" else phases[-1]
    elif phases and phases[-1]=="PUBLIC_RESUME_RECHECK_FAILED" and any(
            phases[:-1]==path[:len(phases)-1]
            and "PUBLIC_RESUMED" in phases[:-1] for path in paths):
        code="PUBLIC_RESUME_RECHECK_FAILED"
    else:
        code="UNRESOLVED_ATTEMPT"
    return event(target,due,code)


def plan_daily_alerts(now,target,local,nas,history):
    """Read-only alert planning from independently verified snapshots.

    history is the exact slot/phase inventory, not arbitrary success labels.
    Receipts must be freshly verified; this function does not read artifacts,
    deliver, schedule, authorize capture or decide runtime admission.
    A current receipt pair never suppresses an unresolved journal alert.
    """
    from daily_policy import assess,MANILA
    now=aware(now)
    due=slot(now)
    need(type(history) in (tuple,list) and len(history)<=10000,
         "Invalid daily history inventory")
    alerts=[]
    seen=set()
    current_event=False
    for entry in history:
        need(type(entry) in (list,tuple) and len(entry)==2 and type(entry[0]) is str,
             "Invalid daily history entry")
        day=date.fromisoformat(entry[0])
        stamp=datetime.combine(day,time(2),MANILA)
        need(day.isoformat()==entry[0] and stamp<=due and stamp not in seen,
             "Duplicate, future or invalid daily history slot")
        seen.add(stamp)
        item=event_from_daily_history(target,stamp,entry[1])
        if item is not None:
            alerts.append(item)
            current_event=current_event or stamp==due
    policy=assess(now,target,local,nas,attempted_slot=max(seen) if seen else None)
    if not (current_event and policy["decision"]=="REVIEW_PREVIOUS_ATTEMPT"):
        item=event(target,due,policy["decision"])
        if item is not None:
            alerts.append(item)
    return {"policy":policy,"events":tuple(sorted(alerts,key=lambda x:(x["slot"],x["code"]))),
            "review_required":bool(alerts),"capture_authorized":False,
            "delivery_authorized":False,"replay_authorized":False,"deletion_authorized":False}


def validated(item):
    need(isinstance(item,dict),"Invalid event")
    expected=event(item["target"],datetime.fromisoformat(item["slot"]),item["code"])
    need(expected is not None and item==expected,"Invalid event envelope")
    return expected


def root_guard(root):
    root=Path(root)
    need(root.is_absolute() and root.resolve()==root,"Unsafe outbox root")
    private_dir(root)
    return root


def exclusive_write(p,value):
    with os.fdopen(os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
        f.write(encode(value))
        f.flush()
        os.fsync(f.fileno())
    syncdir(p.parent)


def read(p):
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
             and not s.st_mode&0o077 and s.st_nlink==1 and 0<s.st_size<=16384,
             "Unsafe alert record")
        data=f.read(16385)
        need(len(data)==s.st_size,"Alert record changed")
    return json.loads(data,object_pairs_hook=unique)


def enqueue(root,item):
    """Call under existing outbox lock. One event per target/slot/code."""
    root=root_guard(root)
    item=validated(item)
    d=root/item["event_id"]
    if os.path.lexists(d):
        private_dir(d)
        need(d.resolve()==d and read(d/"event.json")==item,"Existing event differs or incomplete")
        return d
    d.mkdir(mode=0o700)
    syncdir(root)
    exclusive_write(d/"event.json",item)
    return d


def dispatch(root,lock_path,item,deliver):
    """No transport supplied by this module. Never dispatch from capture lock.

    Caller separately authorizes exact channel/recipient and bounded adapter.
    Mark attempted before send, accepted only after exact acknowledgement.
    If process dies between them, review actual channel before any new send.
    """
    root=root_guard(root)
    lock_path=Path(lock_path)
    need(lock_path.is_absolute() and lock_path.resolve()==lock_path and lock_path.parent==root,
         "Wrong outbox lock")
    with exclusive_lock(lock_path):
        d=enqueue(root,item)
        names={p.name for p in d.iterdir()}
        need(names<={"event.json","attempted.json","accepted.json"},"Unknown outbox state")
        marker={"event_id":item["event_id"]}
        if "accepted.json" in names:
            need("attempted.json" in names and read(d/"attempted.json")==marker
                 and read(d/"accepted.json")==marker,"Invalid accepted record")
            return "ALREADY_ACCEPTED"
        if "attempted.json" in names:
            need(read(d/"attempted.json")==marker,"Invalid attempt record")
            return "REVIEW_DELIVERY_UNKNOWN"
        exclusive_write(d/"attempted.json",marker)
        try:
            ack=deliver(dict(item))
            need(ack==item["event_id"],"Delivery acknowledgement mismatch")
            exclusive_write(d/"accepted.json",marker)
        except Exception:
            return "REVIEW_DELIVERY_UNKNOWN"
        return "ACCEPTED"
