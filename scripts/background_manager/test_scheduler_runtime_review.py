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
    tail_name='scheduler_launcher_tail.py'

    def setUp(self):
        self.assertEqual(os.geteuid(),0)
        self.root=Path(os.environ['CCPC_RUNTIME_LOCK'])
        self.assertEqual(self.root.parent,Path(os.environ['RUNNER_TEMP']))
        self.lock=l.read_host_lock(self.root)
        self.src=Path(__file__).resolve().parent
        expect=(self.src/'scheduler_lock.py').read_bytes()+(self.src/self.tail_name).read_bytes()
        self.assertEqual(hashlib.sha256(expect).hexdigest(),self.lock['launcher_sha256'])
        self.image=os.environ['CCPC_RUNTIME_IMAGE']
        self.assertTrue(self.image.startswith('sha256:'))
        self.prefix='ccpc-runtime-ci-'+uuid.uuid4().hex
        self.ids=[]
        self.addCleanup(self.cleanup)

    def docker(self,*args):
        return subprocess.check_output(['docker','--host','unix:///var/run/docker.sock',*args],
                                       text=True,timeout=25).strip()

    def launch(self,role,*,identity=None,writable=False,native=False):
        expected=self.lock['directory']+self.lock['file'] if identity is None else identity
        scratch=[]
        if native:
            for name in (c.BENCH+'/config',c.BENCH+'/logs','/tmp'):
                scratch.extend(('--tmpfs',name+':rw,nosuid,nodev,noexec,uid=1000,gid=1000,mode=0700'))
        cid=self.docker('run','-d','--name',self.prefix+'-'+role,
            '--label','ccpc.review=scheduler-runtime','--network','none','--read-only',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000',
            '--workdir',c.BENCH,*scratch,
            '--mount',f'type=bind,src={self.root},dst={l.DEST}'+('' if writable else ',readonly'),
            self.image,*(str(x) for x in expected))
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
        self.docker('kill','--signal=TERM',d)
        self.assertEqual(self.docker('wait',d),'0')

    def test_reject_wrong_identity_and_writable_bundle(self):
        expected=self.lock['directory']+self.lock['file']
        a=self.launch('bad-inode',identity=expected[:3]+[expected[3]+1])
        self.assertEqual(self.docker('wait',a),'74')
        b=self.launch('writable',writable=True)
        self.assertEqual(self.docker('wait',b),'74')


class ActualFrappeLauncher(unittest.TestCase):
    """Real pinned Frappe, empty bench, no DB, no network or business sites."""
    def setUp(self):
        self.fixture=RuntimeTests()
        self.fixture.tail_name='scheduler_cooperative_tail.py'
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def native_ready(self,cid,profile):
        f=self.fixture
        deadline=time.monotonic()+35
        last=None
        while time.monotonic()<deadline:
            obj=json.loads(f.docker('inspect',cid))[0]
            if not obj['State']['Running']:
                self.fail('Native scheduler exited: '+f.docker('logs',cid)[-3000:])
            try:
                e=snapshot(cid,profile,f.lock,cooperative=True)
                proc=Path('/proc')/str(e['pid'])
                target=proc/'root'/c.BENCH.lstrip('/')/'config/scheduler_process'
                st=target.stat()
                native=[]
                for fd in (proc/'fd').iterdir():
                    try:
                        fst=fd.stat()
                        if (fst.st_dev,fst.st_ino)==(st.st_dev,st.st_ino):
                            native.append(fd)
                    except FileNotFoundError:
                        continue
                if len(native)!=1:
                    raise RuntimeError('Native bench lock descriptor absent')
                lines=(proc/'fdinfo'/native[0].name).read_text().splitlines()
                locks=[x.split() for x in lines if x.startswith('lock:')]
                if (len(locks)!=1 or len(locks[0])!=9
                        or locks[0][2:6]!=['FLOCK','ADVISORY','WRITE',str(e['pid'])]
                        or locks[0][7:]!=['0','EOF']):
                    raise RuntimeError('Native bench flock not owned')
                dev=locks[0][6].split(':')
                if (len(dev)!=3 or int(dev[0],16)!=os.major(st.st_dev)
                        or int(dev[1],16)!=os.minor(st.st_dev)
                        or int(dev[2])!=st.st_ino):
                    raise RuntimeError('Native bench flock inode differs')
                self.assertEqual(snapshot(cid,profile,f.lock,cooperative=True),e)
                return e
            except (OSError,RuntimeError,ValueError) as exc:
                last=exc
                time.sleep(.2)
        self.fail('Native scheduler not ready: '+str(last)+'; '+f.docker('logs',cid)[-3000:])

    def test_actual_frappe_launcher(self):
        f=self.fixture
        cid=f.launch('native-frappe',native=True)
        profile=c.profile(json.loads(f.docker('inspect',cid))[0])
        evidence=self.native_ready(cid,profile)
        self.assertTrue(evidence['exclusive'])
        self.assertFalse(evidence['alternate_launch_excluded'])
        contender=f.launch('native-contender',native=True)
        self.assertEqual(f.docker('wait',contender),'73')
        # Native tick interval is two seconds. Observe both locks over
        # multiple intervals; empty bench cannot enqueue a business job.
        time.sleep(6)
        self.assertEqual(self.native_ready(cid,profile),evidence)
        print('PASS: real pinned Frappe PID1 retains native bench and shared kernel locks across tick intervals; contender denied',flush=True)
        f.docker('kill','--signal=TERM',cid)
        end=time.monotonic()+10
        while time.monotonic()<end:
            if not json.loads(f.docker('inspect',cid))[0]['State']['Running']:
                break
            time.sleep(.2)
        else:
            self.fail('Native PID1 did not exit after TERM; graceful stop compatibility unresolved')
        code=f.docker('wait',cid)
        self.assertEqual(code,'0')
        with self.assertRaises(RuntimeError):
            snapshot(cid,profile,f.lock,cooperative=True)
        # A fresh contender must acquire both locks after clean exit.
        next_id=f.launch('native-next',native=True)
        next_profile=c.profile(json.loads(f.docker('inspect',next_id))[0])
        next_evidence=self.native_ready(next_id,next_profile)
        self.assertNotEqual(next_evidence['id'],evidence['id'])
        f.docker('kill','--signal=TERM',next_id)
        self.assertEqual(f.docker('wait',next_id),'0')
        print('PASS: cooperative Frappe PID1 clean TERM exit, stale evidence denial and fresh dual-lock acquisition',flush=True)


if __name__=='__main__':
    unittest.main()
