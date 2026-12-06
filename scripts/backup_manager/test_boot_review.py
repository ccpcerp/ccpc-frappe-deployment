import tempfile
import unittest
from pathlib import Path
from boot_review import ORDER, execute, plan

IDS = {n: format(i+1, "064x") for i,n in enumerate(ORDER)}
def evidence():
    return dict(running={n:False for n in ORDER}, storage_verified=True,
                journals_clear=True, barriers_clear=True, ingress_held=True,
                policy_verified=True)

class Adapter:
    def __init__(self, fail=None):
        self.started=[]
        self.public=False
        self.fail=fail
    def preflight(self, ids, boot_id):
        return evidence()
    def assert_state(self, ids, started):
        assert tuple(self.started)==started and not self.public
    def start(self, name, command, cid):
        assert command[-2:]==("start", IDS[name]) and cid==IDS[name]
        self.started.append(name)
    def ready(self, name, cid):
        if name==self.fail:
            raise RuntimeError("readiness failure")
    def assert_ready(self, ids):
        assert tuple(self.started)==ORDER
    def open_ingress(self):
        self.public=True
    def assert_public(self, ids):
        if self.fail=="public":
            raise RuntimeError("public failure")
    def hold_on_failure(self):
        self.public=False

class BootTests(unittest.TestCase):
    def test_order(self):
        self.assertEqual(tuple(n for n,c in plan(IDS, **evidence())), ORDER)
    def test_each_gate(self):
        for gate in evidence():
            if gate=="running":
                continue
            for bad in (False, None, 1):
                with self.subTest(gate=gate,bad=bad):
                    e=evidence()
                    e[gate]=bad
                    with self.assertRaises(RuntimeError):
                        plan(IDS, **e)
    def test_partial(self):
        for n in ORDER:
            e=evidence()
            e["running"][n]=True
            with self.assertRaises(RuntimeError):
                plan(IDS, **e)
    def test_execution_and_no_replay(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            lock=p/"lock"
            lock.touch(mode=0o600)
            a=Adapter()
            args=(IDS,"00000000-0000-0000-0000-000000000001",lock,p,a)
            self.assertEqual(execute(*args),"PUBLIC_VERIFIED")
            self.assertTrue(a.public)
            with self.assertRaises(RuntimeError):
                execute(*args)
            self.assertEqual(tuple(a.started),ORDER)
    def test_postcommit_boot_revocation_is_not_success(self):
        from unittest.mock import patch
        from hold_resume import Journal
        from boot_history import classify,read_markers
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            lock=root/"lock"
            lock.touch(mode=0o600)
            boot="00000000-0000-0000-0000-000000000001"
            a=Adapter()
            original=Journal.mark
            def revoke(journal,phase):
                original(journal,phase)
                if phase=="PUBLIC_VERIFIED":
                    a.fail="public"
                    a.public=False
            with patch.object(Journal,"mark",revoke):
                with self.assertRaisesRegex(RuntimeError,"public failure"):
                    execute(IDS,boot,lock,root,a)
            phases=read_markers(root/("boot-"+boot),"boot")
            self.assertIn("PUBLIC_VERIFIED",phases)
            self.assertEqual(phases[-1],"FAILURE_INGRESS_HELD")
            self.assertEqual(classify("boot",phases)["action"],"HOLD_RECONCILE")
            self.assertFalse(a.public)
            with self.assertRaises(RuntimeError):
                execute(IDS,boot,lock,root,a)

    def test_failures_hold_and_preserve(self):
        for stage in ORDER+("public",):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as d:
                p=Path(d)
                lock=p/"lock"
                lock.touch(mode=0o600)
                a=Adapter(stage)
                boot="00000000-0000-0000-0000-000000000001"
                with self.assertRaises(RuntimeError):
                    execute(IDS,boot,lock,p,a)
                self.assertFalse(a.public)
                expected=ORDER if stage=="public" else ORDER[:ORDER.index(stage)+1]
                self.assertEqual(tuple(a.started),expected)
                self.assertTrue(any((p/("boot-"+boot)).glob("*-FAILURE_INGRESS_HELD")))
                with self.assertRaises(RuntimeError):
                    execute(IDS,boot,lock,p,a)


    def test_guard_failure_prevents_admission_and_replay(self):
        for fail_at in (1, 2, 3, 2*len(ORDER)+2, 2*len(ORDER)+3):
            with self.subTest(fail_at=fail_at), tempfile.TemporaryDirectory() as d:
                p=Path(d)
                lock=p/"lock"
                lock.touch(mode=0o600)
                a=Adapter()
                calls=[]
                def guard():
                    calls.append(len(calls)+1)
                    if len(calls)==fail_at:
                        raise RuntimeError("storage changed")
                boot="00000000-0000-0000-0000-000000000001"
                with self.assertRaises(RuntimeError):
                    execute(IDS,boot,lock,p,a,storage_guard=guard)
                self.assertFalse(a.public)
                self.assertEqual(len(calls),fail_at)
                if fail_at==1:
                    self.assertFalse(a.started)
                    self.assertFalse((p/("boot-"+boot)).exists())
                else:
                    self.assertTrue(any((p/("boot-"+boot)).glob("*-FAILURE_INGRESS_HELD")))
                    with self.assertRaises(RuntimeError):
                        execute(IDS,boot,lock,p,a,storage_guard=guard)
