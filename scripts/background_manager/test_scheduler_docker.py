"""Actual Linux flock across distinct Docker mount/PID namespaces."""
import os
from pathlib import Path
import subprocess
import time
import unittest
import uuid


class CrossContainer(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.environ.get('GITHUB_ACTIONS'), 'true')
        self.assertEqual(os.environ.get('RUNNER_ENVIRONMENT'), 'github-hosted')
        self.assertEqual(os.environ.get('GITHUB_REPOSITORY'), 'ccpcerp/ccpc-frappe-deployment')
        self.assertEqual(os.environ.get('GITHUB_REF'),
                         'refs/heads/review/production-background-processing-2026-12-11')
        self.root = Path(os.environ['CCPC_LOCK_DIR'])
        self.assertEqual(self.root.parent, Path(os.environ['RUNNER_TEMP']))
        self.src = Path(__file__).resolve().parent
        self.image = os.environ['CCPC_LOCK_IMAGE']
        self.assertTrue(self.image.startswith('sha256:'))
        self.prefix = 'ccpc-lock-ci-' + uuid.uuid4().hex
        self.ids = []
        self.addCleanup(self.cleanup)
        self.identity = self.ident(self.root)

    def docker(self,*args):
        return subprocess.check_output(['docker',*args],text=True,timeout=25).strip()

    @staticmethod
    def ident(root):
        d,f=root.stat(),(root/'scheduler.lock').stat()
        return (d.st_dev,d.st_ino,f.st_dev,f.st_ino)

    def launch(self, role, root=None, identity=None, writable=False):
        root = self.root if root is None else root
        identity = self.identity if identity is None else identity
        cid = self.docker('run','-d','--name',self.prefix+'-'+role,
            '--network','none','--read-only','--cap-drop','ALL',
            '--security-opt','no-new-privileges','--user','1000:1000',
            '--mount',f'type=bind,src={root},dst=/singleton'+('' if writable else ',readonly'),
            '--mount',f'type=bind,src={self.src},dst=/review,readonly',
            self.image,'python','-B','-u','/review/scheduler_lock_fixture.py',
            *(str(v) for v in identity))
        self.assertEqual(len(cid),64)
        self.ids.append(cid)
        return cid

    def cleanup(self):
        for cid in self.ids:
            self.docker('rm','-f',cid)

    def ready(self,cid):
        deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            if 'LOCK-HELD-AFTER-EXEC' in self.docker('logs',cid):
                self.assertEqual(self.docker('inspect','-f','{{.State.Running}}',cid),'true')
                return
            time.sleep(.1)
        self.fail('Fixture failed to claim lock: '+self.docker('logs',cid))

    def exited(self,cid,code):
        self.assertEqual(self.docker('wait',cid),str(code))
        self.assertNotIn('LOCK-HELD-AFTER-EXEC',self.docker('logs',cid))

    def test_cross_container_exclusion_and_reacquire(self):
        a=self.launch('first')
        self.ready(a)
        b=self.launch('second')
        self.exited(b,73)
        self.assertNotEqual(a,b)
        self.assertNotEqual(self.docker('inspect','-f','{{.State.Pid}}',a),'0')
        self.docker('kill','--signal=TERM',a)
        self.assertEqual(self.docker('wait',a),'0')
        c=self.launch('third')
        self.ready(c)
        d=self.launch('fourth')
        self.exited(d,73)
        self.docker('kill','--signal=KILL',c)  # disposable fixture crash only
        self.assertEqual(self.docker('wait',c),'137')
        e=self.launch('after-crash')
        self.ready(e)
        self.docker('kill','--signal=TERM',e)
        self.assertEqual(self.docker('wait',e),'0')
        self.assertEqual(self.ident(self.root),self.identity)

    def test_wrong_identity_and_writable_bind_rejected(self):
        a=self.launch('wrong-inode',identity=self.identity[:3]+(self.identity[3]+1,))
        self.exited(a,74)
        b=self.launch('writable',writable=True)
        self.exited(b,74)
        c=self.launch('correct')
        self.ready(c)
        self.docker('kill','--signal=TERM',c)
        self.assertEqual(self.docker('wait',c),'0')


if __name__ == '__main__':
    unittest.main()
