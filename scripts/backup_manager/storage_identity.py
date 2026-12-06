"""Read-only kernel storage identity checks; review only, not enrollment.

Caller must supply authenticated LV/VG UUIDs and the complete enrolled list
of host-root daemon processes. No namespace switching, device writes or LVM
commands. Kernel DM identity alone does not establish PV topology or health.
"""
import os
import re
import stat
from pathlib import Path
from attachment_write_barrier import parse_mountinfo
from sites_storage_review import verify_mount


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def lvm_id(vg_uuid, lv_uuid):
    pattern = r"[A-Za-z0-9]{6}(?:-[A-Za-z0-9]{4}){5}-[A-Za-z0-9]{6}"
    need(all(isinstance(x, str) and re.fullmatch(pattern, x)
             for x in (vg_uuid, lv_uuid)), "Invalid enrolled LVM UUID")
    return "LVM-" + vg_uuid.replace("-", "") + lv_uuid.replace("-", "")


def verify_lvm_device(block, vg_uuid, lv_uuid):
    """Authenticate exact active LV via kernel DM UUID; reject partitions,
    non-DM devices and layered DM UUID suffixes. No PV or segment proof."""
    block = Path(block)
    expected = lvm_id(vg_uuid, lv_uuid)
    need(block.is_absolute(), "Expected absolute block path")
    def snapshot():
        s = block.stat()
        need(stat.S_ISBLK(s.st_mode), "Not a block device")
        device = "%d:%d" % (os.major(s.st_rdev), os.minor(s.st_rdev))
        p = Path("/sys/dev/block") / device
        need((p / "dev").read_text().strip() == device, "Kernel device mismatch")
        need((p / "dm/uuid").read_text().strip() == expected,
             "Wrong enrolled device-mapper UUID")
        need((p / "ro").read_text().strip() == "0", "Read-only block device")
        return device, p.resolve(strict=True), s.st_rdev
    first = snapshot()
    need(snapshot() == first, "LVM device changed")
    return first[0]


def process_identity(pid):
    need(type(pid) is int and pid > 0, "Invalid PID")
    p = Path("/proc") / str(pid)
    raw = (p / "stat").read_text()
    end = raw.rfind(")")
    need(end > 0 and raw[:raw.index("(")].strip() == str(pid), "Invalid process stat")
    fields = raw[end+2:].split()
    need(len(fields) > 19 and fields[0] not in ("Z", "X", "x")
         and fields[19].isdigit(), "Process not live")
    ns = (p / "ns/mnt").stat()
    return (pid, int(fields[19]), ns.st_dev, ns.st_ino)


def verify_host_namespaces(root, device, protected_device, identities):
    """Check the exact RW dedicated mount from enrolled host-root processes.
    These are not container-internal mount views. Caller authenticates process
    roles, excludes privileged changes and checks the complete inventory.
    """
    root = Path(root)
    identities = tuple(identities)
    need(identities and all(type(x) is tuple and len(x) == 4
         and all(type(v) is int for v in x) for x in identities),
         "Missing or invalid process identities")
    need(len({x[0] for x in identities}) == len(identities),
         "Duplicate process identity")
    def inode(p):
        s = p.stat()
        return s.st_dev, s.st_ino
    def snapshot():
        host = verify_mount(root, device, protected_device, "rw")
        results = []
        for identity in identities:
            pid = identity[0]
            p = Path("/proc") / str(pid)
            need(process_identity(pid) == identity, "Process or namespace changed")
            need(inode(p / "root") == inode(Path("/")), "Not a host-root process")
            rows = parse_mountinfo((p / "mountinfo").read_text())
            exact = [r for r in rows if r.point == root]
            need(exact == [host] and sum(r.device == device for r in rows) == 1
                 and not any(root in r.point.parents for r in rows),
                 "Daemon mount missing, different, aliased or nested")
            view = p / "root" / root.relative_to("/")
            need(inode(view) == inode(root)
                 and not os.statvfs(view).f_flag & os.ST_RDONLY,
                 "Daemon path resolves to wrong inode or mode")
            need(process_identity(pid) == identity, "Process changed during check")
            results.append((identity, host, inode(view)))
        return tuple(results)
    first = snapshot()
    need(snapshot() == first, "Namespace evidence changed")
    return first
