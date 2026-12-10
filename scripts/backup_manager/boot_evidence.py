"""Read-only cold boot evidence, not a live admission adapter.

Private root inventory is limited to the explicitly enrolled boot/daily
namespaces. Legacy maintenance, migration and other journal roots must
still be independently reconciled. No commands that change host state.
"""
import json
import os
import re
import stat
from datetime import date
from pathlib import Path
from boot_history import read_markers, classify
from hold_resume import validate_ids
from sites_storage_review import verify_mount, dev

BOOT_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def kernel_boot_id():
    value=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    need(re.fullmatch(BOOT_ID,value) is not None,"Invalid kernel boot identity")
    return value

def private(path):
    p=Path(path)
    s=p.lstat()
    need(p.is_absolute() and p.resolve()==p and stat.S_ISDIR(s.st_mode)
         and s.st_uid==os.geteuid() and stat.S_IMODE(s.st_mode)==0o700,
         "Unsafe private directory")
    return (s.st_dev,s.st_ino)

def intent(path):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
             and not s.st_mode&0o077 and s.st_nlink==1 and 0<s.st_size<=8192,
             "Unsafe intent")
        data=f.read(8193)
        need(len(data)==s.st_size,"Intent changed")
    def unique(pairs):
        out={}
        for k,v in pairs:
            need(k not in out,"Duplicate intent key")
            out[k]=v
        return out
    return json.loads(data,object_pairs_hook=unique)

def daily_inventory(root, target, ids, *, epochs=None, include_phases=False):
    """Enumerate the exact enrolled root, bind every daily intent to target
    and slot, reject extras or changes. Historical target transitions require
    explicit review; no implicit acceptance of a different enrollment.
    Terminal phase classification is not artifact integrity or release proof.
    Optional phase output retains the exact observed sequence for alert review.
    Caller must hold the maintenance lock for a stable operation-wide snapshot.
    """
    need(type(include_phases) is bool,"Invalid inventory output mode")
    validate_ids(ids)
    need(isinstance(target,str) and re.fullmatch("[0-9a-f]{64}",target),
         "Invalid enrollment digest")
    root=Path(root)
    identity=private(root)
    names=sorted(os.listdir(root))
    need(len(names)<=10000,"Daily inventory exceeds reviewed bound")
    result=[]
    for name in names:
        need(re.fullmatch(r"daily-[0-9]{4}-[0-9]{2}-[0-9]{2}",name),
             "Unknown daily root entry")
        slot=date.fromisoformat(name[6:]).isoformat()
        p=root/name
        ident=private(p)
        expected={"schema":1,"target":target,"slot":slot,"ids":ids,
                  "mode":"recurring-review"}
        record=intent(p/"intent.json")
        if epochs is not None:
            need(record.get("epoch") in epochs,"Unbound daily runtime epoch")
            expected.update(schema=2,epoch=record["epoch"])
        need(type(record.get("schema")) is int and record==expected,
             "Daily target or slot mismatch")
        private(p/"candidate-quarantine")
        phases=read_markers(p,"daily")
        if "CAPTURE_VERIFIED" in phases:
            intent(p/"local-verified.json")
        if "PUBLICATION_ELIGIBLE" in phases:
            need(intent(p/"publication-eligible.json")==intent(p/"local-verified.json"),
                 "Publication receipt mismatch")
        need(private(p)==ident and intent(p/"intent.json")==record
             and read_markers(p,"daily")==phases,"Daily journal changed")
        result.append((slot,phases if include_phases else classify("daily",phases)["action"]))
    need(private(root)==identity and sorted(os.listdir(root))==names,
         "Daily inventory changed")
    return tuple(result)

def local_daily_receipts(root,target,ids,*,epochs=None,budget=None):
    """Rehash exact eligible local recurring sets under caller's maintenance lock.

    Return journal history, expected receipts and verified local inventory.
    An empty eligible candidate directory is reported missing, not verified.
    Rejected or incomplete attempts remain in history, never count as usable backups.
    This is read-only; no claim of fresh NAS evidence, recoverability,
    publication authority, complete writer exclusion or permission to replay.
    """
    from datetime import datetime
    from boot_history import DAILY_OK
    from backup_set import verify,VerificationBudget
    if budget is not None:
        need(type(budget) is VerificationBudget,"Invalid local verification budget")
        budget.check()
    from daily_policy import slot
    root=Path(root)
    identity=private(root)
    history=daily_inventory(root,target,ids,epochs=epochs,include_phases=True)
    eligible={DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED",end)
              for end in ("NAS_VERIFIED","NAS_FAILED_LOCAL_PRESERVED")}
    receipts=[]
    expected_receipts=[]
    missing=[]
    seen=set()
    for day,phases in history:
        if budget is not None:
            budget.check()
        if phases not in eligible:
            continue
        directory=root/("daily-"+day)
        ident=private(directory)
        candidate=directory/"candidate-quarantine"
        candidate_id=private(candidate)
        expected=intent(directory/"publication-eligible.json")
        need(type(expected) is dict and set(expected)==
             {"target","run_id","manifest","class","captured_at"}
             and expected==intent(directory/"local-verified.json")
             and expected["target"]==target
             and isinstance(expected["manifest"],str)
             and re.fullmatch("[0-9a-f]{64}",expected["manifest"])
             and isinstance(expected.get("run_id"),str)
             and re.fullmatch("[0-9a-f]{32}",expected["run_id"])
             and expected["run_id"] not in seen and expected.get("class")=="daily",
             "Invalid or duplicate eligible local receipt")
        run=expected["run_id"]
        need(slot(datetime.fromisoformat(expected["captured_at"])).date().isoformat()==day,
             "Eligible receipt daily slot mismatch")
        entries=sorted(os.listdir(candidate))
        need(entries in ([],[run]),"Unexpected eligible candidate inventory")
        if entries:
            backup=candidate/run
            backup_id=private(backup)
            args=(backup,target,expected["manifest"])
            actual=verify(*args) if budget is None else verify(*args,budget=budget)
            need(actual==expected,"Eligible local receipt mismatch")
            need(private(backup)==backup_id,"Eligible local set identity changed")
            receipts.append(actual)
        else:
            missing.append(run)
        need(private(candidate)==candidate_id
             and private(directory)==ident and sorted(os.listdir(candidate))==entries
             and intent(directory/"publication-eligible.json")==expected
             and intent(directory/"local-verified.json")==expected,
             "Eligible local custody changed")
        seen.add(run)
        expected_receipts.append(expected)
    need(private(root)==identity and
         daily_inventory(root,target,ids,epochs=epochs,include_phases=True)==history,
         "Daily history changed during local verification")
    if budget is not None:
        budget.check()
    return {"history":history,"local":tuple(receipts),"expected":tuple(expected_receipts),
            "missing_local":tuple(sorted(missing)),"nas_live_verified":False,
            "publication_authorized":False,"replay_authorized":False}


def verify_boot_mount(root, block, protected_paths, expected_fs_uuid):
    """Actual ext4 mount and uncached filesystem signature check.
    Caller must separately authenticate block's LVM UUID, VG/PV topology,
    daemon namespace and exact enrolled paths. No mount or format command.
    """
    import subprocess
    root,block=Path(root),Path(block)
    need(isinstance(expected_fs_uuid,str) and re.fullmatch(BOOT_ID,expected_fs_uuid),
         "Invalid enrolled filesystem UUID")
    need(block.is_absolute() and stat.S_ISBLK(block.stat().st_mode),
         "Expected block device")
    paths=tuple(Path(p) for p in protected_paths)
    need(Path("/") in paths and len(paths)>=2,"Missing protected storage inventory")
    def check():
        s=block.stat()
        need(stat.S_ISBLK(s.st_mode),"Block identity changed")
        device="%d:%d"%(os.major(s.st_rdev),os.minor(s.st_rdev))
        protected=tuple(dev(p) for p in paths)
        need(device not in protected,"Sites shares protected storage")
        m=verify_mount(root,device,protected[0],"rw")
        p=subprocess.run(("/usr/sbin/blkid","-p","-s","UUID","-s","TYPE",
                          "-o","export",str(block)),capture_output=True,timeout=10,
                         env={"LC_ALL":"C","PATH":"/usr/sbin:/usr/bin"})
        need(p.returncode==0,"Filesystem signature unavailable")
        fields=p.stdout.decode().splitlines()
        need(fields.count("UUID="+expected_fs_uuid)==1 and fields.count("TYPE=ext4")==1
             and sum(x.startswith("UUID=") for x in fields)==1
             and sum(x.startswith("TYPE=") for x in fields)==1,
             "Filesystem UUID/type mismatch")
        return (device,m,protected)
    first=check()
    need(check()==first,"Boot storage identity changed")
    return first[0]
