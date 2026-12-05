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
