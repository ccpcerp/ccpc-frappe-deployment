"""Read-only, boot-scoped filesystem barrier release observation.

Pins the actual mount instance (mountinfo ID and parent ID), root inode and
explicit host-root process mount views before remount. Checks both VFS and
superblock flags without writing any data. This is not writer exclusion,
LV/UUID authentication, privilege fencing or proof against mount-ID reuse.
The scope and complete process inventory require independent custody;
a remount operation or newly discovered scope must not authorize itself.
"""
import os
import re
import stat
from pathlib import Path
from attachment_write_barrier import parse_mountinfo
from boot_evidence import BOOT_ID,kernel_boot_id
from boot_identity import digest
from storage_identity import process_identity

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def number(x):
    return type(x) is int and x>0

def device(s):
    return "%d:%d"%(os.major(s.st_dev),os.minor(s.st_dev))

def inode(path):
    s=Path(path).stat()
    return [s.st_dev,s.st_ino]

def mount_view(text,root,expected_device,fstype,mode):
    rows=parse_mountinfo(text)
    found=[(line.split(),m) for line,m in zip(text.splitlines(),rows) if m.point==root]
    need(len(found)==1,"Missing or stacked enrolled mount")
    fields,m=found[0]
    need(m.root==Path("/") and m.device==expected_device and m.fstype==fstype,
         "Wrong enrolled filesystem")
    other="ro" if mode=="rw" else "rw"
    need(mode in m.options and other not in m.options and
         mode in m.super_options and other not in m.super_options,
         "Filesystem mode not verified")
    need(sum(x.device==expected_device for x in rows)==1 and
         not any(root in x.point.parents for x in rows),
         "Unexpected filesystem alias or nested mount")
    need(fields[0].isdigit() and fields[1].isdigit() and
         int(fields[0])>0 and int(fields[1])>0,"Invalid mount identity")
    return [int(fields[0]),int(fields[1])]

def check_path(path,expected_device,mode):
    st=Path(path).stat()
    need(stat.S_ISDIR(st.st_mode) and device(st)==expected_device,
         "Filesystem path identity changed")
    need(bool(os.statvfs(path).f_flag&os.ST_RDONLY)==(mode=="ro"),
         "Kernel filesystem mode not verified")
    return [st.st_dev,st.st_ino]

def observe(root,protected,fstype,identities,mode,*,synthetic=False):
    """Candidate evidence only. Never discover/authorize process roles."""
    root,protected=Path(root),Path(protected)
    need(mode in ("ro","rw") and
         fstype in (("ext4","tmpfs") if synthetic else ("ext4",)) and
         root.is_absolute() and root.resolve()==root and root!=Path("/") and
         protected.is_absolute() and protected.resolve()==protected and
         root!=protected and root not in protected.parents,
         "Unsafe filesystem review paths")
    need(type(identities) is list and 0<len(identities)<=32 and
         all(type(x) is list and len(x)==4 and all(number(v) for v in x)
             for x in identities) and len({x[0] for x in identities})==len(identities)
         and identities==sorted(identities),"Invalid process inventory")
    d=device(root.stat())
    pd=device(protected.stat())
    need(d!=pd,"Filesystem shares protected storage")
    root_inode=check_path(root,d,mode)
    m=mount_view(Path("/proc/self/mountinfo").read_text(),root,d,fstype,mode)
    host=inode("/")
    views=[]
    for ident in identities:
        pid=ident[0]
        proc=Path("/proc")/str(pid)
        need(list(process_identity(pid))==ident and inode(proc/"root")==host,
             "Process identity or root changed")
        view=proc/"root"/root.relative_to("/")
        pm=mount_view((proc/"mountinfo").read_text(),root,d,fstype,mode)
        need(check_path(view,d,mode)==root_inode and list(process_identity(pid))==ident,
             "Process filesystem view changed")
        views.append({"process":ident,"mount":pm})
    need(check_path(root,d,mode)==root_inode and device(protected.stat())==pd and
         mount_view(Path("/proc/self/mountinfo").read_text(),root,d,fstype,mode)==m,
         "Filesystem observation changed")
    ns=Path("/proc/self/ns/mnt").stat()
    return {"schema":1,"boot_id":kernel_boot_id(),"namespace":[ns.st_dev,ns.st_ino],
            "root":str(root),"protected":str(protected),"device":d,"protected_device":pd,
            "fstype":fstype,"inode":root_inode,"mount":m,"views":views}

def validate(scope,pin,synthetic):
    need(type(scope) is dict and set(scope)=={"schema","boot_id","namespace","root","protected",
         "device","protected_device","fstype","inode","mount","views"} and
         type(scope["schema"]) is int and scope["schema"]==1 and isinstance(pin,str) and
         re.fullmatch("[0-9a-f]{64}",pin) and digest(scope)==pin,
         "Filesystem release scope mismatch")
    need(type(synthetic) is bool and scope["fstype"] in (("ext4","tmpfs") if synthetic else ("ext4",))
         and isinstance(scope["boot_id"],str) and re.fullmatch(BOOT_ID,scope["boot_id"]),
         "Unsupported filesystem or boot")
    for k in ("namespace","inode","mount"):
        need(type(scope[k]) is list and len(scope[k])==2 and all(number(x) for x in scope[k]),
             "Invalid filesystem identity")
    for k in ("device","protected_device"):
        need(isinstance(scope[k],str) and re.fullmatch("[0-9]+:[0-9]+",scope[k]),
             "Invalid device identity")
    need(scope["device"]!=scope["protected_device"],"Shared filesystem")
    for k in ("root","protected"):
        need(isinstance(scope[k],str) and str(Path(scope[k]))==scope[k],
             "Noncanonical filesystem path")
    views=scope["views"]
    need(type(views) is list and 0<len(views)<=32 and
         all(type(x) is dict and set(x)=={"process","mount"} and type(x["mount"]) is list
             and len(x["mount"])==2 and all(number(v) for v in x["mount"]) and
             type(x["process"]) is list and len(x["process"])==4 and
             all(number(v) for v in x["process"]) for x in views),"Invalid mount views")
    identities=[x["process"] for x in views]
    need(identities==sorted(identities) and len({x[0] for x in identities})==len(identities),
         "Duplicate or unordered process inventory")
    return identities

def verify(scope,pin,mode="rw",*,synthetic=False):
    """Repeat exact observation, compare to independent pre-barrier scope."""
    identities=validate(scope,pin,synthetic)
    for _ in range(2):
        actual=observe(scope["root"],scope["protected"],scope["fstype"],
                       identities,mode,synthetic=synthetic)
        need(actual==scope and digest(scope)==pin,"Filesystem mount instance or epoch changed")
    return {"schema":1,"scope":pin,"readwrite_observed":mode=="rw",
            "readonly_observed":mode=="ro","enrolled_views_verified":True,
            "all_barriers_clear":False,"writers_independently_excluded":False,
            "lv_identity_verified":False,"authorized":False}
