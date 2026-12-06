"""Step 9B review-only sites migration verification and recovery decisions.

No LVM, format, mount, copy, rename, service or deletion commands. Caller
must enforce writer exclusion, exact enrolled paths and private custody.
A tree comparison is not a live consistency proof. No automatic rollback.
"""
import hashlib
import os
from pathlib import Path
import stat
from attachment_write_barrier import parse_mountinfo

SIZE_BYTES=50*1024**3
LV_NAME="ccpc-sites"


def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)


def dev(path):
    d=Path(path).stat().st_dev
    return "%d:%d"%(os.major(d),os.minor(d))


def verify_mount(root,expected_device,protected_device,mode,records=None):
    """Require whole dedicated ext4 mount, not a bind/subtree or root device.

    Device major/minor is runtime evidence only. Production caller must also
    authenticate LV UUID and filesystem UUID on every boot, and independently
    verify all relevant mount namespaces and exclude privileged changes.
    """
    root=Path(root)
    need(root.is_absolute() and root.resolve()==root and root!=Path("/")
         and root.is_dir() and expected_device!=protected_device
         and mode in ("ro","rw"),"Unsafe mount identity")
    def snapshot():
        rows=records if records is not None else parse_mountinfo(Path("/proc/self/mountinfo").read_text())
        exact=[r for r in rows if r.point==root]
        need(len(exact)==1,"Missing or stacked sites mount")
        m=exact[0]
        need(m.device==expected_device and m.root==Path("/") and m.fstype=="ext4"
             and mode in m.options and mode in m.super_options
             and ("rw" if mode=="ro" else "ro") not in m.options
             and ("rw" if mode=="ro" else "ro") not in m.super_options,
             "Wrong sites filesystem or mode")
        need(not any(root in r.point.parents for r in rows)
             and sum(r.device==expected_device for r in rows)==1,
             "Nested mount or filesystem alias")
        return m
    first=snapshot()
    need(dev(root)==expected_device and bool(os.statvfs(root).f_flag&os.ST_RDONLY)==(mode=="ro"),
         "Kernel mount identity/mode mismatch")
    need(snapshot()==first,"Mount changed during verification")
    return first


def snapshot(root):
    """Canonical tree: bytes, symlink text (never follow), hardlink topology,
    ownership, permissions, nanosecond mtime, all readable xattrs incl ACLs.
    Reject devices, sockets, FIFOs, mount crossings and external hardlinks.
    No timestamps/contents printed; caller holds an independently proven
    quiet boundary throughout. Atime/ctime/inode IDs differ by design.
    """
    root=Path(root)
    need(root.is_absolute() and root.resolve()==root and stat.S_ISDIR(root.lstat().st_mode),
         "Unsafe tree root")
    base=root.stat().st_dev
    result={}
    links={}
    def fingerprint(s):
        return (s.st_dev,s.st_ino,s.st_mode,s.st_uid,s.st_gid,s.st_size,
                s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
    def walk(p,rel):
        s=p.lstat()
        need(s.st_dev==base,"Tree crosses filesystem")
        attrs={k:os.getxattr(p,k,follow_symlinks=False).hex()
               for k in sorted(os.listxattr(p,follow_symlinks=False))}
        meta=(stat.S_IMODE(s.st_mode),s.st_uid,s.st_gid,s.st_mtime_ns,attrs)
        if stat.S_ISDIR(s.st_mode):
            result[rel]=("dir",meta)
            names=sorted(os.listdir(p))
            for n in names:
                walk(p/n,n if rel=="." else rel+"/"+n)
            need(sorted(os.listdir(p))==names,"Directory changed")
        elif stat.S_ISLNK(s.st_mode):
            need(s.st_nlink==1,"Hard-linked symlink unsupported")
            result[rel]=("symlink",meta,os.readlink(p))
        elif stat.S_ISREG(s.st_mode):
            h=hashlib.sha256()
            with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
                need(fingerprint(os.fstat(f.fileno()))==fingerprint(s),"File changed before read")
                for block in iter(lambda:f.read(1024*1024),b""):
                    h.update(block)
                need(fingerprint(os.fstat(f.fileno()))==fingerprint(s),"File changed during read")
            result[rel]=("file",meta,s.st_size,h.hexdigest())
            group=links.setdefault((s.st_dev,s.st_ino),[s.st_nlink,[]])
            group[1].append(rel)
        else:
            raise RuntimeError("Unsupported sites entry")
        need(fingerprint(p.lstat())==fingerprint(s),"Tree entry changed")
    walk(root,".")
    groups=[]
    for count,names in links.values():
        need(count==len(names),"Hardlink outside sites tree")
        if count>1: groups.append(tuple(sorted(names)))
    return result,tuple(sorted(groups))


def compare(source,destination):
    need(dev(source)!=dev(destination),"Expected independent filesystem for copy")
    original=snapshot(source)
    need(snapshot(destination)==original and snapshot(source)==original,
         "Sites copy differs or source changed")
    return {"entries":len(original[0]),"hardlink_groups":len(original[1]),"verified":True}


def rollback_decision(*,phase,original_verified,mount_verified,all_apps_held,
                      admission_attempted,new_writes_excluded):
    """No action authorization. A stale original tree is NOT a rollback after
    public admission or any possible write to the migrated dataset.
    """
    need(phase in ("BEFORE_SWITCH","SWITCH_ATTEMPTED","MOUNTED_VERIFIED","ADMISSION_ATTEMPTED","PUBLIC"),
         "Unknown migration phase")
    need(all(type(v) is bool for v in (original_verified,mount_verified,all_apps_held,
              admission_attempted,new_writes_excluded)),"Incomplete recovery evidence")
    if admission_attempted or phase in ("ADMISSION_ATTEMPTED","PUBLIC") or not new_writes_excluded:
        action="HOLD_RECONCILE_CURRENT_DATA_NO_STALE_ROLLBACK"
    elif not all_apps_held or not original_verified:
        action="HOLD_VERIFY_ORIGINAL_AND_WRITERS"
    elif phase=="SWITCH_ATTEMPTED":
        action="INSPECT_ACTUAL_MOUNT_AND_PATHS"
    elif phase=="MOUNTED_VERIFIED" and mount_verified:
        action="REVIEW_PRE_ADMISSION_REVERSAL"
    elif phase=="BEFORE_SWITCH" and not mount_verified:
        action="REVIEW_ORIGINAL_PATH_RESUME"
    else:
        action="HOLD_INCONSISTENT_EVIDENCE"
    return {"action":action,"authorized":False}

# Initial installation review uses the SAME original directory inode and
# complete tree digest across the rename. These are observations, never
# commands or proof of writer exclusion. No stale rollback after admission.
INSTALL_PHASES=("BASELINE_VERIFIED","COPY_VERIFIED","SWITCH_ATTEMPTED",
                "MOUNTED_VERIFIED","ADMISSION_ATTEMPTED","PUBLIC")

def review_digest(value):
    import json
    return hashlib.sha256(json.dumps(value,sort_keys=True,allow_nan=False,
                                     separators=(",",":")).encode()).hexdigest()

def path_identity(path):
    p=Path(path)
    need(p.is_absolute() and p.resolve()==p and p!=Path("/")
         and stat.S_ISDIR(p.lstat().st_mode),"Unsafe installation path")
    s=p.stat()
    return (s.st_dev,s.st_ino)

def original_evidence(path):
    identity=path_identity(path)
    tree=review_digest(snapshot(path))
    need(path_identity(path)==identity,"Original identity changed")
    return {"device":identity[0],"inode":identity[1],"tree":tree}

def installation_review(plan,pin,history,history_pin,*,all_apps_held,new_writes_excluded):
    """Read-only installation/reversal contract. The plan and COMPLETE current
    history must be obtained from independent trusted custody under the
    maintenance lock. The caller must independently establish both hold
    predicates and authenticate the device/LVM/UUID. This function cannot
    establish those prerequisites, prevent journal truncation by the caller,
    or authorize actions. The source-only fixture is not a live installer.
    """
    import re
    need(type(plan) is dict and set(plan)=={"schema","sites","retained","original","device","protected"}
         and type(plan["schema"]) is int and plan["schema"]==1
         and review_digest(plan)==pin,"Installation plan pin mismatch")
    need(type(history) is list and 0<len(history)<=len(INSTALL_PHASES)
         and history==list(INSTALL_PHASES[:len(history)])
         and review_digest({"plan":pin,"phases":history})==history_pin,
         "Installation history invalid")
    need(type(all_apps_held) is bool and type(new_writes_excluded) is bool,
         "Missing independent hold observations")
    original=plan["original"]
    need(type(original) is dict and set(original)=={"device","inode","tree"}
         and type(original["device"]) is int and original["device"]>=0
         and type(original["inode"]) is int and original["inode"]>0
         and isinstance(original["tree"],str) and re.fullmatch("[0-9a-f]{64}",original["tree"]),
         "Invalid original evidence")
    for key in ("device","protected"):
        need(isinstance(plan[key],str) and re.fullmatch("[0-9]+:[0-9]+",plan[key]),"Invalid device")
    need(plan["device"]!=plan["protected"] and
         plan["protected"]=="%d:%d"%(os.major(original["device"]),os.minor(original["device"])),
         "Original device mismatch")
    sites,retained=Path(plan["sites"]),Path(plan["retained"])
    need(all(p.is_absolute() and p.resolve()==p and p!=Path("/") for p in (sites,retained))
         and str(sites)==plan["sites"] and str(retained)==plan["retained"]
         and sites!=retained and sites not in retained.parents and retained not in sites.parents,
         "Unsafe installation paths")
    phase=history[-1]
    result={"phase":phase,"authorized":False,"deployment_authorized":False,
            "original_bytes_verified":False,"mount_verified":False,
            "independent_hold_verified":False,"history_custody_verified":False}
    if phase in ("ADMISSION_ATTEMPTED","PUBLIC") or not new_writes_excluded:
        result["action"]="HOLD_RECONCILE_CURRENT_DATA_NO_STALE_ROLLBACK"
        return result
    if not all_apps_held:
        result["action"]="HOLD_VERIFY_ORIGINAL_AND_WRITERS"
        return result
    if phase=="SWITCH_ATTEMPTED":
        result["action"]="INSPECT_ACTUAL_MOUNT_AND_PATHS"
        return result
    if phase in ("BASELINE_VERIFIED","COPY_VERIFIED"):
        need(not os.path.lexists(retained),"Retained path already exists")
        def verify_original():
            rows=parse_mountinfo(Path("/proc/self/mountinfo").read_text())
            need(not any(r.point==sites or sites in r.point.parents for r in rows),
                 "Original path unexpectedly mounted")
            need(original_evidence(sites)==original,"Original tree or inode changed")
        verify_original()
        verify_original()
        result.update(action="REVIEW_ORIGINAL_PATH_RESUME",original_bytes_verified=True)
    else:
        def verify_reversal():
            need(original_evidence(retained)==original,"Retained original tree or inode changed")
            mount=verify_mount(sites,plan["device"],plan["protected"],"rw")
            need(compare(retained,sites)["verified"],"Migrated copy differs")
            need(original_evidence(retained)==original and
                 verify_mount(sites,plan["device"],plan["protected"],"rw")==mount,
                 "Reversal evidence changed")
        verify_reversal()
        result.update(action="REVIEW_PRE_ADMISSION_REVERSAL",
                      original_bytes_verified=True,mount_verified=True)
    need(review_digest(plan)==pin and review_digest({"plan":pin,"phases":history})==history_pin,
         "Installation evidence changed")
    return result
