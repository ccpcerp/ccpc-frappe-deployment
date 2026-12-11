"""Real disposable Redis/RQ metadata tests. No production endpoint access."""
from datetime import datetime,timedelta,timezone
from pathlib import Path
import tempfile
import unittest

from rq import Queue, Worker
from rq_fixture import connection
from queue_evidence import snapshot, stable_evidence
from contract import BASE, capture_gate


class QueueEvidence(unittest.TestCase):
    def test_actual_rq_and_interrupted_metadata(self):
        c=connection()
        self.addCleanup(c.close)
        self.assertEqual(c.dbsize(),0)
        names=('ccpc-ci-short','ccpc-ci-default','ccpc-ci-long')
        q=Queue(names[1],connection=c)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def observe():
                before = c.info('commandstats')
                counts,digest=stable_evidence(c,names)
                after = c.info('commandstats')
                for cmd in ('del','unlink','flushall','flushdb','zrem','zremrangebyscore',
                            'lrem','hset','srem','lpop','rpop','xdel','eval','evalsha'):
                    key='cmdstat_'+cmd
                    self.assertEqual(before.get(key,{}).get('calls',0),
                                     after.get(key,{}).get('calls',0),cmd)
                return counts,digest
            def blocked(counts):
                with self.assertRaises(ValueError):
                    capture_gate(set(BASE[3:]),True,True,True,counts)
            counts,_=observe()
            self.assertTrue(capture_gate(set(BASE[3:]),True,True,True,counts))
            j=q.enqueue_call('rq_fixture.simple_job',args=(str(root/'ok'),),result_ttl=300)
            counts,_=observe()
            self.assertGreater(counts['queued'],0)
            blocked(counts)
            Worker([q],connection=c,name='ccpc-evidence-worker').work(burst=True,with_scheduler=False)
            self.assertTrue((root/'ok').exists())
            counts,_=observe()
            self.assertTrue(capture_gate(set(BASE[3:]),True,True,True,counts))
            # Actual pending, deferred and scheduled jobs, not executed.
            p=q.enqueue_call('rq_fixture.simple_job',args=(str(root/'pending'),))
            d=q.enqueue_call('rq_fixture.simple_job',args=(str(root/'deferred'),),depends_on=p)
            s=q.enqueue_at(datetime.now(timezone.utc)+timedelta(hours=1),
                           'rq_fixture.simple_job',str(root/'scheduled'))
            counts,_=observe()
            for category in ('queued','deferred','scheduled'):
                self.assertGreater(counts[category],0)
            blocked(counts)
            # Simulate interruption between queue removal and execution registration.
            intermediate=q.key+':intermediate'
            self.assertEqual(c.lmove(q.key,intermediate,'LEFT','RIGHT'),p.id.encode())
            counts,first=observe()
            self.assertGreater(counts['started'],0)
            blocked(counts)
            self.assertEqual(c.lrange(intermediate,0,-1),[p.id.encode()])
            # Same count, changed identity must change fingerprint.
            c.lset(intermediate,0,b'other-fixture-id')
            counts2,second=observe()
            self.assertEqual(counts,counts2)
            self.assertNotEqual(first,second)
            c.lset(intermediate,0,p.id.encode())
            self.assertEqual(observe()[1],first)
            # Real failed job on separate short queue, no recovery/replay.
            short=Queue(names[0],connection=c)
            f=short.enqueue_call('rq_fixture.failing_job',args=(str(root/'failed'),),failure_ttl=300)
            Worker([short],connection=c,name='ccpc-evidence-failure').work(burst=True,with_scheduler=False)
            self.assertTrue((root/'failed').exists())
            counts,_=observe()
            self.assertGreater(counts['failed'],0)
            self.assertEqual(c.hget('rq:job:'+f.id,'status'),b'failed')
            blocked(counts)
            # Unknown key and wrong-type expected registry must fail closed.
            c.set('ccpc-unknown-fixture','opaque')
            c.set('rq:wip:'+names[2],'wrong type')
            counts,_=observe()
            self.assertGreaterEqual(counts['unknown'],2)
            blocked(counts)
            self.assertFalse((root/'pending').exists())
            self.assertFalse((root/'deferred').exists())
            self.assertFalse((root/'scheduled').exists())
            self.assertEqual(c.lrange(intermediate,0,-1),[p.id.encode()])
            self.assertEqual(c.hget('rq:job:'+d.id,'status'),b'deferred')
            self.assertEqual(c.hget('rq:job:'+s.id,'status'),b'scheduled')
            print('PASS: raw queue evidence blocks pending/intermediate/deferred/scheduled/failed/unknown and detects same-count ID drift',flush=True)


if __name__=='__main__':
    unittest.main()
