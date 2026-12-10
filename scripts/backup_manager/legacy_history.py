"""Read-only reconciliation of the first managed backup generation.

No discovery-based authorization, migration, deletion, replay or NAS mount.
A separately authenticated pin identifies exact roots, historical target,
run/set links and authorization hashes. Only fully completed first-capture
journals supported; other schemas or recovery attempts require review.
"""
import hashlib
import os
import re
import stat
from pathlib import Path
from boot_identity import digest
from boot_evidence import private,intent
from boot_history import LEGACY,read_markers
from backup_set import FILES,verify
from datetime import datetime

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def hexval(x,n):
    return isinstance(x,str) and re.fullmatch("[0-9a-f]{"+str(n)+"}",x)

def read_private(path,limit=8192):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        before=os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_uid==os.geteuid()
             and stat.S_IMODE(before.st_mode)==0o600 and before.st_nlink==1
             and 0<before.st_size<=limit,"Unsafe legacy receipt")
        raw=f.read(limit+1)
        after=os.fstat(f.fileno())
        fingerprint=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        need(len(raw)==before.st_size and fingerprint(before)==fingerprint(after)==
             fingerprint(path.lstat()),"Legacy receipt changed")
    return raw

def validate_scope(scope,pinned):
    need(type(scope) is dict and set(scope)=={"schema","runs_root","sets_root","target","websocket","runs"}
         and type(scope["schema"]) is int and scope["schema"]==1
         and hexval(pinned,64) and digest(scope)==pinned
         and hexval(scope["target"],64) and hexval(scope["websocket"],64),
         "Legacy scope pin mismatch")
    roots=[]
    for key in ("runs_root","sets_root"):
        value=scope[key]
        need(isinstance(value,str) and Path(value).is_absolute() and str(Path(value))==value
             and ".." not in Path(value).parts and value!="/","Unsafe legacy root")
        roots.append(Path(value))
    need(roots[0]!=roots[1] and roots[0] not in roots[1].parents
         and roots[1] not in roots[0].parents,"Overlapping legacy roots")
    runs=scope["runs"]
    need(type(runs) is dict and 0<len(runs)<=1000,"Missing legacy inventory")
    sets=[]
    for run,r in runs.items():
        need(hexval(run,32) and type(r) is dict and set(r)=={"set","manifest","authorization","consumed"}
             and hexval(r["set"],32) and all(hexval(r[k],64) for k in
                 ("manifest","authorization","consumed")),"Invalid legacy run pin")
        sets.append(r["set"])
    need(len(set(sets))==len(sets),"Duplicate legacy set")
    return roots

def verify_inventory(scope,pinned,*,include_receipts=False,budget=None):
    """Rehash every local artifact. Receipts record historical NAS success,
    not present NAS reachability or restore proof. No live barrier clearance.
    Caller must hold the exact maintenance lock and preserve root custody.
    """
    from backup_set import VerificationBudget
    if budget is not None:
        need(type(budget) is VerificationBudget,"Invalid legacy verification budget")
        budget.check()
    need(type(include_receipts) is bool,"Invalid legacy receipt output mode")
    roots=validate_scope(scope,pinned)
    runs,sets=roots
    expected=scope["runs"]
    def inventory():
        identities=tuple(private(p) for p in roots)
        need(set(os.listdir(runs))==set(expected)
             and set(os.listdir(sets))=={r["set"] for r in expected.values()},
             "Unexpected or missing legacy run/set")
        return identities
    first=inventory()
    result=[]
    receipts=[]
    for run,r in sorted(expected.items()):
        if budget is not None:
            budget.check()
        directory=runs/run
        backup=sets/r["set"]
        run_identity=private(directory)
        set_identity=private(backup)
        names={"journal","websocket-authorization.json","websocket-authorization.consumed",
               "local-receipt.json","nas-receipt.json","native-dump.log"}
        need(set(os.listdir(directory))==names,"Unknown or incomplete legacy run contents")
        need(read_markers(directory/"journal","legacy")==LEGACY,"Unresolved legacy operation")
        auth=directory/"websocket-authorization.json"
        used=directory/"websocket-authorization.consumed"
        need(hashlib.sha256(read_private(auth)).hexdigest()==r["authorization"]
             and hashlib.sha256(read_private(used)).hexdigest()==r["consumed"],
             "Legacy authorization digest mismatch")
        a=intent(auth)
        u=intent(used)
        need(set(a)=={"schema","scope","run_id","record_id","container_id",
                      "approved_at","expires_at","owner_approval_ref"}
             and type(a["schema"]) is int and a["schema"]==1
             and a["scope"]=="ONE-PRODUCTION-WEBSOCKET-KILL"
             and a["run_id"]==run and a["record_id"]==scope["target"]
             and a["container_id"]==scope["websocket"]
             and isinstance(a["owner_approval_ref"],str) and bool(a["owner_approval_ref"])
             and set(u)=={"receipt_sha256","run_id","container_id","attempted_at"}
             and u["receipt_sha256"]==r["authorization"] and u["run_id"]==run
             and u["container_id"]==scope["websocket"],"Legacy authorization scope mismatch")
        start,end,attempt=(datetime.fromisoformat(x) for x in
                           (a["approved_at"],a["expires_at"],u["attempted_at"]))
        need(all(x.utcoffset() is not None for x in (start,end,attempt))
             and start<=attempt<end and 0<(end-start).total_seconds()<=7200,
             "Legacy authorization time mismatch")
        log=(directory/"native-dump.log").lstat()
        need(stat.S_ISREG(log.st_mode) and log.st_uid==os.geteuid()
             and not log.st_mode&0o077 and log.st_nlink==1,"Unsafe legacy dump log")
        local=directory/"local-receipt.json"
        nas=directory/"nas-receipt.json"
        read_private(local); read_private(nas)
        receipt=intent(local)
        need(receipt==intent(nas) and receipt["run_id"]==r["set"]
             and receipt["target"]==scope["target"] and receipt["manifest"]==r["manifest"],
             "Legacy local/NAS receipt mismatch")
        for name in FILES|{"manifest.json","COMPLETE"}:
            s=(backup/name).lstat()
            need(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
                 and not s.st_mode&0o077 and s.st_nlink==1,"Unsafe legacy backup member")
        args=(backup,scope["target"],r["manifest"])
        actual=verify(*args) if budget is None else verify(*args,budget=budget)
        need(actual==receipt,"Legacy local bytes differ")
        need(private(directory)==run_identity and private(backup)==set_identity
             and set(os.listdir(directory))==names
             and read_markers(directory/"journal","legacy")==LEGACY
             and intent(local)==receipt and intent(nas)==receipt
             and hashlib.sha256(read_private(auth)).hexdigest()==r["authorization"]
             and hashlib.sha256(read_private(used)).hexdigest()==r["consumed"],
             "Legacy evidence changed")
        result.append((run,r["set"],r["manifest"]))
        receipts.append(receipt)
    need(inventory()==first,"Legacy root identity changed")
    if budget is not None:
        budget.check()
    result={"scope":pinned,"completed":tuple(result),"local_bytes_verified":True,
            "nas_live_verified":False,"replay_authorized":False}
    if include_receipts:
        result["receipts"]=tuple(receipts)
    return result
