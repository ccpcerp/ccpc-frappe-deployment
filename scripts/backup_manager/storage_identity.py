"""Read-only kernel storage identity checks; review only, not enrollment.

Caller must supply authenticated LV/VG UUIDs and the complete enrolled list
of host-root daemon processes. No namespace switching or device writes. Linear mapping proof uses scoped
read-only LVM/kernel reports; it does not establish physical disk health.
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


def check_container_mount(rows, destination, device):
    """Require a whole-device RW ext4 view, never a stale original bind.

    The destination is an independently pinned in-container path. Aliases
    and nested mounts are refused for this narrow sites-only contract.
    """
    destination = Path(destination)
    need(destination.is_absolute() and destination != Path("/")
         and ".." not in destination.parts, "Unsafe container sites path")
    exact = [r for r in rows if r.point == destination]
    need(len(exact) == 1, "Missing or stacked container sites mount")
    m = exact[0]
    need(m.device == device and m.root == Path("/") and m.fstype == "ext4"
         and "rw" in m.options and "ro" not in m.options
         and "rw" in m.super_options and "ro" not in m.super_options,
         "Wrong container sites filesystem or mode")
    need(sum(r.device == device for r in rows) == 1
         and not any(destination in r.point.parents for r in rows),
         "Container sites alias or nested mount")
    return m


def verify_container_sites(root, device, protected_device, destination, identities):
    """Read-only check of enrolled running application process mount views.

    Caller independently authenticates exact roles, container IDs and PIDs
    using fresh Docker evidence, and supplies exact running-prefix inventory.
    This is a snapshot, not a pre-start writer fence or startup authority.
    Phase ADMISSION_ATTEMPTED must precede any possible application writes.
    No process namespace entry or service action is performed here.
    """
    root, destination = Path(root), Path(destination)
    identities = tuple(identities)
    need(identities and all(type(x) is tuple and len(x) == 4
         and all(type(v) is int and v > 0 for v in x) for x in identities)
         and len({x[0] for x in identities}) == len(identities),
         "Missing or duplicate container process identities")
    def inode(p):
        s = p.stat()
        return s.st_dev, s.st_ino
    def snapshot():
        host = verify_mount(root, device, protected_device, "rw")
        expected = inode(root)
        results = []
        for identity in identities:
            p = Path("/proc") / str(identity[0])
            need(process_identity(identity[0]) == identity,
                 "Container process or namespace changed")
            rows = parse_mountinfo((p / "mountinfo").read_text())
            m = check_container_mount(rows, destination, device)
            view = p / "root" / destination.relative_to("/")
            need(inode(view) == expected
                 and not os.statvfs(view).f_flag & os.ST_RDONLY,
                 "Container sites inode or mode differs")
            need(process_identity(identity[0]) == identity,
                 "Container process changed during check")
            results.append((identity, m, expected))
        need(inode(root) == expected and
             verify_mount(root, device, protected_device, "rw") == host,
             "Host sites mount changed")
        return tuple(results)
    first = snapshot()
    need(snapshot() == first, "Container sites evidence changed")
    return first


def check_linear_table(text, pv_device, offset, sectors):
    """Exact single linear extent mapping in kernel 512-byte sectors."""
    need(isinstance(pv_device, str) and re.fullmatch(r"[0-9]+:[0-9]+", pv_device)
         and type(offset) is int and offset >= 0
         and type(sectors) is int and sectors > 0, "Invalid enrolled linear mapping")
    need(text.split() == ["0", str(sectors), "linear", pv_device, str(offset)],
         "Unexpected kernel device-mapper table")


def verify_linear_lv(block, pv, vg_uuid, lv_uuid, pv_uuid, offset, sectors):
    """Read-only proof of one enrolled linear LV mapping and underlying PV.
    Reject multi-segment, layered or alternate-PV mappings, not a generic LVM
    implementation. Enrollment must independently authenticate the actual
    physical disk/partition, UUIDs and exact offset/length. Not disk health proof.
    """
    import json
    import subprocess
    lvm_id(vg_uuid, pv_uuid)
    lvm_id(vg_uuid, lv_uuid)
    need(type(offset) is int and offset >= 0 and type(sectors) is int and sectors > 0,
         "Invalid enrolled mapping dimensions")
    pv = Path(pv)
    need(pv.is_absolute() and pv.resolve(strict=True) == pv
         and re.fullmatch(r"/dev/[A-Za-z0-9_/-]+", str(pv)), "Expected canonical PV path")
    def command(*args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=20,
                                env={"LC_ALL":"C", "PATH":"/usr/sbin:/usr/bin:/sbin:/bin"})
        need(result.returncode == 0, "Read-only LVM evidence unavailable")
        return result.stdout
    def snapshot():
        device = verify_lvm_device(block, vg_uuid, lv_uuid)
        s = pv.stat()
        need(stat.S_ISBLK(s.st_mode), "Not an enrolled PV block device")
        pd = "%d:%d" % (os.major(s.st_rdev), os.minor(s.st_rdev))
        need(pd != device, "LV cannot be its own PV")
        lv_sys = Path("/sys/dev/block") / device
        pv_sys = Path("/sys/dev/block") / pd
        need((pv_sys / "dev").read_text().strip() == pd
             and (pv_sys / "ro").read_text().strip() == "0"
             and (lv_sys / "dm/suspended").read_text().strip() == "0",
             "Block identity, write mode or suspension mismatch")
        need(not (pv_sys / "dm").exists() and not list((pv_sys / "slaves").iterdir()),
             "Layered PV not supported")
        slaves = list((lv_sys / "slaves").iterdir())
        need(len(slaves) == 1 and (slaves[0] / "dev").read_text().strip() == pd,
             "Unexpected kernel PV dependency")
        need(int((lv_sys / "size").read_text()) == sectors
             and offset + sectors <= int((pv_sys / "size").read_text()),
             "Kernel mapping length or PV bounds mismatch")
        major, minor = device.split(":")
        table = command("/usr/sbin/dmsetup", "table", "-j", major, "-m", minor)
        check_linear_table(table, pd, offset, sectors)
        # Scope metadata reads to the exact canonical PV, never scan other disks.
        config = ('devices { use_devicesfile=0 filter=["a|^'+str(pv)+'$|","r|.*|"] '
                  'global_filter=["a|^'+str(pv)+'$|","r|.*|"] }')
        raw = command("/usr/sbin/pvs", "--readonly", "--devices", str(pv),
                      "--config", config, "--reportformat", "json",
                      "-o", "pv_name,pv_uuid,vg_uuid,pv_attr", str(pv))
        rows = json.loads(raw)["report"]
        need(len(rows) == 1 and len(rows[0]["pv"]) == 1, "Ambiguous PV report")
        row = rows[0]["pv"][0]
        need(row["pv_uuid"] == pv_uuid and row["vg_uuid"] == vg_uuid
             and Path(row["pv_name"]).resolve(strict=True) == pv
             and row["pv_attr"] == "a--", "Unexpected enrolled PV metadata")
        return (device, pd, lv_sys.resolve(strict=True), pv_sys.resolve(strict=True),
                table, row)
    first = snapshot()
    need(snapshot() == first, "Linear LV evidence changed")
    return first[0]


def validate_storage_scope(scope, pinned):
    """Exact reviewed scope; pin comes from separate authenticated custody."""
    from boot_identity import digest
    from boot_evidence import BOOT_ID
    keys = {"schema", "sites", "block", "pv", "vg_uuid", "lv_uuid",
            "pv_uuid", "offset", "sectors", "fs_uuid", "protected_paths", "daemon_roles"}
    need(type(scope) is dict and set(scope) == keys and type(scope["schema"]) is int
         and scope["schema"] == 1 and isinstance(pinned, str)
         and re.fullmatch(r"[0-9a-f]{64}", pinned) and digest(scope) == pinned,
         "Storage scope pin mismatch")
    def canonical(p):
        return isinstance(p, str) and Path(p).is_absolute() and str(Path(p)) == p and ".." not in Path(p).parts
    need(all(canonical(scope[k]) for k in ("sites", "block", "pv"))
         and scope["sites"] != "/" and scope["block"] != scope["pv"]
         and scope["block"].startswith("/dev/") and scope["pv"].startswith("/dev/"),
         "Invalid storage paths")
    protected = scope["protected_paths"]
    need(type(protected) is list and len(protected) >= 2
         and all(canonical(p) for p in protected) and "/" in protected
         and len(set(protected)) == len(protected)
         and not any(Path(p) == Path(scope["sites"]) or Path(scope["sites"]) in Path(p).parents
                     for p in protected), "Incomplete or conflicting protected paths")
    roles = scope["daemon_roles"]
    need(type(roles) is list and roles and all(isinstance(r, str) and
         re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", r) for r in roles)
         and roles == sorted(set(roles)), "Invalid daemon role inventory")
    lvm_id(scope["vg_uuid"], scope["lv_uuid"])
    lvm_id(scope["vg_uuid"], scope["pv_uuid"])
    need(type(scope["offset"]) is int and scope["offset"] >= 0
         and type(scope["sectors"]) is int and scope["sectors"] > 0
         and isinstance(scope["fs_uuid"], str) and re.fullmatch(BOOT_ID, scope["fs_uuid"]),
         "Invalid enrolled mapping or filesystem")
    return scope


def verify_storage_scope(scope, pinned, identities):
    """Combine real LVM, ext4, protected-path and daemon namespace evidence.

    The caller supplies authenticated role-to-process receipts for a complete
    enrolled inventory and excludes concurrent privileged changes. No
    enrollment, physical health, writer exclusion or live admission authority.
    """
    from boot_evidence import verify_boot_mount, kernel_boot_id
    from sites_storage_review import dev
    validate_storage_scope(scope, pinned)
    need(type(identities) is dict and set(identities) == set(scope["daemon_roles"]),
         "Wrong daemon role inventory")
    def snapshot():
        validate_storage_scope(scope, pinned)
        boot = kernel_boot_id()
        protected = tuple(dev(p) for p in scope["protected_paths"])
        block = verify_linear_lv(scope["block"], scope["pv"], scope["vg_uuid"],
                                 scope["lv_uuid"], scope["pv_uuid"], scope["offset"],
                                 scope["sectors"])
        need(verify_boot_mount(scope["sites"], scope["block"], scope["protected_paths"],
                               scope["fs_uuid"]) == block, "Filesystem and LV disagree")
        views = verify_host_namespaces(scope["sites"], block,
                                       protected[scope["protected_paths"].index("/")],
                                       tuple(identities[r] for r in scope["daemon_roles"]))
        need(block not in protected, "Protected path shares sites device")
        return boot, block, protected, views
    first = snapshot()
    need(snapshot() == first, "Combined storage evidence changed")
    return (pinned, first)


class StorageGuard:
    """Boot-scoped evidence continuity; not a daemon role authenticator.

    Fresh process receipts come from an independently reviewed provider.
    A changed identity denies further progress; never silently rebind.
    """
    def __init__(self, scope, pinned, inspect_identities):
        validate_storage_scope(scope, pinned)
        self.scope = scope
        self.pinned = pinned
        self.inspect_identities = inspect_identities
        self.initial = None

    def __call__(self):
        current = verify_storage_scope(self.scope, self.pinned, self.inspect_identities())
        if self.initial is None:
            self.initial = current
        need(current == self.initial, "Boot storage continuity lost")
        return current


class MigrationStorageGuard:
    """Concrete read-only block and mounted evidence for initial migration.

    Exact independent storage/plan pins, live active LVM mapping, uncached
    filesystem signature and protected-path continuity. verify_block matches
    sites_migration.execute's callback; verify_mounted is an additional
    first-write precondition. Neither activates nor mounts an LV, proves
    writer exclusion, authenticates caller-supplied daemon roles, or starts
    an application. The live controller must bind a complete authenticated
    DaemonInspector and separately enforce actual hold and route evidence.
    """
    def __init__(self,scope,pin,plan,plan_pin,inspect_identities):
        from sites_storage_review import review_digest
        validate_storage_scope(scope,pin)
        need(type(plan) is dict and set(plan)==
             {"schema","sites","retained","original","device","protected"}
             and type(plan["schema"]) is int and plan["schema"]==1
             and review_digest(plan)==plan_pin and plan["sites"]==scope["sites"]
             and isinstance(plan["device"],str) and isinstance(plan["protected"],str)
             and re.fullmatch(r"[0-9]+:[0-9]+",plan["device"])
             and re.fullmatch(r"[0-9]+:[0-9]+",plan["protected"])
             and plan["device"]!=plan["protected"] and callable(inspect_identities),
             "Migration storage plan mismatch")
        self.scope,self.pin,self.plan,self.plan_pin=scope,pin,plan,plan_pin
        self.mounted=StorageGuard(scope,pin,inspect_identities)
        self.initial=None

    def verify_block(self,block,device,fs_uuid):
        import subprocess
        from boot_evidence import kernel_boot_id
        from sites_storage_review import review_digest,dev
        def snapshot():
            validate_storage_scope(self.scope,self.pin)
            need(review_digest(self.plan)==self.plan_pin
                 and self.plan["sites"]==self.scope["sites"]
                 and Path(block).is_absolute()
                 and Path(block).resolve(strict=True)==Path(block)
                 and Path(self.scope["block"]).resolve(strict=True)==Path(block)
                 and device==self.plan["device"] and fs_uuid==self.scope["fs_uuid"],
                 "Migration block scope mismatch")
            st=Path(block).stat()
            need(stat.S_ISBLK(st.st_mode),"Migration block is not a block device")
            mapping=verify_linear_lv(block,self.scope["pv"],self.scope["vg_uuid"],
                                     self.scope["lv_uuid"],self.scope["pv_uuid"],
                                     self.scope["offset"],self.scope["sectors"])
            need(mapping==device,"Migration block device mismatch")
            paths=tuple(Path(p) for p in self.scope["protected_paths"])
            protected=[]
            for p in paths:
                need(p.resolve(strict=True)==p,"Protected path not canonical")
                s=p.stat()
                protected.append((s.st_dev,s.st_ino,dev(p)))
            need(device not in {x[2] for x in protected}
                 and dev(Path(self.plan["sites"]).parent)==self.plan["protected"]
                 and dev(Path(self.plan["retained"]).parent)==self.plan["protected"],
                 "Migration protected storage mismatch")
            raw=subprocess.run(("/usr/sbin/blkid","-p","-s","UUID","-s","TYPE",
                                "-o","export",str(block)),capture_output=True,timeout=10,
                               env={"LC_ALL":"C","PATH":"/usr/sbin:/usr/bin"})
            need(raw.returncode==0,"Migration filesystem signature unavailable")
            fields=raw.stdout.decode().splitlines()
            need(fields.count("UUID="+fs_uuid)==1 and fields.count("TYPE=ext4")==1
                 and sum(x.startswith("UUID=") for x in fields)==1
                 and sum(x.startswith("TYPE=") for x in fields)==1,
                 "Migration filesystem UUID/type mismatch")
            return (kernel_boot_id(),st.st_dev,st.st_ino,st.st_rdev,mapping,tuple(protected))
        first=snapshot()
        need(snapshot()==first,"Migration storage evidence changed")
        if self.initial is None:
            self.initial=first
        need(first==self.initial,"Migration block or protected storage continuity lost")

    def verify_mounted(self):
        """Use immediately before first possible write, together with hold."""
        block=Path(self.scope["block"]).resolve(strict=True)
        self.verify_block(block,self.plan["device"],self.scope["fs_uuid"])
        self.mounted()
        m=verify_mount(self.scope["sites"],self.plan["device"],
                       self.plan["protected"],"rw")
        need({"nosuid","nodev"}<=m.options,"Unsafe migrated sites mount flags")
        self.verify_block(block,self.plan["device"],self.scope["fs_uuid"])
