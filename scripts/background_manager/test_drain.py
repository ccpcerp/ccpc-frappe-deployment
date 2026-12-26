import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from drain import drain_once

CID = 'a' * 64
EPOCH = 'fixture-epoch'
CHILD = '''import os, signal, sys, time
stopping = False
def warm(s, f):
    global stopping
    if stopping:
        os._exit(91)
    stopping = True
signal.signal(signal.SIGTERM, warm)
print('ready', flush=True)
while not stopping:
    time.sleep(.01)
time.sleep(float(sys.argv[1]))
print('job completed', flush=True)
'''


class DrainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.calls = 0
        self.state = dict(id=CID, epoch=EPOCH, running=True, warm_handler=True,
                          exit_code=None, oom=False)

    def run_drain(self, **kwargs):
        args = dict(directory=str(self.root), role='queue-short', cid=CID,
                    epoch=EPOCH, observe=lambda: self.state.copy(),
                    send_term=self.finish, verify_quiet=lambda *_: True,
                    timeout=.2, interval=.01)
        args.update(kwargs)
        return drain_once(**args)

    def finish(self, *_):
        self.calls += 1
        self.state.update(running=False, exit_code=0, warm_handler=False)

    def test_clean_and_intent(self):
        def send(*_):
            self.assertTrue((self.root/'queue-short.term-intent').is_file())
            self.finish()
        self.assertTrue(self.run_drain(send_term=send))
        self.assertEqual(self.calls, 1)
        self.assertTrue((self.root/'queue-short.drained').is_file())

    def test_timeout_no_second_signal(self):
        def send(*_): self.calls += 1
        with self.assertRaisesRegex(RuntimeError, 'deadline'):
            self.run_drain(send_term=send)
        with self.assertRaisesRegex(RuntimeError, 'Prior drain'):
            self.run_drain(send_term=send)
        self.assertEqual(self.calls, 1)
        self.assertFalse((self.root/'queue-short.drained').exists())

    def test_uncertain_signal_no_retry(self):
        def send(*_):
            self.calls += 1
            raise OSError('uncertain delivery')
        with self.assertRaises(OSError): self.run_drain(send_term=send)
        with self.assertRaisesRegex(RuntimeError, 'Prior drain'):
            self.run_drain(send_term=send)
        self.assertEqual(self.calls, 1)

    def test_orphan_receipt_blocks(self):
        (self.root/'queue-short.drained').touch()
        with self.assertRaisesRegex(RuntimeError, 'Prior drain'): self.run_drain()
        self.assertEqual(self.calls, 0)

    def test_not_warm(self):
        self.state['warm_handler'] = False
        with self.assertRaisesRegex(RuntimeError, 'handler'):
            self.run_drain()
        self.assertEqual(self.calls, 0)

    def test_epoch_drift(self):
        self.state['epoch'] = 'replacement'
        with self.assertRaisesRegex(RuntimeError, 'drift'): self.run_drain()
        self.assertEqual(self.calls, 0)

    def test_unclean_exit(self):
        def send(*_): self.state.update(running=False, exit_code=137)
        with self.assertRaisesRegex(RuntimeError, 'clean worker exit'):
            self.run_drain(send_term=send)
        self.assertFalse((self.root/'queue-short.drained').exists())

    def test_missing_quiet_proof(self):
        with self.assertRaisesRegex(RuntimeError, 'quiet proof'):
            self.run_drain(verify_quiet=lambda *_: False)
        self.assertFalse((self.root/'queue-short.drained').exists())

    def test_unsafe_directory(self):
        self.root.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, 'Unsafe journal'): self.run_drain()
        self.assertEqual(self.calls, 0)

    def child(self, duration):
        p = subprocess.Popen([sys.executable, '-u', '-c', CHILD, str(duration)],
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        def cleanup():
            if p.poll() is None: p.kill()  # disposable fixture ONLY
            p.wait(timeout=5)
        self.addCleanup(cleanup)
        import select
        self.assertTrue(select.select([p.stdout], [], [], 5)[0])
        self.assertEqual(p.stdout.readline().strip(), 'ready')
        return p

    def actual(self, p, timeout):
        def observe():
            code = p.poll()
            return dict(self.state, running=code is None, exit_code=code,
                        warm_handler=code is None)
        def send(*_):
            self.calls += 1
            p.send_signal(signal.SIGTERM)
        return self.run_drain(observe=observe, send_term=send, timeout=timeout,
                              verify_quiet=lambda *_: p.poll() == 0)

    def test_actual_process_completes_after_single_term(self):
        p = self.child(.15)
        self.assertTrue(self.actual(p, 3))
        self.assertEqual(p.stdout.readline().strip(), 'job completed')
        self.assertEqual(self.calls, 1)

    def test_actual_process_timeout_preserves_running_child(self):
        p = self.child(.5)
        with self.assertRaisesRegex(RuntimeError, 'deadline'): self.actual(p, .05)
        self.assertIsNone(p.poll())
        with self.assertRaisesRegex(RuntimeError, 'Prior drain'): self.actual(p, .05)
        self.assertEqual(p.wait(timeout=3), 0)
        self.assertEqual(p.stdout.readline().strip(), 'job completed')
        self.assertEqual(self.calls, 1)
        self.assertFalse((self.root/'queue-short.drained').exists())


if __name__ == '__main__': unittest.main()
