"""Actual RQ 2.6.1 fork worker against a disposable hosted Redis service.

No Frappe, live site, Docker worker identity, scheduler or database claim.
Only fixture processes may be forcibly cleaned up on a failed test.
"""
import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from rq import Queue, __version__
from drain import drain_once
from rq_fixture import connection


class ActualRQ(unittest.TestCase):
    def setUp(self):
        self.assertEqual(__version__, '2.6.1')
        self.redis = connection()
        self.addCleanup(self.redis.close)
        self.assertTrue(self.redis.ping())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.prefix = 'ccpc-ci-' + uuid.uuid4().hex
        self.queues = {name: Queue(self.prefix + '-' + name, connection=self.redis)
                       for name in ('short', 'default', 'long')}

    def until(self, check, message, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(.03)
        self.fail(message)

    def worker(self, role, names):
        name = self.prefix + '-' + role
        logfile = (self.root / (role + '.log')).open('w+')
        self.addCleanup(logfile.close)
        p = subprocess.Popen([sys.executable, '-B', 'rq_fixture.py', name,
                              *(self.queues[q].name for q in names)],
                             stdout=logfile, stderr=subprocess.STDOUT,
                             start_new_session=True)
        key = 'rq:worker:' + name
        def cleanup():
            if p.poll() is None:
                # Kill only our new disposable process group on test failure.
                os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=5)
            if p.returncode:
                logfile.seek(0)
                print(logfile.read()[-5000:])
        self.addCleanup(cleanup)
        self.until(lambda: self.redis.hget(key, 'pid') == str(p.pid).encode()
                   and self.redis.sismember('rq:workers', key),
                   'Worker registration absent')
        self.assertEqual(self.redis.hget(key, 'queues').decode().split(','),
                         [self.queues[q].name for q in names])
        return p, key

    def enqueue(self, queue, method, *args):
        return self.queues[queue].enqueue_call('rq_fixture.' + method,
               args=args, timeout=35, result_ttl=300, failure_ttl=300)

    def status(self, job, status):
        return self.redis.hget('rq:job:' + job.id, 'status') == status.encode()

    def busy(self, p, key, job):
        return (p.poll() is None and self.status(job, 'started')
                and self.redis.hget(key, 'state') == b'busy'
                and self.redis.hget(key, 'current_job') == job.id.encode()
                and (self.root / 'started').exists())

    def adapter(self, p, key, role, job):
        # Exact *fixture* subprocess identity, not a Docker identity proof.
        epoch = Path('/proc/%s/stat' % p.pid).read_text().rsplit(')', 1)[1].split()[19]
        cid = hashlib.sha256((key + ':' + epoch).encode()).hexdigest()
        calls = []
        def observe():
            code = p.poll()
            running = code is None
            if running:
                current = Path('/proc/%s/stat' % p.pid).read_text().rsplit(')', 1)[1].split()[19]
                self.assertEqual(current, epoch)
            return dict(id=cid, epoch=epoch, running=running, exit_code=code,
                        oom=False, warm_handler=running and self.busy(p, key, job)
                        and not self.redis.hexists(key, 'shutdown_requested_date'))
        def send(wanted, start):
            self.assertEqual((wanted, start), (cid, epoch))
            self.assertTrue(observe()['warm_handler'])
            calls.append(1)
            p.send_signal(signal.SIGTERM)
            self.until(lambda: self.redis.hexists(key, 'shutdown_requested_date'),
                       'RQ did not acknowledge warm shutdown')
        def quiet(*_):
            return (p.poll() == 0 and not self.redis.sismember('rq:workers', key)
                    and self.redis.hexists(key, 'death')
                    and self.status(job, 'finished')
                    and self.redis.zcard('rq:wip:' + job.origin) == 0
                    and (self.root / 'completed').exists())
        def run(timeout, release):
            def send_and_release(*args):
                send(*args)
                if release:
                    (self.root / 'release').touch()
            return drain_once(str(self.root), role, cid, epoch, observe,
                              send_and_release, quiet, timeout=timeout, interval=.02)
        return run, calls, quiet

    def test_auth_secret_review_metadata_default_blocks(self):
        from queue_evidence import stable_evidence
        c=self.redis
        names=tuple(self.queues[q].name for q in ('short','default','long'))
        key='socketio_auth_secret'
        self.assertFalse(c.exists(key))
        self.addCleanup(c.delete,key)  # exact test-created non-job key only
        baseline,_=stable_evidence(c,names)
        c.set(key,'a'*32,nx=True)
        strict,_=stable_evidence(c,names)
        reviewed,_=stable_evidence(c,names,review_socket_secret=True)
        self.assertEqual(strict['unknown'],baseline['unknown']+1)
        self.assertEqual(reviewed,baseline)
        c.expire(key,120)
        self.assertEqual(stable_evidence(c,names,review_socket_secret=True)[0]['unknown'],
                         baseline['unknown']+1)
        c.set(key,'short')
        self.assertEqual(stable_evidence(c,names,review_socket_secret=True)[0]['unknown'],
                         baseline['unknown']+1)
        c.delete(key)
        c.hset(key,'wrong','type')
        self.assertEqual(stable_evidence(c,names,review_socket_secret=True)[0]['unknown'],
                         baseline['unknown']+1)

    def test_warm_drain_and_routing_failed_history(self):
        # First worker has short/default only; long job must remain queued.
        long_job = self.enqueue('long', 'simple_job', str(self.root / 'long'))
        short_job = self.enqueue('short', 'simple_job', str(self.root / 'short'))
        self.enqueue('default', 'failing_job', str(self.root / 'failed'))
        # Enqueue the gated job after failure, then a pending successor.
        job = self.enqueue('default', 'gated_job', str(self.root))
        pending = self.enqueue('default', 'simple_job', str(self.root / 'pending'))
        p, key = self.worker('queue-short', ('short', 'default'))
        self.until(lambda: self.busy(p, key, job), 'Gated job did not start')
        self.assertTrue(self.status(short_job, 'finished'))
        self.assertTrue(self.status(long_job, 'queued'))
        self.assertEqual(self.redis.zcard('rq:failed:' + self.queues['default'].name), 1)
        run, calls, quiet = self.adapter(p, key, 'queue-short', job)
        self.assertTrue(run(12, True))
        self.assertEqual(calls, [1])
        self.assertTrue(quiet())
        self.assertTrue(self.status(pending, 'queued'))
        self.assertTrue(self.status(long_job, 'queued'))
        self.assertFalse((self.root / 'pending').exists())
        self.assertTrue((self.root / 'queue-short.drained').exists())
        # Explicitly start a separate long/default/short worker to resume work.
        q, qkey = self.worker('queue-long', ('long', 'default', 'short'))
        self.until(lambda: self.status(long_job, 'finished') and self.status(pending, 'finished'),
                   'Remaining jobs not processed')
        self.assertTrue((self.root / 'long').exists())
        self.assertTrue((self.root / 'pending').exists())
        self.until(lambda: self.redis.hget(qkey, 'state') == b'idle', 'Long worker not idle')
        q.send_signal(signal.SIGTERM)
        self.assertEqual(q.wait(timeout=12), 0)
        self.assertFalse(self.redis.sismember('rq:workers', qkey))
        self.assertEqual(self.redis.zcard('rq:failed:' + self.queues['default'].name), 1)

    def test_deadline_no_second_term_and_preserved_job(self):
        job = self.enqueue('default', 'gated_job', str(self.root))
        p, key = self.worker('queue-short', ('short', 'default'))
        self.until(lambda: self.busy(p, key, job), 'Gated job did not start')
        run, calls, quiet = self.adapter(p, key, 'queue-short', job)
        with self.assertRaisesRegex(RuntimeError, 'deadline'):
            run(1, False)
        self.assertIsNone(p.poll())
        self.assertTrue(self.status(job, 'started'))
        self.assertFalse((self.root / 'queue-short.drained').exists())
        with self.assertRaisesRegex(RuntimeError, 'Prior drain'):
            run(1, False)
        (self.root / 'release').touch()
        self.assertEqual(p.wait(timeout=12), 0)
        self.assertTrue(quiet())
        self.assertEqual(calls, [1])
        self.assertFalse((self.root / 'queue-short.drained').exists())


if __name__ == '__main__':
    unittest.main()
