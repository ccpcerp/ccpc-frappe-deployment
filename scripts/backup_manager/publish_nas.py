"""Verified publication to a separately mounted backup share, library only.

Mount adapter is deliberately not supplied: it must enforce a private mount
namespace, exact CIFS source, credentials custody, unique mount lifetime,
approved remote directory, sole writer and separate RO remount. Never fall
back to a local directory. No pruning or overwrite, including on failure.
"""
import ctypes
import os
from pathlib import Path
import re
import shutil
import stat

from backup_set import FILES, verify
from capture_local import private_dir, syncdir


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def rename_noreplace(source, dest):
    # No fallback to ordinary rename (which could replace an existing set).
    libc = ctypes.CDLL(None, use_errno=True)
    fn = libc.renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(-100, os.fsencode(source), -100, os.fsencode(dest), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, "Atomic no-replace NAS publication failed")


def copy_file(src, dst):
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as inp:
        need(stat.S_ISREG(os.fstat(inp.fileno()).st_mode), "Nonregular source")
        with dst.open("xb") as out:
            shutil.copyfileobj(inp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())


def publish(local, receipt, mount, assert_mount):
    """Caller holds shared operational lock and provides reviewed mount adapter.

    mount(mode) -> context manager yielding the approved remote backup root.
      Must successfully unmount on exit; separate RW/RO lifetimes, no aliases,
      no mount propagation, no other writer, no local fallback.
    assert_mount(root, mode) -> mount identity; rechecks source/type/options,
      approved path and active mount ownership, raises on mismatch.
    Return receipt only after a fresh RO mount and verified unmount.
    """
    local = Path(local)
    private_dir(local.parent)
    private_dir(local)
    target = receipt["target"]
    first = verify(local, target, receipt["manifest"])
    need(first == receipt, "Local receipt mismatch")
    run = receipt["run_id"]
    need(re.fullmatch("[0-9a-f]{32}", run) and local.name == run,
         "Local set path mismatch")
    members = sorted(FILES) + ["manifest.json", "COMPLETE"]

    with mount("rw") as root:
        root = Path(root)
        identity = assert_mount(root, "rw")
        need(identity is not None and stat.S_ISDIR(root.lstat().st_mode)
             and local.stat().st_dev != root.stat().st_dev,
             "NAS mount or independence not established")

        def guard():
            need(assert_mount(root, "rw") == identity, "RW mount identity changed")

        guard()
        final = root / run
        partial = root / (".partial-" + run)
        need(not os.path.lexists(final) and not os.path.lexists(partial),
             "NAS run already present; preserve state")
        partial.mkdir(mode=0o700)
        syncdir(root)
        for name in members:
            guard()
            copy_file(local / name, partial / name)
        guard()
        need(verify(partial, target, first["manifest"]) == first,
             "NAS staging verification failed")
        need(verify(local, target, first["manifest"]) == first,
             "Local set changed during publication")
        syncdir(partial)
        guard()
        rename_noreplace(partial, final)
        syncdir(root)
        guard()
        need(verify(final, target, first["manifest"]) == first,
             "Published NAS set mismatch")

    with mount("ro") as root:
        root = Path(root)
        identity = assert_mount(root, "ro")
        need(identity is not None and stat.S_ISDIR(root.lstat().st_mode)
             and local.stat().st_dev != root.stat().st_dev,
             "RO mount or independence not established")
        need(verify(root / run, target, first["manifest"]) == first,
             "Independent NAS readback mismatch")
        need(assert_mount(root, "ro") == identity, "RO mount identity changed")
    return first


def review_nas_inventory(target,expected,local_root,mount,assert_mount,*,historical=(),budget=None):
    """Read-only comparison against independently reviewed expected receipts.

    Caller holds the maintenance lock and authenticates the complete expected
    inventory, local root and exact private CIFS adapter. Missing expected
    sets are reported; unexpected entries or damaged bytes deny the review.
    Historical receipts must be separately authenticated and never count
    as current-target daily success. No remote discovery, writes or replay.
    A successful result requires a separate RO mount and verified unmount.
    """
    from datetime import datetime
    from backup_set import VerificationBudget
    if budget is not None:
        need(type(budget) is VerificationBudget,'Invalid NAS verification budget')
        budget.check()
    need(isinstance(target,str) and re.fullmatch("[0-9a-f]{64}",target),
         "Invalid NAS review target")
    local_root=Path(local_root)
    private_dir(local_root)
    need(local_root.is_absolute() and local_root.resolve()==local_root,
         "Invalid local review root")
    local_id=(local_root.stat().st_dev,local_root.stat().st_ino)
    need(type(expected) in (list,tuple) and len(expected)<=10000,
         "Invalid expected NAS inventory")
    need(type(historical) in (list,tuple) and len(expected)+len(historical)<=10000,
         "Invalid historical NAS inventory")
    rows={}
    historical_ids=set()
    for receipt,is_historical in [(r,False) for r in expected]+[(r,True) for r in historical]:
        need(type(receipt) is dict and set(receipt)==
             {"target","run_id","manifest","class","captured_at"}
             and isinstance(receipt["target"],str) and re.fullmatch("[0-9a-f]{64}",receipt["target"])
             and ((is_historical and receipt["class"] in ("daily","pre-upgrade"))
                  or (not is_historical and receipt["target"]==target and receipt["class"]=="daily"))
             and isinstance(receipt["run_id"],str) and re.fullmatch("[0-9a-f]{32}",receipt["run_id"])
             and isinstance(receipt["manifest"],str) and re.fullmatch("[0-9a-f]{64}",receipt["manifest"])
             and receipt["run_id"] not in rows,"Invalid or duplicate expected NAS receipt")
        need(datetime.fromisoformat(receipt["captured_at"]).utcoffset() is not None,
             "Invalid expected capture time")
        rows[receipt["run_id"]]=dict(receipt)
        if is_historical:
            historical_ids.add(receipt["run_id"])
    verified=[]
    verified_historical=[]
    with mount("ro") as root:
        root=Path(root)
        identity=assert_mount(root,"ro")
        s=root.lstat()
        root_id=(s.st_dev,s.st_ino)
        need(identity is not None and root.is_absolute() and root.resolve()==root
             and stat.S_ISDIR(s.st_mode) and s.st_dev!=local_id[0],
             "Independent NAS review mount not established")
        def inventory():
            need(assert_mount(root,"ro")==identity,"NAS review mount changed")
            s=root.lstat()
            need((s.st_dev,s.st_ino)==root_id and stat.S_ISDIR(s.st_mode),
                 "NAS review root changed")
            entries=sorted(os.listdir(root))
            need(len(entries)<=10000 and set(entries)<=set(rows),
                 "Unexpected NAS inventory; preserve and reconcile")
            return entries
        entries=inventory()
        for run in entries:
            need(assert_mount(root,"ro")==identity,"NAS review mount changed")
            directory=root/run
            s=directory.lstat()
            need(stat.S_ISDIR(s.st_mode) and s.st_dev==root_id[0]
                 and directory.resolve()==directory,"Unsafe NAS set directory")
            args=(directory,rows[run]["target"],rows[run]["manifest"])
            actual=verify(*args) if budget is None else verify(*args,budget=budget)
            need(actual==rows[run],"NAS inventory receipt mismatch")
            after=directory.lstat()
            need((after.st_dev,after.st_ino)==(s.st_dev,s.st_ino)
                 and stat.S_ISDIR(after.st_mode),"NAS set identity changed")
            (verified_historical if run in historical_ids else verified).append(actual)
        need(inventory()==entries,"NAS inventory changed during review")
        if budget is not None:
            budget.check()
    private_dir(local_root)
    need((local_root.stat().st_dev,local_root.stat().st_ino)==local_id,
         "Local review root changed")
    if budget is not None:
        budget.check()
    missing=set(rows)-set(entries)
    return {"nas":tuple(verified),"missing":tuple(sorted(missing-historical_ids)),
            "historical_nas":tuple(verified_historical),
            "historical_missing":tuple(sorted(missing&historical_ids)),
            "nas_live_verified":True,"publication_authorized":False,
            "deletion_authorized":False,"replay_authorized":False}


def review_preserved_entries(scope,pin,local_root,mount,assert_mount):
    """Separate read-only reconciliation of explicitly pinned nonbackup entries.

    Never relax review_nas_inventory or count these as backup copies. The
    independent reviewer supplies exact names, member sizes/hashes and budget;
    this is not discovery, deletion, cleanup, replay or scheduling authority.
    The caller holds the shared maintenance lock and authenticates the scope
    and private NAS mount; remote writer exclusion remains a prerequisite.
    """
    import hashlib
    from boot_identity import digest
    hex64=lambda v:type(v) is str and re.fullmatch("[0-9a-f]{64}",v) is not None
    runid=lambda v:type(v) is str and re.fullmatch("[0-9a-f]{32}",v) is not None
    need(type(scope) is dict and set(scope)==
         {"schema","target","complete","preserved","byte_budget"}
         and type(scope["schema"]) is int and scope["schema"]==1
         and hex64(scope["target"]) and hex64(pin) and digest(scope)==pin
         and type(scope["byte_budget"]) is int and 0<=scope["byte_budget"]<=64*1024*1024,
         "Preserved inventory scope mismatch")
    complete=scope["complete"]
    extras=scope["preserved"]
    need(type(complete) is list and len(complete)<=10000
         and all(runid(n) for n in complete) and complete==sorted(set(complete))
         and type(extras) is dict and 0<len(extras)<=100
         and len(complete)+len(extras)<=10000,"Invalid preserved inventory")
    total=0
    for name,entry in extras.items():
        need(type(name) is str and type(entry) is dict and set(entry)=={"kind","members"}
             and ((entry["kind"]=="partial" and re.fullmatch(r"\.partial-[0-9a-f]{32}",name))
                  or (entry["kind"]=="test" and re.fullmatch(r"(?:test|fixture)-[A-Za-z0-9_-]{1,80}",name)))
             and type(entry["members"]) is dict
             and set(entry["members"])<=FILES|{"manifest.json","COMPLETE"},
             "Invalid preserved entry")
        for item in entry["members"].values():
            need(type(item) is dict and set(item)=={"bytes","sha256"}
                 and type(item["bytes"]) is int and item["bytes"]>=0 and hex64(item["sha256"]),
                 "Invalid preserved member")
            total+=item["bytes"]
    need(total<=scope["byte_budget"],"Preserved inventory exceeds byte budget")
    local_root=Path(local_root)
    private_dir(local_root)
    local_id=(local_root.stat().st_dev,local_root.stat().st_ino)
    need(local_root.is_absolute() and local_root.resolve()==local_root,"Unsafe local review root")
    def fp(s):
        return (s.st_dev,s.st_ino,s.st_mode,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
    read=0
    with mount("ro") as root:
        root=Path(root)
        identity=assert_mount(root,"ro")
        s=root.lstat()
        root_id=(s.st_dev,s.st_ino)
        need(identity is not None and stat.S_ISDIR(s.st_mode)
             and root.is_absolute() and root.resolve()==root and s.st_dev!=local_id[0],
             "Independent preserved review mount not established")
        def inventory():
            need(assert_mount(root,"ro")==identity
                 and (root.lstat().st_dev,root.lstat().st_ino)==root_id,
                 "Preserved review mount changed")
            need(set(os.listdir(root))==set(complete)|set(extras),
                 "Unreconciled preserved inventory; HOLD")
        inventory()
        for name,entry in sorted(extras.items()):
            directory=root/name
            fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                first=fp(os.fstat(fd))
                need(first[0]==root_id[0] and first==fp(directory.lstat())
                     and set(os.listdir(fd))==set(entry["members"]),"Preserved directory mismatch")
                observed={}
                for member,item in sorted(entry["members"].items()):
                    need(assert_mount(root,"ro")==identity,"Preserved review mount changed")
                    with os.fdopen(os.open(member,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,
                                           dir_fd=fd),"rb") as stream:
                        before=os.fstat(stream.fileno())
                        need(stat.S_ISREG(before.st_mode) and before.st_dev==root_id[0]
                             and before.st_nlink==1 and before.st_size==item["bytes"],
                             "Preserved member identity or size mismatch")
                        h=hashlib.sha256()
                        size=0
                        while True:
                            chunk=stream.read(min(1024*1024,item["bytes"]-size+1))
                            if not chunk:
                                break
                            size+=len(chunk)
                            read+=len(chunk)
                            need(size<=item["bytes"] and read<=scope["byte_budget"],
                                 "Preserved member grew or byte budget exceeded")
                            h.update(chunk)
                        need(size==item["bytes"] and h.hexdigest()==item["sha256"]
                             and fp(before)==fp(os.fstat(stream.fileno()))==
                                 fp(os.stat(member,dir_fd=fd,follow_symlinks=False)),
                             "Preserved member bytes changed or mismatch")
                        observed[member]=fp(before)
                need(set(os.listdir(fd))==set(observed)
                     and all(fp(os.stat(n,dir_fd=fd,follow_symlinks=False))==v
                             for n,v in observed.items())
                     and fp(os.fstat(fd))==first==fp(directory.lstat()),
                     "Preserved directory changed")
            finally:
                os.close(fd)
        inventory()
        need(digest(scope)==pin and read==total,"Preserved review scope changed")
    private_dir(local_root)
    need((local_root.stat().st_dev,local_root.stat().st_ino)==local_id,
         "Local preserved review root changed")
    return {"status":"PRESERVED_ENTRIES_REVIEW_ONLY","scope":pin,
            "preserved_count":len(extras),"bytes_verified":read,
            "complete_backups_verified":False,"inventory_admission_authorized":False,
            "publication_authorized":False,"deletion_authorized":False,
            "replay_authorized":False}
