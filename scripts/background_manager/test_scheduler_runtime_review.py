"""Actual Docker launcher and kernel ownership test, synthetic scheduler module."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import unittest
import uuid

import contract as c
import locked_enrollment as l
from scheduler_runtime_review import snapshot


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.geteuid(),0)
        self.root=Path(os.environ['CCPC_RUNTIME_LOCK'])
        self.assertEqual(self.root.parent,Path(os.environ['RUNNER_TEMP']))
        self.lock=l.read_host_lock(self.root)
        self.src=Path(__file__).resolve().parent
        expect=(self.src/'scheduler_lock.py').read_bytes()+(self.src/'scheduler_launcher_tail.py').read_bytes()
        self.assertEqual(hashlib.sha256(expect).hexdigest(),self.lock['launcher_sha256'])
        self.image=os.environ['CCPC_RUNTIME_IMAGE']
        self.assertTrue(self.image.startswith('sha256:'))
        self.prefix='ccpc-runtime-ci-'+uuid.uuid4().hex
        self.ids=[]
        self.addCleanup(self.cleanup)

    def docker(self,*args):
        return subprocess.check_output(['docker','--host','unix:///var/run/docker.sock',*args],
                                       text=True,timeout=25).strip()

    def launch(self,role,*,identity=None,writable=False):
        expected=self.lock['directory']+self.lock['file'] if identity is None else identity
        cid=self.docker('run','-d','--name',self.prefix+'-'+role,
            '--label','ccpc.review=scheduler-runtime','--network','none','--read-only',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000',
            '--workdir',c.BENCH,'--entrypoint',l.PYTHON,
            '--mount',f'type=bind,src={self.root},dst={l.DEST}'+('' if writable else ',readonly'),
            self.image,'-I','-B',l.DEST+'/launcher.py',*(str(x) for x in expected))
        self.assertTrue(c.hex64(cid));self.ids.append(cid)
        return cid

    def cleanup(self):
        for cid in self.ids:
            self.docker('rm','-f',cid)

    def ready(self,cid):
        until=time.monotonic()+12
        while time.monotonic()<until:
            if 'RUNTIME-FIXTURE-READY' in self.docker('logs',cid):
                obj=json.loads(self.docker('inspect',cid))[0]
                return c.profile(obj)
            time.sleep(.1)
        self.fail('Fixture not ready: '+self.docker('logs',cid))

    def test_real_launcher_and_runtime_proof(self):
        a=self.launch('first')
        pin=self.ready(a)
        evidence=snapshot(a,pin,self.lock)
        self.assertTrue(evidence['exclusive'])
        self.assertFalse(evidence['alternate_launch_excluded'])
        b=self.launch('contender')
        self.assertEqual(self.docker('wait',b),'73')
        self.assertEqual(snapshot(a,pin,self.lock),evidence)
        for wrong in [dict(self.lock,launcher_sha256='f'*64),
                      dict(self.lock,file=[self.lock['file'][0],self.lock['file'][1]+1])]:
            with self.assertRaises((ValueError,RuntimeError)):
                snapshot(a,pin,wrong)
        with self.assertRaises(RuntimeError):
            snapshot(a,'f'*64,self.lock)
        self.docker('kill','--signal=TERM',a)
        self.assertEqual(self.docker('wait',a),'0')
        with self.assertRaises(RuntimeError):
            snapshot(a,pin,self.lock)
        d=self.launch('next')
        new=snapshot(d,self.ready(d),self.lock)
        self.assertNotEqual(new['id'],evidence['id'])
        self.assertNotEqual(new['mount_namespace'],evidence['mount_namespace'])
        self.docker('kill','--signal=TERM',d)
        self.assertEqual(self.docker('wait',d),'0')

    def test_reject_wrong_identity_and_writable_bundle(self):
        expected=self.lock['directory']+self.lock['file']
        a=self.launch('bad-inode',identity=expected[:3]+[expected[3]+1])
        self.assertEqual(self.docker('wait',a),'74')
        b=self.launch('writable',writable=True)
        self.assertEqual(self.docker('wait',b),'74')


if __name__=='__main__':
    unittest.main()
