"""Real private journal custody, synthetic service and backup adapters."""
import copy
import tempfile
import unittest
from pathlib import Path
from datetime import date
from boot_evidence import kernel_boot_id,intent
from maintenance_admission import allowed
from boot_identity import digest
from runtime_binding import Binding,make_enrollment,enroll
from boot_review import execute as boot_execute,ORDER
from recurring_capture import execute as daily_execute
from test_boot_review import Adapter as BootAdapter
from test_recurring_capture import Adapter as DailyAdapter,IDS,TARGET
from hold_resume import DATA,APPS
from capture_local import produce
from backup_set import verify

class BindingTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.lock=self.root/"lock"
        self.lock.touch(mode=0o600)
        for n in ("boots","daily"):
            (self.root/n).mkdir(mode=0o700)
        self.objects={}
        for n,cid in IDS.items():
            self.objects[n]={"Id":cid,"Name":"/"+n,"Image":"sha256:"+"a"*64,
                "State":dict(Running=False,Paused=False,Restarting=False,Dead=False,
                             OOMKilled=False,Error="",Pid=0,StartedAt="0001-01-01T00:00:00Z"),
                "HostConfig":dict(RestartPolicy={"Name":"no"},Privileged=False),
                "Config":{},"Mounts":[],"NetworkSettings":{"Networks":{}}}
        record=make_enrollment(IDS,self.objects,{n:False for n in IDS},"b"*64)
        self.pin=digest(record)
        enroll(self.root,self.lock,record,self.pin,"ENROLL-REVIEWED-PERMANENT-IDENTITY")
        self.binding=Binding(self.root,self.lock,self.pin,lambda ids:copy.deepcopy(self.objects))
        self.boot=kernel_boot_id()
        self.site=self.root/"sites"/"ccpcerp.local"
        for n in ("public","private"):
            (self.site/n/"files").mkdir(parents=True)
        (self.site/"site_config.json").write_text('{"encryption_key":"fixture"}')
        (self.site.parent/"common_site_config.json").write_text("{}")

    def start(self,n):
        self.objects[n]["State"].update(Running=True,Pid=100+list(ORDER).index(n),
                                        StartedAt="2026-12-06T00:00:00Z")
    def boot_run(self,fail=None):
        owner=self
        class A(BootAdapter):
            def start(self,n,command,cid):
                # Test adapters use different ID ordering; bind exact actual IDs here.
                assert cid==IDS[n] and command[-1]==cid
                self.started.append(n)
                owner.start(n)
        return boot_execute(IDS,self.boot,self.lock,self.root/"boots",A(fail),binding=self.binding)

    def daily_run(self,change=False,slot=date(2026,12,6)):
        owner=self
        class A(DailyAdapter):
            def stop_app(self,n,command,cid):
                super().stop_app(n,command,cid)
                owner.objects[n]["State"]["Running"]=False
                if change:
                    owner.objects["db"]["State"]["Pid"]+=1
            def start_app(self,n,command,cid):
                super().start_app(n,command,cid)
                owner.start(n)
        self.a=A()
        return daily_execute(IDS,self.pin,slot,self.lock,self.root/"daily",self.a,
              lambda root,quiet:produce(root,self.site,self.pin,"daily",{"target":self.pin},
                     quiet,lambda p:p.write_bytes(b"synthetic SQL"),verify),
              lambda p,r:verify(p,self.pin),binding=self.binding)

    def test_boot_and_two_daily_slots(self):
        self.assertEqual(self.boot_run(),"PUBLIC_VERIFIED")
        self.assertEqual(self.daily_run()["status"],"COMPLETE")
        self.assertEqual(self.daily_run(slot=date(2026,12,7))["status"],"COMPLETE")
        record=intent(self.root/"daily/daily-2026-12-06/intent.json")
        self.assertEqual(record["schema"],2)
        epoch=record["epoch"]
        self.assertTrue(allowed(self.root/"daily",self.pin,IDS,{epoch},epoch))
        with self.assertRaises(RuntimeError):
            self.daily_run()
    def test_epoch_change_during_hold(self):
        self.boot_run()
        with self.assertRaises(RuntimeError):
            self.daily_run(change=True)
        self.assertFalse(self.a.ingress)
        self.assertNotIn("start_backend",self.a.calls)
        epoch=intent(self.root/"daily/daily-2026-12-06/intent.json")["epoch"]
        self.assertFalse(allowed(self.root/"daily",self.pin,IDS,{epoch},epoch))
    def test_no_boot_or_failed_boot(self):
        with self.assertRaises(RuntimeError):
            self.daily_run()
        with self.assertRaises(RuntimeError):
            self.boot_run("public")
        with self.assertRaises(RuntimeError):
            self.daily_run()
    def test_wrong_pin_and_old_epoch(self):
        self.boot_run()
        with self.assertRaises(RuntimeError):
            Binding(self.root,self.lock,"c"*64,self.binding.inspect).record()
        self.objects["db"]["State"]["Pid"]+=1
        with self.assertRaises(RuntimeError):
            self.daily_run()
    def test_startup_data_restart_refused(self):
        owner=self
        class A(BootAdapter):
            def start(self,n,command,cid):
                self.started.append(n)
                owner.start(n)
                if n=="redis-cache":
                    owner.objects["db"]["State"]["Pid"]+=1
        with self.assertRaises(RuntimeError):
            boot_execute(IDS,self.boot,self.lock,self.root/"boots",A(),binding=self.binding)
        self.assertFalse((self.root/"boots"/("boot-"+self.boot)/"runtime-epoch.json").exists())

    def test_no_overwrite(self):
        with self.assertRaises(FileExistsError):
            enroll(self.root,self.lock,self.binding.record(),self.pin,
                   "ENROLL-REVIEWED-PERMANENT-IDENTITY")
