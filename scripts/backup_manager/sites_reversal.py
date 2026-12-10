"""Explicit pre-admission storage reversal, library only, never automatic.

Caller must prove continuous exclusion of new writes since the original switch,
actual held apps/ingress, complete namespace inventory and block mapping.
Independent latest installation anchor and separate reversal authorization
are mandatory. No service commands, activation, formatting, cleanup or CLI.
"""
import json
import os
import stat
from pathlib import Path
import installation_history as history
from capture_local import syncdir
from hold_resume import exclusive_lock
from publish_nas import rename_noreplace
from sites_migration import command, mounts, need
from sites_storage_review import (
    compare, dev, original_evidence, review_digest, verify_mount,
)


def reverse(scope, pin, migration, migration_pin, plan, latest, *,
            verify_held, verify_block, acknowledge):
    """Reverse only a completed, never-admitted switch. No retry on failure.

    verify_held must establish continuous no-new-writes AND current hold,
    including all relevant namespaces; verify_block authenticates the exact
    device. Acknowledge must durably retain the separate attempt receipt
    independently and return its exact contents. No callback proves itself.
    """
    need(os.geteuid() == 0 and type(scope) is dict and set(scope) ==
         {"schema", "migration", "latest", "attempt", "placeholder"} and
         type(scope["schema"]) is int and scope["schema"] == 1 and
         review_digest(scope) == pin and scope["migration"] == migration_pin
         and review_digest(migration) == migration_pin and
         scope["latest"] == latest and type(latest) is dict
         and type(latest.get("seq")) is int and latest["seq"] == 4,
         "Reversal requires exact pre-admission scope and latest phase 4")
    hs, hp = migration["history"], migration["history_pin"]
    journal, lock = history.scope_paths(hs, hp)
    need(review_digest(plan) == hs["plan"], "Reversal plan mismatch")
    sites, retained, stage, block, attempt, placeholder = (
        history.canonical(p) for p in (
            plan["sites"], plan["retained"], migration["stage"],
            migration["block"], scope["attempt"], scope["placeholder"]))
    work = journal.parent
    need((attempt, placeholder) == history.reversal_paths(journal),
         "Reversal requires fixed custody paths")
    need(work == retained.parent == stage.parent == attempt.parent == placeholder.parent
         and len({journal, retained, stage, attempt, placeholder, history.public_path(journal)}) == 6
         and work != sites and work not in sites.parents and sites not in work.parents
         and lock not in (attempt, placeholder) and attempt not in lock.parents
         and placeholder not in lock.parents and Path("/dev") in block.parents,
         "Overlapping reversal paths")
    need(all(callable(f) for f in (verify_held, verify_block, acknowledge)),
         "Missing reversal evidence callbacks")
    protected, device = plan["protected"], plan["device"]
    fsid = migration["fs_uuid"]

    with exclusive_lock(lock):
        workid = history.private(work.lstat())
        parentid = history.ident(sites.parent.lstat())
        lockid = history.ident(lock.lstat())
        need(dev(work) == dev(sites.parent) == protected and protected != device,
             "Wrong reversal storage")
        history.require_no_reversal(journal)
        history.require_no_public(journal)
        blockid = None

        def guard():
            nonlocal blockid
            need(review_digest(scope) == pin and review_digest(migration) == migration_pin
                 and review_digest(plan) == hs["plan"] and scope["latest"] == latest
                 and history.private(work.lstat()) == workid
                 and history.ident(sites.parent.lstat()) == parentid
                 and history.ident(lock.lstat()) == lockid
                 and work.resolve() == work and sites.parent.resolve() == sites.parent
                 and dev(work) == dev(sites.parent) == protected,
                 "Reversal custody changed")
            history.matched(journal, hp, latest)
            need(verify_held() is None, "Invalid held evidence callback")
            s = block.stat()
            need(block.resolve() == block and stat.S_ISBLK(s.st_mode) and
                 "%d:%d" % (os.major(s.st_rdev), os.minor(s.st_rdev)) == device,
                 "Wrong reversal block")
            current = (s.st_dev, s.st_ino, s.st_rdev)
            if blockid is None:
                blockid = current
            need(blockid == current and verify_block(block, device, fsid) is None,
                 "Reversal block changed")
            fields = command("blkid", "-p", "-s", "UUID", "-s", "TYPE",
                             "-o", "export", str(block)).splitlines()
            need(fields.count("UUID=" + fsid) == 1 and fields.count("TYPE=ext4") == 1
                 and sum(x.startswith("UUID=") for x in fields) == 1
                 and sum(x.startswith("TYPE=") for x in fields) == 1,
                 "Wrong reversal filesystem")
            need(original_evidence(retained) == plan["original"],
                 "Retained original changed")

        def mount_id():
            m = verify_mount(sites, device, protected, "rw")
            need({"nosuid", "nodev"} <= m.options, "Unexpected migration mount flags")
            # Pin raw kernel mount record in addition to parsed mount fields.
            rows = [line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                    if line.split()[2] == device]
            need(len(rows) == 1, "Unexpected mount inventory")
            return m, rows[0]

        guard()
        mounted = mount_id()
        need(compare(retained, sites)["verified"], "Migrated tree differs")
        guard()
        need(mount_id() == mounted, "Migration mount changed")
        attempt.mkdir(mode=0o700)
        syncdir(work)

        def mark(name, value):
            raw = history.encode(value)
            with os.fdopen(os.open(attempt / name, os.O_WRONLY | os.O_CREAT |
                                   os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            syncdir(attempt)

        receipt = {"schema": 1, "scope": pin, "latest": latest,
                   "phase": "REVERSAL_ATTEMPTED"}
        mark("001-attempted.json", receipt)
        raw_receipt = history.encode(receipt)
        ack = acknowledge(json.loads(raw_receipt))
        need(type(ack) is dict and history.encode(ack) == raw_receipt
             and review_digest(scope) == pin, "Reversal anchor not acknowledged")
        guard()
        need(mount_id() == mounted and compare(retained, sites)["verified"],
             "Migrated tree or mount changed before reversal")
        command("sync", "-f", str(sites), timeout=600)
        guard()
        need(mount_id() == mounted, "Migration mount changed before unmount")
        command("umount", "--no-mtab", str(sites))
        guard()
        need(not any(m.device == device or m.point == sites or sites in m.point.parents
                     for m in mounts()), "Dedicated filesystem still mounted")
        s = sites.lstat()
        need(stat.S_ISDIR(s.st_mode) and stat.S_IMODE(s.st_mode) == 0
             and s.st_uid == 0 and sites.resolve() == sites and dev(sites) == protected
             and not any(sites.iterdir()), "Unsafe underlying placeholder")
        rename_noreplace(sites, placeholder)
        syncdir(sites.parent)
        syncdir(work)
        guard()
        need(not os.path.lexists(sites) and history.ident(placeholder.lstat()) ==
             history.ident(s), "Placeholder changed")
        rename_noreplace(retained, sites)
        syncdir(sites.parent)
        syncdir(work)
        need(verify_held() is None and verify_block(block, device, fsid) is None
             and original_evidence(sites) == plan["original"]
             and not os.path.lexists(retained)
             and not any(m.device == device or m.point == sites or sites in m.point.parents
                         for m in mounts()), "Reversed state not verified")
        history.matched(journal, hp, latest)
        result = {"schema": 1, "scope": pin, "latest": latest,
                  "phase": "ORIGINAL_RESTORED_HELD"}
        mark("002-verified.json", result)
        return {"status": result["phase"], "dedicated_filesystem_retained": True,
                "admission_authorized": False, "deployment_authorized": False}
