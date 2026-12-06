"""Review-only maintenance ingress permit derived from durable journal evidence.

No live entrypoint, systemd commands, enrollment or authorization. Caller
must authenticate the current boot gate, epoch, root, known historical epochs,
and exact route. A separate long-lived gate must revoke access when this
predicate fails; ExecStartPre alone cannot revoke an existing connection.
Root-private journal ownership is assumed; hostile root is out of scope.
"""
import os
from datetime import date
from pathlib import Path
import re
from boot_evidence import kernel_boot_id,private,intent,BOOT_ID
from boot_history import DAILY_OK,DAILY_BAD,TERMINAL,read_markers
from hold_resume import validate_ids,journal_guard

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def hex_digest(x):
    return isinstance(x,str) and re.fullmatch("[0-9a-f]{64}",x)

def process(pid):
    need(type(pid) is int and pid>1,"Invalid worker PID")
    s=Path("/proc")/str(pid)/"stat"
    raw=s.read_text()
    # The comm field may contain spaces and parentheses.
    i=raw.rfind(")")
    need(i>0 and raw.split(" ",1)[0]==str(pid),"Invalid process identity")
    tail=raw[i+2:].split()
    need(len(tail)>=20 and tail[0] not in ("Z","X","x"),"Worker exited")
    ticks=int(tail[19])
    need(ticks>0,"Invalid worker start ticks")
    return ticks

def worker_receipt(epoch):
    need(hex_digest(epoch),"Invalid worker epoch")
    pid=os.getpid()
    return {"schema":1,"boot_id":kernel_boot_id(),"epoch":epoch,
            "pid":pid,"start_ticks":process(pid)}

def check_worker(w,epoch):
    need(type(w) is dict and set(w)=={"schema","boot_id","epoch","pid","start_ticks"}
         and type(w["schema"]) is int and w["schema"]==1
         and isinstance(w["boot_id"],str) and re.fullmatch(BOOT_ID,w["boot_id"])
         and w["epoch"]==epoch and type(w["pid"]) is int and w["pid"]>1
         and type(w["start_ticks"]) is int and w["start_ticks"]>0,
         "Invalid maintenance worker receipt")

def worker_alive(w):
    try:
        return w["boot_id"]==kernel_boot_id() and process(w["pid"])==w["start_ticks"]
    except (OSError,RuntimeError,ValueError):
        return False

# Public resumed is the commit point for ingress; later publication errors
# do not themselves require an outage. Exact known prefixes only.
POST_PUBLIC={path[:n] for path in TERMINAL["daily"]
             for n in range(path.index("PUBLIC_RESUMED")+1,len(path)+1)}
REOPEN={p[:-1] for p in (DAILY_OK,DAILY_BAD)}

def permit(root,target,ids,known_epochs,current_epoch):
    """True only for no hold, verified public resume, or a live reopen worker.

    Unknown, incomplete, malformed or multiple active attempts deny access.
    This is an ingress decision, not authority to retry backups or start apps.
    Caller must still prove runtime and route independently.
    """
    # Guard the complete inventory and both reads, not just an individual
    # marker. A racing or unavailable snapshot still fails closed.
    with journal_guard(root,write=False):
        return _permit(root,target,ids,known_epochs,current_epoch)

def _permit(root,target,ids,known_epochs,current_epoch):
    validate_ids(ids)
    need(hex_digest(target) and hex_digest(current_epoch)
         and current_epoch in known_epochs,"Wrong permit scope")
    root=Path(root)
    identity=private(root)
    names=sorted(os.listdir(root))
    need(len(names)<=10000,"Maintenance inventory bound exceeded")
    pending=0
    for name in names:
        need(re.fullmatch(r"daily-[0-9]{4}-[0-9]{2}-[0-9]{2}",name),"Unknown maintenance entry")
        slot=date.fromisoformat(name[6:]).isoformat()
        p=root/name
        ident=private(p)
        record=intent(p/"intent.json")
        epoch=record.get("epoch")
        need(epoch in known_epochs and type(record.get("schema")) is int
             and record==dict(schema=2,target=target,ids=ids,slot=slot,
                              mode="recurring-review",epoch=epoch),"Maintenance intent mismatch")
        w=intent(p/"admission-worker.json")
        check_worker(w,epoch)
        phases=read_markers(p,"daily")
        need(private(p)==ident and intent(p/"intent.json")==record
             and intent(p/"admission-worker.json")==w and read_markers(p,"daily")==phases,
             "Maintenance journal changed")
        if phases in TERMINAL["daily"]:
            continue
        pending+=1
        if pending>1 or epoch!=current_epoch:
            return False
        if phases in POST_PUBLIC:
            continue
        if phases in REOPEN and worker_alive(w):
            continue
        return False
    need(private(root)==identity and sorted(os.listdir(root))==names,"Maintenance inventory changed")
    return True

def allowed(*args):
    """A gate must default deny on all malformed/unavailable evidence."""
    try:
        return permit(*args) is True
    except Exception:
        return False
