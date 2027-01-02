"""Review schema checks and actual private candidate persistence."""
import copy
import os
from pathlib import Path
import tempfile
import unittest

import contract as c
import locked_enrollment as l
from test_contract import ContractTest


class LockedTests(unittest.TestCase):
    def setUp(self):
        self.f=ContractTest()
        self.f.setUp()
        self.objects=copy.deepcopy(self.f.objects)
        self.lock=dict(source='/review/shared-lock',directory=[1,2],file=[1,3],
                       launcher=[1,4],launcher_sha256='a'*64)
        o=self.objects[c.SCHEDULER]
        o['Config'].update(Entrypoint=l.ENTRYPOINT[:],Cmd=['1','2','1','3'])
        o.update(Path=l.ENTRYPOINT[0],Args=l.ENTRYPOINT[1:]+o['Config']['Cmd'])
        o['Mounts'].append(dict(Type='bind',Source=self.lock['source'],Destination=l.DEST,
                                RW=False,Propagation='rprivate'))
        self.running=set(c.ALL)
        for k in self.running: self.objects[k]['State']['Running']=True
        self.view=dict(host=copy.deepcopy(self.lock),container=copy.deepcopy(self.lock),
                       descriptor=self.lock['file'][:],exclusive=True,alternate_launch_excluded=True)
        self.repin()

    def repin(self):
        self.record=l.enrollment(self.f.parent,c.digest(self.f.parent),self.f.ids,
                    {k:c.profile(v) for k,v in self.objects.items()},self.f.held,self.f.enabled,
                    self.lock,'REVIEW-LOCKED-BACKGROUND-IDENTITY')
        self.pin=c.digest(self.record)

    def verify(self,**kw):
        args=dict(record=self.record,pin=self.pin,parent=self.f.parent,objects=self.objects,
                  running=self.running,endpoints={self.f.ids[k] for k in self.running},
                  config=self.f.enabled,scheduler_enabled=True,lock_view=self.view)
        args.update(kw)
        return l.verify(**args)

    def test_locked_and_held(self):
        self.assertTrue(self.verify())
        self.running.remove(c.SCHEDULER)
        self.objects[c.SCHEDULER]['State']['Running']=False
        self.view.update(descriptor=None,exclusive=False)
        self.assertTrue(self.verify(config=self.f.held,scheduler_enabled=False))

    def test_schema_separation(self):
        with self.assertRaises(ValueError):
            c.verify(self.record,self.pin,self.f.parent,self.objects,self.running,
                     {self.f.ids[k] for k in self.running},self.f.enabled,True)
        with self.assertRaises(ValueError):
            self.verify(record=self.f.record,pin=self.f.pin)

    def test_command_bypass_rejected_even_with_repin(self):
        self.objects[c.SCHEDULER]['Config']['Entrypoint']=['bench']
        self.repin()
        with self.assertRaisesRegex(ValueError,'launcher command'):
            self.verify()

    def test_bind_rejected_even_with_repin(self):
        for field,value in [('RW',True),('Source','/wrong'),('Propagation','shared')]:
            with self.subTest(field=field):
                m=self.objects[c.SCHEDULER]['Mounts'][-1]
                old=m[field];m[field]=value
                self.repin()
                with self.assertRaisesRegex(ValueError,'Unsafe shared'):
                    self.verify()
                m[field]=old
                self.repin()

    def test_wrong_descriptor_and_unexcluded_launch(self):
        for change in [dict(descriptor=[1,999]),dict(exclusive=False),
                       dict(alternate_launch_excluded=False),dict(host=dict(self.lock,file=[1,99])),
                       dict(container=dict(self.lock,launcher_sha256='b'*64))]:
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.verify(lock_view=dict(self.view,**change))

    def test_base_data_epoch_not_replaced(self):
        self.objects['db']['State']['StartedAt']='unexpected'
        self.repin()
        with self.assertRaises(ValueError): self.verify()

    def test_persist_and_reject_replacement_or_tamper(self):
        with tempfile.TemporaryDirectory(dir=os.environ['RUNNER_TEMP']) as root:
            self.assertEqual(l.store_review(root,self.record,self.pin,self.f.parent),self.record)
            with self.assertRaises(ValueError): l.store_review(root,self.record,self.pin,self.f.parent)
            p=Path(root)/'locked-enrollment.json'
            p.write_text('{}')
            with self.assertRaises(ValueError): l.load_review(root,self.pin,self.f.parent)

    def test_actual_root_owned_bundle(self):
        root=Path(os.environ['CCPC_LOCKED_ENROLLMENT_FIXTURE'])
        actual=l.read_host_lock(root)
        self.assertEqual(actual['launcher_sha256'],__import__('hashlib').sha256(b'fixture only\n').hexdigest())
        self.assertEqual(l.read_host_lock(root),actual)
        self.assertEqual(actual['file'],[ (root/'scheduler.lock').stat().st_dev,
                                         (root/'scheduler.lock').stat().st_ino])


if __name__=='__main__':
    unittest.main()
