import sys
import unittest
from db_write_barrier import GlobalReadLock, BarrierError

CLIENT=r"""
import re,sys
for line in sys.stdin:
    if 'CCPC_READY:' in line:
        print('CCPC_READY:42:120:5',flush=True)
    elif 'CCPC_HELD:' in line:
        print('CCPC_HELD:42',flush=True)
    elif 'CCPC_CHECK_' in line:
        print(re.search(r'CCPC_CHECK_\d+:',line)[0]+('43' if sys.argv[1]=='wrong' else '42'),flush=True)
    elif 'CCPC_RELEASED:' in line:
        print('CCPC_RELEASED:42',flush=True)
"""
def command(mode):
    return (sys.executable,"-u","-c",CLIENT,mode,"--skip-reconnect","--batch","--skip-column-names","--unbuffered")


class LockTests(unittest.TestCase):
    def test_reconnect_refused(self):
        with self.assertRaises(BarrierError):
            GlobalReadLock(("mariadb",))
    def test_session_and_release(self):
        with GlobalReadLock(command("ok")) as lock:
            lock.check()
            lock.check()
        self.assertTrue(lock.released)
        self.assertFalse(lock.held)
        with self.assertRaises(BarrierError):
            lock.acquire()
    def test_wrong_connection_rejected(self):
        lock=GlobalReadLock(command("wrong")).acquire()
        try:
            with self.assertRaises(BarrierError):
                lock.check()
            self.assertFalse(lock.held)
            self.assertFalse(lock.released)
        finally:
            lock.abort()
    def test_client_loss(self):
        lock=GlobalReadLock(command("ok")).acquire()
        lock.proc.terminate()
        lock.proc.wait(timeout=3)
        try:
            with self.assertRaises(BarrierError):
                lock.check()
            self.assertFalse(lock.released)
        finally:
            lock.abort()

if __name__=="__main__":
    unittest.main()
