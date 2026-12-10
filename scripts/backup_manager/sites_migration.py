"""Guarded storage-only migration component, NOT a production CLI.

Caller must supply independently authenticated scope, held ingress/application/
writer evidence and exact block mapping verification. The anchor callback must
durably acknowledge the exact latest anchor outside the journal. This module
does not establish those facts, activate a device, start/stop services, change
fstab, authorize production, or automatically reverse/cleanup a failed switch.
Only phases BASELINE_VERIFIED through MOUNTED_VERIFIED are supported.
"""
import os
import re
import stat
import subprocess
from pathlib import Path

import installation_history as history
from attachment_write_barrier import parse_mountinfo
from capture_local import syncdir
from hold_resume import exclusive_lock
from publish_nas import rename_noreplace
from sites_storage_review import (
    compare, dev, installation_review, original_evidence, review_digest,
    verify_mount, INSTALL_PHASES,
)


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def command(*args, timeout=60):
    p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=timeout, env={"LC_ALL": "C",
                                             "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    need(p.returncode == 0, "Storage command failed: " + args[0])
    return p.stdout.decode()


def mounts():
    return parse_mountinfo(Path("/proc/self/mountinfo").read_text())


def execute(scope, pin, plan, *, verify_held, verify_block, acknowledge=None,
            nas_custody=False):
    """Copy and switch under one existing lock; leave applications held.

    verify_held() and verify_block(block, device, fs_uuid) must independently
    check actual evidence and raise on uncertainty (including namespace and
    writer custody). No caller-supplied boolean substitutes for those checks.
    acknowledge(anchor) must return the independently retained exact anchor.
    Explicit nas_custody=True constructs the reviewed NAS worker inside the
    same held lock; supplying another acknowledgment callback is forbidden.
    No recovery/replay after failure: inspect actual paths/mounts and history.
    """
    need(os.geteuid() == 0 and type(scope) is dict and set(scope) ==
         {"schema", "block", "fs_uuid", "stage", "history", "history_pin"}
         and type(scope["schema"]) is int and scope["schema"] == 1
         and review_digest(scope) == pin, "Migration scope mismatch")
    hs, hp = scope["history"], scope["history_pin"]
    journal, lock = history.scope_paths(hs, hp)
    need(type(plan) is dict and set(plan) ==
         {"schema", "sites", "retained", "original", "device", "protected"}
         and review_digest(plan) == hs["plan"], "Migration plan mismatch")
    sites, retained, stage = (history.canonical(p) for p in
                             (plan["sites"], plan["retained"], scope["stage"]))
    block = history.canonical(scope["block"])
    fs_uuid = scope["fs_uuid"]
    need(Path("/dev") in block.parents and
         isinstance(fs_uuid, str) and re.fullmatch(
             r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", fs_uuid),
         "Invalid dedicated block scope")
    work = stage.parent
    reversal, placeholder = history.reversal_paths(journal)
    public = history.public_path(journal)
    need(work == retained.parent == journal.parent and
         len({stage, retained, journal, reversal, placeholder, public}) == 6 and
         sites != work and work not in sites.parents and
         sites not in work.parents and lock not in (stage, retained, journal) and
         not any(p in lock.parents or p == lock for p in
                 (stage, retained, journal, reversal, placeholder, public)),
         "Overlapping migration paths")
    need(callable(verify_held) and callable(verify_block)
         and type(nas_custody) is bool
         and ((nas_custody and acknowledge is None)
              or (not nas_custody and callable(acknowledge))),
         "Missing or conflicting independent evidence callbacks")

    with exclusive_lock(lock) as lock_fd:
        if nas_custody:
            worker = history.NasAnchorWorker(hs, hp, lock_fd)
            acknowledge = worker.acknowledge
        lock_id = history.ident(lock.lstat())
        work_id = history.private(work.lstat())
        parent_id = history.ident(sites.parent.lstat())
        protected, device = plan["protected"], plan["device"]
        need(dev(work) == dev(sites.parent) == protected and
             device != protected, "Wrong original storage")
        block_id = None
        anchor = None

        def guard():
            nonlocal block_id
            need(review_digest(scope) == pin and review_digest(plan) == hs["plan"]
                 and history.ident(lock.lstat()) == lock_id
                 and history.private(work.lstat()) == work_id
                 and history.ident(sites.parent.lstat()) == parent_id
                 and work.resolve() == work and sites.parent.resolve() == sites.parent
                 and dev(work) == dev(sites.parent) == protected,
                 "Migration custody changed")
            history.require_no_reversal(journal)
            history.require_no_public(journal)
            if anchor is not None:
                history.matched(journal, hp, anchor)
            need(verify_held() is None, "Invalid held evidence callback")
            s = block.stat()
            need(block.resolve() == block and stat.S_ISBLK(s.st_mode)
                 and "%d:%d" % (os.major(s.st_rdev), os.minor(s.st_rdev)) == device,
                 "Dedicated block changed")
            current = (s.st_dev, s.st_ino, s.st_rdev)
            if block_id is None:
                block_id = current
            need(current == block_id, "Dedicated block replaced")
            need(verify_block(block, device, fs_uuid) is None,
                 "Invalid block evidence callback")
            fields = command("blkid", "-p", "-s", "UUID", "-s", "TYPE",
                             "-o", "export", str(block)).splitlines()
            need(fields.count("UUID=" + fs_uuid) == 1 and
                 fields.count("TYPE=ext4") == 1 and
                 sum(x.startswith("UUID=") for x in fields) == 1 and
                 sum(x.startswith("TYPE=") for x in fields) == 1,
                 "Wrong dedicated filesystem signature")

        def unmounted():
            need(not any(m.device == device for m in mounts()),
                 "Dedicated filesystem already mounted")

        def original():
            need(not any(m.point == sites or sites in m.point.parents for m in mounts())
                 and original_evidence(sites) == plan["original"],
                 "Original sites changed")

        def advance(phase):
            nonlocal anchor
            guard()
            if anchor is None:
                need(phase == INSTALL_PHASES[0], "Wrong initial phase")
                journal.mkdir(mode=0o700)
                syncdir(work)
                seq, prev, ident = 1, "0" * 64, history.private(journal.lstat())
            else:
                seq, prev = anchor["seq"] + 1, anchor["head"]
                ident = (anchor["device"], anchor["inode"])
                need(phase == INSTALL_PHASES[seq-1] and seq <= 4,
                     "Unexpected migration transition")
            anchor = history.write_marker(journal, hp, seq, prev, ident)
            ack = acknowledge(dict(anchor))
            need(type(ack) is dict and history.encode(ack) == history.encode(anchor),
                 "Independent anchor not acknowledged; HOLD")
            guard()

        def mount_at(point):
            guard()
            unmounted()
            need(point.resolve() == point and point.is_dir()
                 and dev(point) == protected and not any(point.iterdir())
                 and not any(m.point == point or point in m.point.parents for m in mounts()),
                 "Unsafe mount destination")
            command("mount", "--no-mtab", "-t", "ext4", "-o",
                    "rw,nosuid,nodev", str(block), str(point))
            guard()
            m = verify_mount(point, device, protected, "rw")
            need({"nosuid", "nodev"} <= m.options, "Unsafe mount flags")
            return m

        guard()
        need(not any(os.path.lexists(p) for p in (stage, retained, journal)),
             "Prior migration attempt or occupied path; HOLD")
        unmounted()
        original()
        advance("BASELINE_VERIFIED")
        stage.mkdir(mode=0o700)
        syncdir(work)
        staged_mount = mount_at(stage)
        # Only the standard empty directory from the freshly prepared ext4.
        need(sorted(p.name for p in stage.iterdir()) == ["lost+found"],
             "Fresh filesystem inventory differs")
        lost = stage / "lost+found"
        need(stat.S_ISDIR(lost.lstat().st_mode) and lost.resolve() == lost
             and dev(lost) == device and not any(lost.iterdir()),
             "Unexpected lost+found contents")
        lost.rmdir()
        guard()
        original()
        command("rsync", "-aHAX", "--numeric-ids", "--modify-window=-1",
                "--one-file-system", str(sites) + "/", str(stage) + "/",
                timeout=600)
        guard()
        need(verify_mount(stage, device, protected, "rw") == staged_mount
             and compare(sites, stage)["verified"], "Staged copy mismatch")
        original()
        command("sync", "-f", str(stage), timeout=600)
        advance("COPY_VERIFIED")
        need(verify_mount(stage, device, protected, "rw") == staged_mount
             and compare(sites, stage)["verified"], "Staged copy changed")
        command("umount", "--no-mtab", str(stage))
        unmounted()
        guard()
        original()
        # External acknowledgment must precede the first path mutation.
        advance("SWITCH_ATTEMPTED")
        original()
        need(not os.path.lexists(retained), "Retained path occupied")
        rename_noreplace(sites, retained)
        syncdir(sites.parent)
        syncdir(work)
        guard()
        need(original_evidence(retained) == plan["original"]
             and not os.path.lexists(sites), "Retained original mismatch")
        sites.mkdir(mode=0o000)
        syncdir(sites.parent)
        final_mount = mount_at(sites)
        need(compare(retained, sites)["verified"] and
             original_evidence(retained) == plan["original"],
             "Mounted copy or original mismatch")
        command("sync", "-f", str(sites), timeout=600)
        advance("MOUNTED_VERIFIED")
        phases = list(INSTALL_PHASES[:4])
        reviewed = installation_review(
            plan, hs["plan"], phases,
            review_digest({"plan": hs["plan"], "phases": phases}),
            all_apps_held=True, new_writes_excluded=True)
        need(reviewed["original_bytes_verified"] and reviewed["mount_verified"]
             and verify_mount(sites, device, protected, "rw") == final_mount,
             "Final migration review failed")
        guard()
        return {"status": "MOUNTED_VERIFIED_HELD", "anchor": dict(anchor),
                "original_retained": True, "admission_authorized": False,
                "deployment_authorized": False}
