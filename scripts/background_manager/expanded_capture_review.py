"""Nine-service capture coordinator for hosted review only, NOT live admission.

Reuse the legacy private journal, maintenance lock and backup integrity verifier.
Do not pass nine IDs to the legacy six-ID binding/admission supervisor. This
separate single-attempt namespace is deliberately not readable as a live permit.
Adapter callbacks must be independently bounded/authenticated in a future live
implementation. No Docker/systemd commands or production entrypoint here.
"""
from pathlib import Path
import os

import contract as c
from drain import drain_once
from hold_resume import Journal, exclusive_lock, transition_guard
from capture_local import private_dir, syncdir, encode
from recurring_capture import write_private
from backup_set import verify as verify_backup
import locked_enrollment as locked
from expanded_admission_review import allowed as admission_allowed
from maintenance_admission import worker_receipt

APPS = c.BASE[:3]
DATA = set(c.BASE[3:])


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def execute_review(record, pin, parent, lock_path, root, adapter, capture, publish, *, admission_epoch=None):
    """One synthetic reviewed attempt. All failures require reconciliation.

    adapter.observe() returns fresh objects/running/endpoints/config and
    scheduler_enabled from the authenticated target. Each stop/start uses the
    exact ID; independently observe state after every mutation. Adapter holds
    the producer fence, proves RQ warm handler/epoch, barriers and public route.
    queue_evidence() returns (six conservative counts, metadata fingerprint);
    check it across capture, not merely before the dump. No replay/clear path.
    Existing scheduler authorization/configuration remains unchanged while
    the scheduler process is held. No automatic activation of a held scheduler.
    """
    need(os.environ.get('GITHUB_ACTIONS') == 'true'
         and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
         and os.environ.get('GITHUB_REPOSITORY') == 'ccpcerp/ccpc-frappe-deployment'
         and os.environ.get('GITHUB_REF') == 'refs/heads/review/production-background-processing-2026-12-11',
         'Hosted review scope only')
    root, lock_path = Path(root), Path(lock_path)
    base = Path(os.environ['RUNNER_TEMP']).resolve()
    need(root.is_absolute() and root.resolve() == root and root.is_relative_to(base)
         and root != base and lock_path.resolve() == lock_path
         and lock_path.is_relative_to(base) and not lock_path.is_relative_to(root),
         'Wrong private review namespace')
    private_dir(root)
    c.need(c.hex64(pin) and c.digest(record) == pin, 'Wrong expanded target pin')
    locked_mode = record['schema']==3
    if locked_mode:
        locked.validate(record,pin,parent)
        need(c.hex64(admission_epoch),'Missing independent admission epoch')
    else:
        need(record['schema']==2 and admission_epoch is None,'Wrong review schema/epoch')
    ids = dict(record['ids'])
    c.ids_valid(ids,c.ALL)
    with exclusive_lock(lock_path):
        need(not list(root.iterdir()), 'Prior review attempt exists; reconcile, no replay')
        need(adapter.preflight(record,pin,parent) is True, 'Missing reviewed preflight')
        first = adapter.observe()
        enabled = first['scheduler_enabled']
        need(type(enabled) is bool,'Unknown scheduler authorization')
        initial = set(c.BASE) | set(c.WORKERS) | ({c.SCHEDULER} if enabled else set())
        running = set(initial)

        def observed():
            o = adapter.observe()
            need(o['scheduler_enabled'] is enabled and o['running'] == running,
                 'Unexpected running roles or scheduler configuration')
            (locked.verify if locked_mode else c.verify)(record,pin,parent,**o)
            return o

        def queue_clear():
            counts,fingerprint=adapter.queue_evidence()
            need(c.hex64(fingerprint),'Invalid queue evidence fingerprint')
            need(type(counts) is dict and set(counts)=={'queued','started','deferred','scheduled','failed','unknown'}
                 and all(type(x) is int and x==0 for x in counts.values()),
                 'Unresolved queue; preserve, no capture or replay')
            return counts,fingerprint

        observed()
        # Preflight live workers are expected to be registered; the adapter
        # must separately assess backlog and side effects BEFORE interruption.
        need(adapter.preflight_backlog() is True, 'Unreviewed initial backlog')
        directory = root/'expanded-review-attempt'
        j = Journal(directory)
        intent = {'schema':3,'mode':'expanded-hosted-review','target':pin,
                  'ids':ids,'scheduler_was_running':enabled}
        if locked_mode:
            intent.update(schema=4,mode='locked-expanded-hosted-review',epoch=admission_epoch)
        write_private(directory/'intent.json',encode(intent))
        if locked_mode:
            write_private(directory/'admission-worker.json',encode(worker_receipt(admission_epoch)))
        candidate = directory/'candidate-quarantine'
        candidate.mkdir(mode=0o700)
        syncdir(directory)
        acquired=[]
        public=False
        attempted=False

        def mark(label):
            j.mark(label)

        def held():
            observed()
            need(adapter.assert_ingress_held() is True,'Ingress hold unverified')

        def released():
            observed()
            for name in ('db','files'):
                need(adapter.check_released(name) is True,'Barrier release unverified')

        def action(label, operation, check):
            mark(label+'_ATTEMPTED')
            operation()
            check()
            mark(label+'_PASS')

        def stop(role):
            observed()
            def effect():
                adapter.stop_app(role,ids[role])
                running.remove(role)
            action('STOP_'+role.upper(),effect,held)

        def start(role):
            released()
            held()
            def effect():
                adapter.start(role,ids[role])
                running.add(role)
            action('START_'+role.upper(),effect,held)
            need(adapter.ready(role,ids[role]) is True,'Service readiness unverified')

        def release_known():
            errors=[]
            for name in reversed(acquired):
                try:
                    action('RELEASE_'+name.upper(),lambda:adapter.release(name),
                           lambda:need(adapter.check_released(name) is True,'Barrier release unverified'))
                except BaseException as exc:
                    errors.append(exc)
            acquired.clear()
            if errors:
                raise RuntimeError('Uncertain release; no restart') from errors[0]

        mark('PREFLIGHT_PASS')
        try:
            attempted=True
            if enabled:
                # Scheduler first; admission remains open until producer
                # hold. Do not change the enrolled scheduler config epoch.
                def stop_scheduler():
                    adapter.stop_scheduler(ids[c.SCHEDULER])
                    running.remove(c.SCHEDULER)
                def scheduler_stopped():
                    observed()
                    need(adapter.scheduler_stopped(ids[c.SCHEDULER]) is True,
                         'Scheduler stop/lock unverified')
                action('STOP_SCHEDULER',stop_scheduler,scheduler_stopped)
            action('HOLD',adapter.close_ingress,held)
            need(adapter.drain_ingress() is True,'Ingress drain unverified')
            held()
            mark('INGRESS_DRAINED')
            for role in c.WORKERS:
                held()
                epoch=adapter.worker_observe(role)['epoch']
                mark('DRAIN_'+role.upper()+'_ATTEMPTED')
                drain_once(str(directory),role,ids[role],epoch,
                    lambda:adapter.worker_observe(role),
                    lambda cid,e:adapter.worker_term(role,cid,e),
                    lambda cid,e:adapter.worker_quiet(role,cid,e),
                    timeout=adapter.drain_timeout,interval=adapter.drain_interval)
                running.remove(role)
                held()
                mark('DRAIN_'+role.upper()+'_PASS')
            for role in reversed(APPS):
                stop(role)
            held()
            need(running==DATA and adapter.writer_exclusion() is True,
                 'Independent writer exclusion missing')
            baseline=queue_clear()
            write_private(directory/'queue-evidence.json',encode({
                'counts':baseline[0],'fingerprint':baseline[1]}))
            mark('QUEUE_CLEAR_PASS')
            try:
                for name in ('db','files'):
                    mark('ACQUIRE_'+name.upper()+'_ATTEMPTED')
                    adapter.acquire(name)
                    acquired.append(name)
                    need(adapter.check_barrier(name) is True,'Barrier unverified')
                    mark('ACQUIRE_'+name.upper()+'_PASS')

                def quiet():
                    held()
                    need(running==DATA and adapter.writer_exclusion() is True,
                         'Writer exclusion lost')
                    need(all(adapter.check_barrier(n) is True for n in ('db','files')),
                         'Capture barrier lost')
                    evidence=queue_clear()
                    need(evidence==baseline,'Queue evidence changed during capture')
                    c.capture_gate(running,True,True,True,evidence[0])
                quiet()
                mark('CAPTURE_ATTEMPTED')
                path,claimed=capture(candidate,quiet)
                path=Path(path)
                need(path.is_absolute() and path.resolve()==path and path.parent==candidate,
                     'Candidate escaped quarantine')
                private_dir(path)
                receipt=verify_backup(path,pin)
                need(receipt==claimed and receipt['class']=='daily'
                     and path.name==receipt['run_id'],'Candidate receipt mismatch')
                quiet()
                write_private(directory/'local-verified.json',encode(receipt))
                syncdir(directory)
                mark('CAPTURE_VERIFIED')
            finally:
                release_known()
            released()
            held()
            mark('BOTH_BARRIERS_RELEASED')
            for role in APPS+c.WORKERS:
                start(role)
            need(adapter.workers_ready(ids) is True,'Worker readiness unverified')
            mark('WORKERS_READY')
            if enabled:
                start(c.SCHEDULER)
                need(adapter.scheduler_singleton(ids[c.SCHEDULER]) is True,
                     'Scheduler singleton unverified')
                mark('SCHEDULER_SINGLETON_PASS')
            need(running==initial and adapter.ready_all(ids) is True,'Candidate not ready')
            released()
            mark('CANDIDATE_READY')
            # The legacy six-ID supervisor cannot recognize this journal.
            # This synthetic adapter must demonstrate a separate review gate.
            need(adapter.review_admission(record,pin) is True,'Expanded admission unavailable')
            if locked_mode:
                # A future supervisor must hold the same separate transition
                # guard across its decision/deny action. No live supervisor here.
                with transition_guard(root.parent):
                    mark('REOPEN_ATTEMPTED')
                need(admission_allowed(root,record,pin,parent,admission_epoch,
                                       adapter.observe),'Locked journal admission denied')
            else:
                mark('REOPEN_ATTEMPTED')
            adapter.open_ingress()
            need(adapter.public_health(ids) is True,'Public route unverified')
            public=True
            mark('PUBLIC_RESUMED')
        except BaseException:
            if attempted and not public:
                try:
                    need(adapter.hold_on_failure() is True,'Failure hold unverified')
                    mark('FAILURE_INGRESS_HELD')
                except BaseException:
                    mark('FAILURE_INGRESS_UNVERIFIED')
            raise

        def public_check():
            observed()
            if locked_mode:
                need(admission_allowed(root,record,pin,parent,admission_epoch,
                                       adapter.observe),'Locked journal admission revoked')
            need(adapter.public_health(ids) is True,'Public resume no longer verified')

        public_check()
        need(verify_backup(path,pin)==receipt,'Local candidate changed')
        write_private(directory/'publication-eligible.json',encode(receipt))
        syncdir(directory)
        mark('PUBLICATION_ELIGIBLE')
        public_check()
        mark('NAS_ATTEMPTED')
        public_check()
        try:
            need(publish(path,receipt)==receipt,'Independent publication receipt mismatch')
        except Exception:
            mark('NAS_FAILED_LOCAL_PRESERVED')
            public_check()
            return {'status':'NAS_FAILED_LOCAL_PRESERVED','receipt':receipt,'retry_authorized':False}
        mark('NAS_VERIFIED')
        public_check()
        return {'status':'COMPLETE','receipt':receipt,'retry_authorized':False}
