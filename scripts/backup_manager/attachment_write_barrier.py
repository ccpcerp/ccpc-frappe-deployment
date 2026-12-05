"""Review-only verification of a dedicated read-only attachment filesystem.

No mount/remount operations or target selection. A read-only bind mount
alone is NOT a writer barrier. Require a whole filesystem superblock
read-only, an exact dedicated mount identity, and no nested mounts.
A caller must prove ownership/exclusivity and correct attachment/config
paths before taking a production capture; not a live adapter.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import re


class BoundaryError(RuntimeError):
    pass


def need(ok,msg):
    if not ok:
        raise BoundaryError(msg)


def unescape(s):
    return re.sub(r"\\(040|011|012|134)",lambda m:chr(int(m[1],8)),s)


@dataclass(frozen=True)
class Mount:
    device: str
    root: Path
    point: Path
    options: frozenset
    fstype: str
    super_options: frozenset


def parse_mountinfo(text):
    records=[]
    for line in text.splitlines():
        f=line.split()
        need(len(f)>=10 and "-" in f,"Malformed mountinfo")
        i=f.index("-")
        need(i>=6 and len(f)==i+4 and re.fullmatch(r"[0-9]+:[0-9]+",f[2]),
             "Malformed mount identity")
        records.append(Mount(f[2],Path(unescape(f[3])),Path(unescape(f[4])),
                             frozenset(f[5].split(",")),f[i+1],frozenset(f[i+3].split(","))))
    need(bool(records),"Missing mountinfo")
    return records


def check_mounts(records,root,device,protected_device,*,synthetic=False):
    """Pure check: protected_device is the shared Docker/host storage device.
    Caller supplies trusted fresh mountinfo and exact enrolled device.
    """
    root=Path(root)
    need(root.is_absolute() and root!=Path("/") and ".." not in root.parts
         and re.fullmatch(r"[0-9]+:[0-9]+",device) and
         re.fullmatch(r"[0-9]+:[0-9]+",protected_device) and device!=protected_device,
         "Not a dedicated filesystem")
    found=[m for m in records if m.point==root]
    need(len(found)==1,"Missing or stacked dedicated mount")
    m=found[0]
    allowed={"ext4","xfs"}|({"tmpfs"} if synthetic else set())
    need(m.device==device and m.root==Path("/") and m.fstype in allowed,
         "Unexpected filesystem identity")
    need("ro" in m.options and "rw" not in m.options and
         "ro" in m.super_options and "rw" not in m.super_options,
         "Whole filesystem not read-only")
    need(not any(root in x.point.parents for x in records),"Nested mount under capture root")
    need(all("ro" in x.super_options and "rw" not in x.super_options
             for x in records if x.device==device),"Writable superblock alias")
    return m


def verify_readonly(root,device,protected_device,*,synthetic=False):
    """Read-only current namespace check; no claim about untrusted root.
    Whole superblock read-only is enforced by the kernel, not file flags.
    The caller must verify all capture paths are inside this exact mount.
    """
    root=Path(root)
    need(root.resolve()==root and root.is_dir(),"Unsafe filesystem root")
    def snapshot():
        return check_mounts(parse_mountinfo(Path("/proc/self/mountinfo").read_text()),
                            root,device,protected_device,synthetic=synthetic)
    first=snapshot()
    st=root.stat()
    need("%d:%d"%(os.major(st.st_dev),os.minor(st.st_dev))==device
         and os.statvfs(root).f_flag&os.ST_RDONLY,"Kernel read-only identity not confirmed")
    need(snapshot()==first,"Mount changed during verification")
    return first
