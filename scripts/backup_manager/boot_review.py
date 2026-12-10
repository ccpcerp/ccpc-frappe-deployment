"""Step 9C review-only cold boot coordinator. No live adapter or systemd unit.

Requires a separately reviewed adapter, durable boot admission policy and
exclusive existing maintenance lock. Unresolved previous attempts are held,
not replayed. No backup, restore, remount, replacement or rollback operation.
"""
from pathlib import Path
import os
import re
from hold_resume import APPS, DATA, DOCKER, Journal, exclusive_lock, validate_ids, transition_guard

ORDER = DATA + APPS

def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def plan(ids, running, *, storage_verified, journals_clear, barriers_clear,
         ingress_held, policy_verified):
    """Evidence must be independently collected on this boot under lock.
    Only all-stopped cold starts qualify; partial starts require reconciliation.
    A returned plan is never live authority.
    """
    validate_ids(ids)
    need(set(running) == set(ORDER) and
         all(type(v) is bool for v in running.values()), "Unknown service state")
    for v in (storage_verified, journals_clear, barriers_clear,
              ingress_held, policy_verified):
        need(type(v) is bool and v, "Unverified boot prerequisite")
    need(not any(running.values()), "Partial or existing startup: inspect, no replay")
    return tuple((n, DOCKER + ("start", ids[n])) for n in ORDER)

def execute(ids, boot_id, lock_path, root, adapter, *, binding=None, storage_guard=None):
    """Synthetic/review contract: adapter must independently authenticate
    target and boot ID, mount LV/fs UUID and namespaces, exact proxy hold,
    all journals and barrier releases, policy and absence of other writers.
    assert_state rechecks exact running prefix, held routes and storage.
    ready checks actual dependency health, not merely a running container.
    Optional review storage_guard rechecks independently pinned storage under
    lock; existing synthetic adapters remain supported. No commands issued
    directly here; callbacks are not live proof.
    """
    validate_ids(ids)
    need(isinstance(boot_id, str) and re.fullmatch(
         r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", boot_id),
         "Invalid boot identity")
    root = Path(root)
    need(root.is_absolute() and root.resolve() == root, "Unsafe journal root")
    with exclusive_lock(lock_path) as lock_fd:
        directory = root / ("boot-" + boot_id)
        need(not os.path.lexists(directory), "Existing boot attempt: inspect, no replay")
        if binding is not None:
            binding.preflight_boot(ids, boot_id, lock_path, root, lock_fd=lock_fd)
            if binding.runtime_scope is not None:
                need(storage_guard is None, "Cannot replace enrolled storage guard")
                storage_guard = binding.runtime_scope.check_boot_storage
        if storage_guard is not None:
            storage_guard()
        if binding is not None:
            binding.check_public_config()
        evidence = adapter.preflight(ids, boot_id)
        commands = plan(ids, **evidence)
        j = Journal(directory)
        if binding is not None:
            binding.begin_boot(directory, ids, boot_id)
        j.mark("PREFLIGHT_PASS")
        started = ()
        try:
            for name, command in commands:
                adapter.assert_state(ids, started)
                if binding is not None:
                    binding.check_start(ids, started)
                if storage_guard is not None:
                    storage_guard()
                j.mark("START_" + name.upper() + "_ATTEMPTED")
                adapter.start(name, command, ids[name])
                started += (name,)
                adapter.assert_state(ids, started)
                adapter.ready(name, ids[name])
                if binding is not None:
                    binding.check_start(ids, started)
                if storage_guard is not None:
                    storage_guard()
                j.mark("START_" + name.upper() + "_PASS")
            adapter.assert_state(ids, started)
            adapter.assert_ready(ids)
            if binding is not None:
                binding.seal_epoch(directory, ids, boot_id, lock_fd=lock_fd)
            j.mark("CANDIDATE_READY")
            adapter.assert_state(ids, started)
            if binding is not None:
                binding.check_boot_epoch(directory, ids, boot_id, require_all=True)
            if storage_guard is not None:
                storage_guard()
            if binding is not None:
                binding.check_public_config()
            # Scoped binding sealed the current boot worker receipt with the epoch.
            if binding is not None:
                with transition_guard(binding.root):
                    j.mark("ADMISSION_ATTEMPTED")
            else:
                j.mark("ADMISSION_ATTEMPTED")
            adapter.open_ingress()
            adapter.assert_public(ids)
            if binding is not None:
                binding.check_public_https()
                binding.check_boot_epoch(directory, ids, boot_id, require_all=True)
            if storage_guard is not None:
                storage_guard()
            j.mark("PUBLIC_VERIFIED")
            # Commit evidence is not proof that the asynchronous supervisor
            # has kept ingress open. Verify again; on failure retain the
            # marker and append the existing nonterminal failure evidence.
            adapter.assert_public(ids)
            if binding is not None:
                binding.check_public_https()
                binding.check_boot_epoch(directory,ids,boot_id,require_all=True)
            if storage_guard is not None:
                storage_guard()
        except BaseException:
            try:
                adapter.hold_on_failure()
                j.mark("FAILURE_INGRESS_HELD")
            except BaseException:
                j.mark("FAILURE_INGRESS_UNVERIFIED")
            raise
        return "PUBLIC_VERIFIED"
