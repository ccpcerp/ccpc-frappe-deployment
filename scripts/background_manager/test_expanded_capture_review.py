"""Synthetic coordinator failure injection with real legacy artifact verifier."""
import copy
import os
from pathlib import Path
import tempfile
import unittest

import contract as c
from test_contract import ContractTest
from expanded_capture_review import execute_review
from capture_local import produce
from backup_set import verify
import locked_enrollment as locked
from test_locked_enrollment import LockedTests
from expanded_admission_review import allowed, reopen_path
from maintenance_admission import worker_alive

ZERO=dict.fromkeys(('queued','started','deferred','scheduled','failed','unknown'),0)


class Adapter:
    drain_timeout=2
    drain_interval=.01
    def __init__(self,fixture,enabled):
        self.f=fixture
        self.enabled=enabled
        self.running=set(c.BASE)|set(c.WORKERS)|({c.SCHEDULER} if enabled else set())
        self.ingress=True
        self.barriers=set()
        self.calls=[]
        self.fail=None
        self.counts=dict(ZERO)
        self.fingerprint='a'*64
        self.drift=False

    def call(self,n):
        self.calls.append(n)
        if self.fail==n:
            raise RuntimeError('injected '+n)

    def preflight(self,*args): self.call('preflight'); return True
    def preflight_backlog(self): self.call('preflight_backlog'); return self.fail!='backlog'
    def observe(self):
        objects=copy.deepcopy(self.f.objects)
        for role in c.ALL:
            objects[role]['State']['Running']=role in self.running
        if self.drift:
            objects['db']['State']['StartedAt']='unexpected'
        return dict(objects=objects,running=set(self.running),
                    endpoints={self.f.ids[k] for k in self.running},
                    config=self.f.enabled if self.enabled else self.f.held,
                    scheduler_enabled=self.enabled)
    def stop_scheduler(self,cid):
        self.call('stop_scheduler'); assert cid==self.f.ids[c.SCHEDULER]
        self.running.remove(c.SCHEDULER)
    def scheduler_stopped(self,cid): return cid==self.f.ids[c.SCHEDULER] and c.SCHEDULER not in self.running
    def close_ingress(self): self.call('hold'); self.ingress=False
    def assert_ingress_held(self): return not self.ingress
    def drain_ingress(self): self.call('drain_ingress'); return not self.ingress
    def worker_observe(self,role):
        running=role in self.running
        return dict(id=self.f.ids[role],epoch='fixture-'+role,running=running,
                    warm_handler=running,exit_code=None if running else 0,oom=False)
    def worker_term(self,role,cid,epoch):
        self.call('term_'+role)
        assert cid==self.f.ids[role] and epoch=='fixture-'+role
        self.running.remove(role)
    def worker_quiet(self,role,cid,epoch): return role not in self.running and cid==self.f.ids[role]
    def stop_app(self,role,cid):
        self.call('stop_'+role); assert cid==self.f.ids[role]; self.running.remove(role)
    def writer_exclusion(self): return self.running==set(c.BASE[3:]) and not self.ingress
    def queue_evidence(self): return dict(self.counts),self.fingerprint
    def acquire(self,name): self.call('acquire_'+name); self.barriers.add(name)
    def check_barrier(self,name): return name in self.barriers
    def release(self,name): self.call('release_'+name); self.barriers.remove(name)
    def check_released(self,name): return name not in self.barriers
    def start(self,role,cid):
        self.call('start_'+role)
        assert not self.barriers and not self.ingress and cid==self.f.ids[role]
        self.running.add(role)
    def ready(self,role,cid): return role in self.running and cid==self.f.ids[role]
    def workers_ready(self,ids): self.call('workers_ready'); return set(c.WORKERS)<=self.running
    def scheduler_singleton(self,cid): return self.fail!='singleton' and c.SCHEDULER in self.running
    def ready_all(self,ids): return set(c.BASE)|set(c.WORKERS)<=self.running
    def review_admission(self,*args): return self.fail!='admission'
    def open_ingress(self): self.call('open'); self.ingress=True
    def public_health(self,ids): return self.ingress
    def hold_on_failure(self): self.call('failure_hold'); self.ingress=False; return True


class ExpandedTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=os.environ['RUNNER_TEMP'])
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.runs=root/'runs'; self.runs.mkdir(mode=0o700)
        self.lock=root/'lock'; self.lock.touch(mode=0o600)
        self.site=root/'sites'/'ccpcerp.local'
        for n in ('public','private'):
            p=self.site/n/'files'; p.mkdir(parents=True)
            (p/'fixture').write_bytes(b'synthetic')
        (self.site/'site_config.json').write_text('{"encryption_key":"synthetic"}')
        (self.site.parent/'common_site_config.json').write_text('{}')
        self.f=ContractTest()
        self.f.setUp()
        self.a=Adapter(self.f,True)
        self.published=[]
        self.directory=self.runs/'expanded-review-attempt'

    def capture(self,root,quiet):
        return produce(root,self.site,self.f.pin,'daily',{'target':self.f.pin},
                       quiet,lambda p:p.write_bytes(b'synthetic SQL'),verify)

    def publish(self,path,receipt):
        self.assertTrue(self.a.ingress)
        self.published.append(path)
        return verify(path,self.f.pin)

    def run_one(self,capture=None,publish=None):
        return execute_review(self.f.record,self.f.pin,self.f.parent,self.lock,self.runs,
                              self.a,capture or self.capture,publish or self.publish)

    def test_success_order_and_no_replay(self):
        self.assertEqual(self.run_one()['status'],'COMPLETE')
        calls=self.a.calls
        ordered=['stop_scheduler','hold','drain_ingress','term_queue-short','term_queue-long',
                 'stop_frontend','stop_websocket','stop_backend','acquire_db','acquire_files',
                 'release_files','release_db','start_backend','start_websocket','start_frontend',
                 'start_queue-short','start_queue-long','workers_ready','start_scheduler','open']
        self.assertEqual([n for n in calls if n in ordered],ordered)
        self.assertEqual(len(self.published),1)
        self.assertTrue((self.directory/'queue-short.term-intent').exists())
        self.assertTrue((self.directory/'queue-short.drained').exists())
        with self.assertRaisesRegex(RuntimeError,'Prior review attempt'):
            self.run_one()
        self.assertEqual(len(self.published),1)

    def test_scheduler_held_remains_held(self):
        self.a=Adapter(self.f,False)
        self.assertEqual(self.run_one()['status'],'COMPLETE')
        self.assertNotIn('start_scheduler',self.a.calls)
        self.assertNotIn('stop_scheduler',self.a.calls)

    def test_backlog_preflight_no_outage(self):
        self.a.fail='backlog'
        with self.assertRaisesRegex(RuntimeError,'Unreviewed initial backlog'):
            self.run_one()
        self.assertTrue(self.a.ingress)
        self.assertFalse(self.directory.exists())

    def test_post_drain_backlog_no_capture(self):
        self.a.counts['queued']=1
        with self.assertRaisesRegex(RuntimeError,'Unresolved queue'):
            self.run_one()
        self.assertFalse(self.published)
        self.assertNotIn('acquire_db',self.a.calls)
        self.assertFalse(self.a.ingress)

    def test_same_count_queue_drift_rejects_artifact(self):
        def change(root,quiet):
            path,receipt=self.capture(root,quiet)
            self.a.fingerprint='b'*64
            return path,receipt
        with self.assertRaisesRegex(RuntimeError,'Queue evidence changed'):
            self.run_one(capture=change)
        self.assertFalse(self.a.barriers)
        self.assertFalse(self.a.ingress)
        self.assertFalse((self.directory/'local-verified.json').exists())
        self.assertFalse(self.published)
        self.assertTrue(list((self.directory/'candidate-quarantine').iterdir()))

    def test_ambiguous_term_no_retry(self):
        self.a.fail='term_queue-short'
        with self.assertRaises(RuntimeError): self.run_one()
        self.assertTrue((self.directory/'queue-short.term-intent').exists())
        self.assertFalse((self.directory/'queue-short.drained').exists())
        with self.assertRaises(RuntimeError): self.run_one()
        self.assertEqual(self.a.calls.count('term_queue-short'),1)
        self.assertNotIn('term_queue-long',self.a.calls)

    def test_ambiguous_acquire_releases_known_only(self):
        self.a.fail='acquire_files'
        with self.assertRaises(RuntimeError): self.run_one()
        self.assertIn('release_db',self.a.calls)
        self.assertNotIn('release_files',self.a.calls)
        self.assertNotIn('start_backend',self.a.calls)

    def test_release_failure_no_restart(self):
        self.a.fail='release_files'
        with self.assertRaisesRegex(RuntimeError,'Uncertain release'): self.run_one()
        self.assertEqual(self.a.calls.count('release_files'),1)
        self.assertEqual(self.a.calls.count('release_db'),1)
        self.assertNotIn('start_backend',self.a.calls)

    def test_scheduler_singleton_failure_holds_ingress(self):
        self.a.fail='singleton'
        with self.assertRaisesRegex(RuntimeError,'Scheduler singleton'): self.run_one()
        self.assertFalse(self.a.ingress)
        self.assertNotIn('open',self.a.calls)
        self.assertFalse(self.published)

    def test_expanded_admission_failure_no_open(self):
        self.a.fail='admission'
        with self.assertRaisesRegex(RuntimeError,'Expanded admission'): self.run_one()
        self.assertFalse(self.a.ingress)
        self.assertNotIn('open',self.a.calls)

    def test_publication_failure_leaves_public_and_local(self):
        def fail(*args): raise OSError('synthetic NAS failure')
        result=self.run_one(publish=fail)
        self.assertEqual(result['status'],'NAS_FAILED_LOCAL_PRESERVED')
        self.assertTrue(self.a.ingress)
        self.assertNotIn('failure_hold',self.a.calls)
        self.assertEqual(verify(self.directory/'candidate-quarantine'/result['receipt']['run_id'],
                                self.f.pin),result['receipt'])

    def prepare_locked(self,enabled=True):
        f=LockedTests();f.setUp()
        self.f.objects=f.objects
        self.f.record=f.record
        self.f.pin=f.pin
        self.a=Adapter(self.f,enabled)
        original=self.a.observe
        def observe():
            o=original()
            live=c.SCHEDULER in o['running']
            o['lock_view']=dict(host=f.lock,container=f.lock,
                descriptor=f.lock['file'] if live else None,
                exclusive=live,alternate_launch_excluded=True)
            return o
        self.a.observe=observe
        self.epoch='e'*64

    def locked_allowed(self,epoch=None):
        return allowed(self.runs,self.f.record,self.f.pin,self.f.parent,
                       epoch or self.epoch,self.a.observe)

    def run_locked(self,**kw):
        return execute_review(self.f.record,self.f.pin,self.f.parent,self.lock,self.runs,
                self.a,self.capture,self.publish,admission_epoch=self.epoch,**kw)

    def test_locked_review_reopen_and_terminal(self):
        self.prepare_locked()
        self.assertFalse(self.locked_allowed())
        before=self.a.review_admission
        def pre(*args):
            self.assertFalse(self.locked_allowed())
            return before(*args)
        self.a.review_admission=pre
        original=self.a.open_ingress
        def reopen():
            self.assertTrue(self.locked_allowed())
            original()
        self.a.open_ingress=reopen
        self.assertEqual(self.run_locked()['status'],'COMPLETE')
        self.assertTrue(self.locked_allowed())
        self.assertFalse(self.locked_allowed('f'*64))
        self.a.drift=True
        self.assertFalse(self.locked_allowed())

    def test_locked_held_scheduler_never_activated(self):
        self.prepare_locked(False)
        self.assertEqual(self.run_locked()['status'],'COMPLETE')
        self.assertTrue(self.locked_allowed())
        self.assertNotIn('start_scheduler',self.a.calls)

    def test_locked_unknown_marker_revokes(self):
        self.prepare_locked()
        self.run_locked()
        from hold_resume import Journal
        # Append an unknown marker to the disposable completed journal.
        marks=sorted(self.directory.glob('[0-9][0-9][0-9]-*'))
        p=self.directory/('%03d-UNREVIEWED'%(len(marks)+1))
        p.touch(mode=0o600);p.write_bytes(b'\n')
        self.assertFalse(self.locked_allowed())

    def test_locked_drain_receipt_tamper_revokes(self):
        self.prepare_locked()
        self.run_locked()
        (self.directory/'queue-short.drained').write_text('{}')
        self.assertFalse(self.locked_allowed())

    def test_locked_incomplete_or_dead_reopen_denied(self):
        self.prepare_locked()
        original=self.a.open_ingress
        def fail():
            self.assertTrue(self.locked_allowed())
            # Same boot, deliberately invalid process epoch: no reopen.
            import json
            p=self.directory/'admission-worker.json'
            w=json.loads(p.read_text());w['start_ticks']+=1
            p.write_text(json.dumps(w))
            self.assertFalse(self.locked_allowed())
            raise RuntimeError('synthetic denied reopen')
        self.a.open_ingress=fail
        with self.assertRaisesRegex(RuntimeError,'synthetic denied reopen'):
            self.run_locked()
        self.assertFalse(self.a.ingress)
        self.assertFalse(self.locked_allowed())

    def test_data_epoch_drift_before_mutation(self):
        self.a.drift=True
        with self.assertRaises(ValueError): self.run_one()
        self.assertTrue(self.a.ingress)
        self.assertFalse(self.directory.exists())


if __name__=='__main__':
    unittest.main()
