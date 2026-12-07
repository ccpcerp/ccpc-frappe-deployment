"""Step 8D: integrated recurring capture/resume REVIEW library.

No production entrypoint, live adapter, scheduler, replacement or mount command.
Only call from a separately reviewed adapter under the same maintenance lock.
All adapter operations must be bounded and independently verify exact target,
routes, writer barriers and release; successful callbacks alone are not evidence.
The existing manual first-capture package remains unchanged.
"""
from datetime import date
import os
from pathlib import Path
import re

from backup_set import verify
from capture_local import encode, private_dir, syncdir
from hold_resume import APPS, Journal, exclusive_lock, start_plan, validate_ids, journal_guard, transition_guard
from recurring_lifecycle import stop_command
from maintenance_admission import worker_receipt


class RunHeld(RuntimeError):
    """No replay. Read the immutable attempt journal and inspect actual state."""


def need(ok, msg):
    if not ok:
        raise RunHeld(msg)


def write_private(path, data):
    """Exclusive private receipt creation, independent of process umask."""
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def trusted_dir(p):
    p=Path(p)
    need(p.is_absolute() and p.resolve()==p, "Unsafe run directory")
    private_dir(p)
    return p


def execute(ids, target, slot_date, lock_path, runs_root, adapter, capture, publish, *, binding=None):
    """One daily attempt; no autonomous admission or scheduling.

    slot_date is an already reviewed Manila calendar date; this library does
    not decide that capture is due. The root is an enrolled private journal
    namespace, NOT an inventory scanned for ordinary backup sets.

    Adapter contract (must raise on mismatch; each call bounded):
      preflight(ids,target,slot_date): authenticate NEW enrollment, policy,
        fresh maintenance approval, no unresolved prior run, storage budget.
      close_ingress / assert_held(ids,stopped): exact route, drain, identities.
      stop_app(name,command,cid) / start_app(...): same IDs, reviewed process
        identity, bounded exit/readiness; no replacement or escalation.
      acquire_db / acquire_files: acquire exact independent barriers.
      check_db / check_files: continuous session identity and exact RO dataset.
      release_db / release_files: release only known acquired exact barrier,
        no retries; independent check_db_released/check_files_released prove
        actual release (a successful command or closed client is insufficient).
      assert_ready / open_ingress / assert_public: exact candidate service
        and independent public health; no production authority implied.
      hold_on_failure: exact ingress closure only, never replay app commands.
    capture(private_candidate_root,check_quiet) produces a native set. It
      must run all reads synchronously under both barriers and use check_quiet
      at each stage; no detached writer or dump. Only this coordinator can
      admit the verified candidate for publication. No scanner may bypass it.
    publish(path,receipt) independently verifies separate NAS provenance and
      readback, returns the exact verified receipt; failure never reholds.
    """
    validate_ids(ids)
    need(isinstance(target,str) and re.fullmatch("[0-9a-f]{64}",target), "Invalid target")
    need(type(slot_date) is date, "Expected reviewed Manila calendar date")
    root=trusted_dir(runs_root)
    lock_path=Path(lock_path)
    need(lock_path.is_absolute() and lock_path.resolve()==lock_path,"Unsafe lock path")
    directory=root/("daily-"+slot_date.isoformat())
    with exclusive_lock(lock_path):
        need(not os.path.lexists(directory),"Daily attempt already exists; inspect, no replay")
        epoch=None if binding is None else binding.preflight_daily(ids,target,lock_path,root)
        if binding is not None:
            binding.check_public_config()
        adapter.preflight(ids,target,slot_date)
        def bound():
            if binding is not None:
                binding.check_daily(ids,epoch)
        bound()
        if binding is not None:
            binding.check_daily_writable_storage(ids,epoch)
        j=Journal(directory)
        intent={"schema":1,"target":target,"slot":slot_date.isoformat(),"ids":ids,"mode":"recurring-review"}
        if binding is not None:
            intent.update(schema=2,epoch=epoch)
        write_private(directory/"intent.json",encode(intent))
        if binding is not None:
            write_private(directory/"admission-worker.json",encode(worker_receipt(epoch)))
        candidate=directory/"candidate-quarantine"
        candidate.mkdir(mode=0o700)
        syncdir(directory)
        stopped=()
        acquired=[]
        capture_error=None
        local=receipt=None
        hold_attempted=False
        public_resumed=False

        def phase(label):
            j.mark(label)

        def held():
            bound()
            adapter.assert_held(ids,stopped)

        def quiet():
            need(stopped==tuple(reversed(APPS)),"Applications not fully stopped")
            held()
            adapter.check_db()
            adapter.check_files()

        def released():
            bound()
            adapter.check_db_released()
            adapter.check_files_released()
            if binding is not None:
                binding.check_daily_writable_storage(ids,epoch)

        def release_known():
            # Even if one release fails, make one independently journaled
            # attempt to release the other known barrier. Never retry a
            # failed/ambiguous release or guess what an acquire did.
            errors=[]
            for name in reversed(acquired):
                try:
                    phase("RELEASE_"+name.upper()+"_ATTEMPTED")
                    getattr(adapter,"release_"+name)()
                    getattr(adapter,"check_"+name+"_released")()
                    phase("RELEASE_"+name.upper()+"_PASS")
                except BaseException as exc:
                    errors.append(exc)
                    try:
                        phase("RELEASE_"+name.upper()+"_UNVERIFIED")
                    except BaseException:
                        pass
            acquired.clear()
            if errors:
                raise RunHeld("Barrier release uncertain; no application restart") from errors[0]

        phase("PREFLIGHT_PASS")
        try:
            phase("HOLD_ATTEMPTED")
            hold_attempted=True
            adapter.close_ingress()
            held()
            phase("INGRESS_HELD")
            for n in reversed(APPS):
                phase("STOP_"+n.upper()+"_ATTEMPTED")
                adapter.stop_app(n,stop_command(ids,n),ids[n])
                stopped+=(n,)
                held()
                phase("STOP_"+n.upper()+"_PASS")
            try:
                for name in ("db","files"):
                    phase("ACQUIRE_"+name.upper()+"_ATTEMPTED")
                    getattr(adapter,"acquire_"+name)()
                    acquired.append(name)
                    getattr(adapter,"check_"+name)()
                    phase("ACQUIRE_"+name.upper()+"_PASS")
                quiet()
                phase("CAPTURE_ATTEMPTED")
                try:
                    path,claimed=capture(candidate,quiet)
                    local=Path(path)
                    need(local.is_absolute() and local.resolve()==local
                         and local.parent==candidate,"Capture escaped quarantine")
                    private_dir(local)
                    receipt=verify(local,target)
                    need(receipt==claimed and local.name==receipt["run_id"]
                         and receipt["class"]=="daily","Candidate receipt mismatch")
                    quiet()
                except Exception as exc:
                    # Keep even apparently COMPLETE artifacts quarantined.
                    # Resume is permitted only after both releases are proven.
                    capture_error=exc
                    local=receipt=None
                    phase("CAPTURE_REJECTED")
                else:
                    with journal_guard(root,write=True):
                        write_private(directory/"local-verified.json",encode(receipt))
                        syncdir(directory)
                    phase("CAPTURE_VERIFIED")
            finally:
                release_known()
            released()
            held()
            phase("BOTH_BARRIERS_RELEASED")
            for n in APPS:
                phase("START_"+n.upper()+"_ATTEMPTED")
                released()
                held()
                adapter.start_app(n,start_plan(ids,n),ids[n])
                stopped=tuple(x for x in stopped if x!=n)
                held()
                phase("START_"+n.upper()+"_PASS")
            adapter.assert_ready(ids)
            released()
            phase("CANDIDATE_READY")
            if binding is not None:
                binding.check_public_config()
            if binding is not None:
                # Drain any previous supervisor deny/stop decision before
                # exposing the new permit-bearing journal prefix.
                with transition_guard(binding.root):
                    phase("REOPEN_ATTEMPTED")
            else:
                phase("REOPEN_ATTEMPTED")
            released()
            adapter.open_ingress()
            adapter.assert_public(ids)
            if binding is not None:
                binding.check_public_https()
            released()
            # Public is already verified. Journal or NAS failure below must
            # never close an otherwise healthy resumed application.
            public_resumed=True
            phase("PUBLIC_RESUMED")
        except BaseException:
            if hold_attempted and not public_resumed:
                try:
                    adapter.hold_on_failure()
                    phase("FAILURE_INGRESS_HELD")
                except BaseException:
                    phase("FAILURE_INGRESS_UNVERIFIED")
            raise

        def recheck_public():
            # A valid durable prefix is not proof that the asynchronous
            # gate has kept the listener open. In particular the gate can
            # revoke during a concurrent journal append. Do not reopen,
            # replay or publish on a failed independent observation.
            try:
                bound()
                adapter.assert_public(ids)
                if binding is not None:
                    binding.check_public_https()
            except Exception as exc:
                # Deliberately not a recognized terminal/admission prefix.
                # Preserve prior markers and artifacts, require reconciliation.
                phase("PUBLIC_RESUME_RECHECK_FAILED")
                raise RunHeld("Committed public access unverified; reconcile without replay") from exc

        recheck_public()
        if capture_error is not None:
            phase("CAPTURE_FAILED_PUBLIC_RESUMED")
            recheck_public()
            return {"status":"CAPTURE_FAILED_PUBLIC_RESUMED","alert_required":True,
                    "receipt":None,"retry_authorized":False}
        try:
            need(verify(local,target)==receipt,"Verified candidate changed before publication")
        except Exception:
            phase("LOCAL_REVERIFY_FAILED")
            recheck_public()
            return {"status":"LOCAL_REVERIFY_FAILED","alert_required":True,
                    "receipt":None,"retry_authorized":False}
        # This is admission evidence, not permission for a later blind retry.
        # A recovery reviewer must reverify target, journal, local bytes and NAS.
        with journal_guard(root,write=True):
            write_private(directory/"publication-eligible.json",encode(receipt))
            syncdir(directory)
        phase("PUBLICATION_ELIGIBLE")
        recheck_public()
        phase("NAS_ATTEMPTED")
        # Keep the health check outside the NAS exception handler: a
        # revoked ingress is not a failed NAS transfer and no call occurred.
        recheck_public()
        try:
            result=publish(local,receipt)
            need(result==receipt,"Independent NAS receipt mismatch")
            phase("NAS_VERIFIED")
        except Exception:
            phase("NAS_FAILED_LOCAL_PRESERVED")
            recheck_public()
            return {"status":"NAS_FAILED_LOCAL_PRESERVED","alert_required":True,
                    "receipt":receipt,"retry_authorized":False}
        recheck_public()
        return {"status":"COMPLETE","alert_required":False,"receipt":receipt,
                "retry_authorized":False}
