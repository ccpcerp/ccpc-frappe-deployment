"""Real private journal custody, synthetic service and backup adapters."""
import copy
import tempfile
import unittest
from pathlib import Path
from datetime import date
from boot_evidence import kernel_boot_id,intent
from maintenance_admission import allowed
from boot_identity import digest
from runtime_binding import Binding,RuntimeScope,RuntimeAdmission,make_enrollment,enroll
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

    def test_migrated_startup_wrong_scope_and_unexpected_prefix(self):
        from runtime_binding import MigrationAppStartup
        from unittest.mock import patch
        from boot_identity import profiles
        from hold_resume import APPS
        running={n:n in DATA for n in IDS}
        for n in DATA:
            self.start(n)
        dest="/home/frappe/frappe-bench/sites"
        scope=dict(schema=1,ids=IDS,profiles=profiles(IDS,self.objects,running),
                   topology="b"*64,network="fixture",mounts={n:({dest:"sites"} if n in APPS else {}) for n in IDS},
                   sites="/srv/sites",device="253:9",protected="253:0",destination=dest,data_epoch={})
        args=dict(verify_storage=lambda:None,verify_held=lambda prefix:None,
                  start=lambda cmd,cid:None,ready=lambda n,cid:None,
                  inspect=lambda ids:copy.deepcopy(self.objects))
        with self.assertRaisesRegex(RuntimeError,"scope pin"):
            MigrationAppStartup(scope,"0"*64,**args)
        startup=MigrationAppStartup(scope,digest(scope),**args)
        self.start("frontend")
        with self.assertRaisesRegex(RuntimeError,"Unexpected migrated startup state"):
            startup.pre_start()

    def test_migrated_startup_requires_checkpoint_callback(self):
        from runtime_binding import MigrationAppStartup
        from boot_identity import profiles
        running={n:n in DATA for n in IDS}
        for n in DATA: self.start(n)
        dest="/home/frappe/frappe-bench/sites"
        scope=dict(schema=1,ids=IDS,profiles=profiles(IDS,self.objects,running),
                   topology="b"*64,network="fixture",mounts={n:({dest:"sites"} if n in APPS else {}) for n in IDS},
                   sites="/srv/sites",device="253:9",protected="253:0",destination=dest,data_epoch={})
        calls=[]
        startup=MigrationAppStartup(scope,digest(scope),verify_storage=lambda:None,
            verify_held=lambda prefix:None,start=lambda cmd,cid:calls.append(cid),
            ready=lambda n,cid:None)
        with self.assertRaisesRegex(RuntimeError,"Missing first-write checkpoint"):
            startup.start_apps(checkpoint=None)
        with self.assertRaisesRegex(RuntimeError,"First-write checkpoint denied"):
            startup.start_apps(checkpoint=lambda:False)
        self.assertEqual(calls,[])
        with self.assertRaisesRegex(RuntimeError,"already consumed"):
            startup.start_apps(checkpoint=lambda:None)

    def start(self,n):
        self.objects[n]["State"].update(Running=True,Pid=100+list(ORDER).index(n),
                                        StartedAt="2026-12-06T00:00:00Z")
    def boot_run(self,fail=None,gate=None):
        owner=self
        class A(BootAdapter):
            def start(self,n,command,cid):
                # Test adapters use different ID ordering; bind exact actual IDs here.
                assert cid==IDS[n] and command[-1]==cid
                self.started.append(n)
                owner.start(n)
            def open_ingress(self):
                if gate is not None:
                    assert gate.allowed(), "Pending boot admission denied"
                super().open_ingress()
        return boot_execute(IDS,self.boot,self.lock,self.root/"boots",A(fail),binding=self.binding)

    def daily_run(self,change=False,slot=date(2026,12,6),gate=None):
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
            def open_ingress(self):
                if gate is not None:
                    assert gate.allowed(), "Pending daily admission denied"
                super().open_ingress()
        self.a=A()
        return daily_execute(IDS,self.pin,slot,self.lock,self.root/"daily",self.a,
              lambda root,quiet:produce(root,self.site,self.pin,"daily",{"target":self.pin},
                     quiet,lambda p:p.write_bytes(b"synthetic SQL"),verify),
              lambda p,r:verify(p,self.pin),binding=self.binding)

    def test_installation_gate_requires_remote_before_start_and_seal(self):
        from installation_history import BootInstallation
        from unittest.mock import patch
        # Exercise actual coordinator/lock plus synthetic remote adapter.
        # Runtime scope schema6 factory is exercised separately in the SMB fixture.
        i=object.__new__(BootInstallation)
        i.pin="c"*64
        i.scope={"completion":"d"*64}
        self.binding.installation=i
        class Scope:
            def check_installation_pin(self): pass
        with patch.object(BootInstallation,"remote",side_effect=RuntimeError("NAS denied")):
            with self.assertRaisesRegex(RuntimeError,"NAS denied"):
                self.boot_run()
        self.assertFalse(any(o["State"]["Running"] for o in self.objects.values()))
        self.assertFalse(list((self.root/"boots").iterdir()))
        # For unscoped legacy test binding, install a local boot intent shim
        # solely to exercise the gate's real preflight/start/seal hooks.
        original=self.binding.boot_intent
        def boot_intent(record,boot):
            return dict(schema=2,enrollment=self.pin,boot_id=boot,ids=record["ids"],
                        installation=i.pin,completion=i.scope["completion"])
        with patch.object(self.binding,"boot_intent",side_effect=boot_intent),patch.object(
             BootInstallation,"remote",side_effect=[{},RuntimeError("NAS seal denied")]),patch.object(
             BootInstallation,"local",return_value={}):
            with self.assertRaisesRegex(RuntimeError,"NAS seal denied"):
                self.boot_run()
        self.assertTrue(all(o["State"]["Running"] for o in self.objects.values()))
        self.assertFalse((self.root/"boots"/("boot-"+self.boot)/"runtime-epoch.json").exists())

    def adoption_fixture(self):
        # Real private journals, synthetic service/runtime/NAS observations.
        from installation_history import BootInstallation
        from unittest.mock import patch
        from boot_identity import data_epoch
        from hold_resume import APPS
        i=object.__new__(BootInstallation)
        i.pin="c"*64
        i.scope={"completion":"d"*64}
        i.lock=self.lock
        class Scope(RuntimeScope):
            def __init__(self):
                self.scope={"schema":6}
                self.installation=i
                self.storage_guard=type("Storage",(),{"scope":{"daemon_roles":["dockerd"]}})()
            def check_record(self,record): pass
            def check_installation_pin(self): pass
            def check_history(self,record): pass
            def check_topology(self,*args): pass
            def daemon_epoch(self): return {"dockerd":[10,20,30,40]}
            def check_boot_storage(self): pass
            def check_frontend_health(self,ids): pass
            def check_public_config(self): pass
            def check_public_https(self): pass
        self.binding=Binding(self.root,self.lock,self.pin,self.binding.inspect,runtime_scope=Scope())
        for n in ORDER: self.start(n)
        record=self.binding.record()
        epoch=data_epoch(IDS,record["profiles"],self.objects,{n:True for n in IDS},self.boot)
        auth=dict(schema=1,enrollment=self.pin,installation=i.pin,boot=self.boot,
                  epoch=epoch,daemons={"dockerd":[10,20,30,40]},attempt="e"*64,
                  apps={n:dict(id=IDS[n],pid=self.objects[n]["State"]["Pid"],
                               started_at=self.objects[n]["State"]["StartedAt"]) for n in APPS})
        calls=[]
        gate=RuntimeAdmission(self.binding,lambda ids: True)
        def handoff():
            self.assertTrue(gate.allowed())
            calls.append("handoff")
        args=dict(verify_migration_supervisor=lambda:None,handoff_supervisor=handoff,
                  verify_runtime_supervisor=lambda:None,hold_on_failure=lambda:calls.append("hold"))
        for method in ("local","remote"):
            p=patch.object(BootInstallation,method,return_value={})
            p.start(); self.addCleanup(p.stop)
        return auth,args,calls,gate

    def test_adoption_current_boot_no_fake_cold_start_and_daily(self):
        from boot_history import ADOPT,read_markers
        auth,args,calls,gate=self.adoption_fixture()
        self.assertFalse(gate.allowed())
        self.assertEqual(self.binding.adopt_current(auth,digest(auth),**args),"ADOPTED_CURRENT_BOOT")
        self.assertTrue(gate.allowed())
        self.assertEqual(read_markers(self.root/"boots"/("boot-"+self.boot),"boot"),ADOPT)
        self.assertEqual(calls,["handoff"])
        with self.assertRaisesRegex(RuntimeError,"Existing runtime history"):
            self.binding.adopt_current(auth,digest(auth),**args)
        self.assertEqual(self.daily_run()["status"],"COMPLETE")
        self.assertTrue(gate.allowed())

    def test_adoption_failed_handoff_denies_supervisor(self):
        auth,args,calls,gate=self.adoption_fixture()
        def fail(): raise RuntimeError("handoff failed")
        args["handoff_supervisor"]=fail
        with self.assertRaisesRegex(RuntimeError,"handoff failed"):
            self.binding.adopt_current(auth,digest(auth),**args)
        self.assertEqual(calls,["hold"])
        self.assertFalse(gate.allowed())
        with self.assertRaisesRegex(RuntimeError,"Existing runtime history"):
            self.binding.adopt_current(auth,digest(auth),**args)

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

    def test_boot_history_contention_is_not_empty_or_cached_history(self):
        from hold_resume import journal_guard
        record=self.binding.record()
        self.assertEqual(self.binding.history(record),{})
        with journal_guard(self.root/"boots",write=True):
            with self.assertRaisesRegex(RuntimeError,"Journal guard contention timeout"):
                self.binding.history(record)
        self.assertEqual(self.binding.history(record),{})

    def test_no_overwrite(self):
        with self.assertRaises(FileExistsError):
            enroll(self.root,self.lock,self.binding.record(),self.pin,
                   "ENROLL-REVIEWED-PERMANENT-IDENTITY")


    def test_runtime_scope_binding(self):
        from unittest.mock import patch
        from storage_identity import StorageGuard
        scope=dict(schema=1,sites="/srv/sites",block="/dev/vg/lv",pv="/dev/sda1",
                   vg_uuid="abcdef-abcd-abcd-abcd-abcd-abcd-abcdef",
                   lv_uuid="ABCDEF-ABCD-ABCD-ABCD-ABCD-ABCD-ABCDEF",
                   pv_uuid="abcdef-abcd-abcd-abcd-abcd-abcd-abcdeg",
                   offset=2048,sectors=131072,fs_uuid="00000000-0000-0000-0000-000000000001",
                   protected_paths=["/","/var/lib/docker"],daemon_roles=["dockerd"])
        sp=digest(scope)
        guard=StorageGuard(scope,sp,lambda: {})
        from test_legacy_history import LegacyTests
        legacy=LegacyTests("test_complete_history")
        self.addCleanup(legacy.doCleanups)
        legacy.setUp()
        rs=dict(schema=2,ids=IDS,storage=sp,topology="d"*64,
                network_name="fixture",volume_mounts={n:{} for n in IDS},legacy=legacy.pin)
        rp=digest(rs)
        with self.assertRaises(RuntimeError):
            RuntimeScope(rs,rp,guard,lambda n,m: ({},{}))
        runtime=RuntimeScope(rs,rp,guard,lambda n,m: ({},{}),legacy_scope=legacy.scope)
        with self.assertRaises(RuntimeError):
            RuntimeScope(dict(rs,storage="e"*64),digest(dict(rs,storage="e"*64)),guard,lambda n,m: ({},{}))
        with self.assertRaises(RuntimeError):
            Binding(self.root,self.lock,self.pin,self.binding.inspect,runtime_scope=runtime).record()
        # New disposable enrollment; never replace existing receipt.
        root=self.root/"scoped"
        root.mkdir(mode=0o700)
        for n in ("boots","daily"):
            (root/n).mkdir(mode=0o700)
        record=make_enrollment(IDS,self.objects,{n:False for n in IDS},rp)
        pin=digest(record)
        enroll(root,self.lock,record,pin,"ENROLL-REVIEWED-PERMANENT-IDENTITY")
        self.binding=Binding(root,self.lock,pin,self.binding.inspect,runtime_scope=runtime)
        self.root=root
        self.pin=pin
        def check_storage(*args):
            if hasattr(self,"a"):
                self.assertFalse(self.a.files)
                self.assertFalse(self.a.db)
            return ("fixture",)
        with patch("runtime_binding.verify_scope_topology") as topology, patch(
                "storage_identity.verify_storage_scope",side_effect=check_storage) as storage:
            gate=RuntimeAdmission(self.binding,lambda ids: ids==IDS)
            self.assertFalse(gate.allowed())
            self.assertEqual(self.boot_run(gate=gate),"PUBLIC_VERIFIED")
            self.assertEqual(storage.call_count,2*len(ORDER)+5)
            self.assertTrue(gate.allowed())
            self.assertFalse(RuntimeAdmission(self.binding,lambda ids: False).allowed())
            self.objects["db"]["State"]["Pid"]+=1
            self.assertFalse(gate.allowed())
            self.objects["db"]["State"]["Pid"]-=1
            self.assertTrue(gate.allowed())
            self.assertGreater(topology.call_count,len(ORDER))
            before=storage.call_count
            self.assertEqual(self.daily_run(gate=gate)["status"],"COMPLETE")
            self.assertGreater(storage.call_count,before)
            self.assertTrue(gate.allowed())
            extra=legacy.run.parent/"unknown"
            extra.mkdir(mode=0o700)
            with self.assertRaises(RuntimeError):
                self.daily_run(slot=date(2026,12,7))
            self.assertFalse((self.root/"daily/daily-2026-12-07").exists())
            extra.rmdir()
            # A failed RW storage check after release holds ingress and
            # must not restart apps or publish a quarantined candidate.
            def reject_released(*args):
                check_storage(*args)
                if "release_files" in self.a.calls:
                    raise RuntimeError("storage not writable after release")
                return ("fixture",)
            storage.side_effect=reject_released
            with self.assertRaises(RuntimeError):
                self.daily_run(slot=date(2026,12,7))
            self.assertFalse(self.a.ingress)
            self.assertFalse(gate.allowed())
            self.assertNotIn("start_backend",self.a.calls)
            self.assertNotIn("open",self.a.calls)
            self.assertFalse((self.root/"daily/daily-2026-12-07/publication-eligible.json").exists())
            topology.side_effect=RuntimeError("network changed")
            with self.assertRaises(RuntimeError):
                self.binding.snapshot(self.binding.record())


    def test_admission_refuses_unscoped_binding(self):
        with self.assertRaises(RuntimeError):
            RuntimeAdmission(self.binding,lambda ids: True)


    def test_public_scope_coordinator(self):
        from unittest.mock import patch
        from test_storage_identity import VG,LV
        from test_legacy_history import LegacyTests
        from test_public_route import RouteTests
        from storage_identity import StorageGuard
        from runtime_inspector import DaemonInspector
        from frontend_health import FrontendHealth
        from public_route import PublicRoute
        legacy=LegacyTests("test_complete_history")
        legacy.setUp()
        self.addCleanup(legacy.doCleanups)
        route=RouteTests("test_policy_and_pin")
        route.setUp()
        route.upgrade_exact()
        public=PublicRoute(route.scope,route.pin)
        entry=dict(unit="docker.service",exe="/usr/bin/dockerd",argv_sha256="a"*64,
                   cgroup="/system.slice/docker.service")
        ds=dict(schema=1,roles={"dockerd":entry})
        inspector=DaemonInspector(ds,digest(ds),("dockerd",))
        storage=dict(schema=1,sites="/srv/sites",block="/dev/vg/lv",pv="/dev/sda1",
                     vg_uuid=VG,lv_uuid=LV,pv_uuid=VG,offset=2048,sectors=131072,
                     fs_uuid="00000000-0000-0000-0000-000000000001",
                     protected_paths=["/","/var/lib/docker"],daemon_roles=["dockerd"])
        guard=StorageGuard(storage,digest(storage),inspector)
        hs=dict(schema=1,frontend=IDS["frontend"],network="fixture",
                address="10.253.1.7",source="10.253.1.1",bridge="br-fixture",
                port=8080,host="ccpcerp.local")
        health=FrontendHealth(hs,digest(hs))
        rs=dict(schema=5,ids=IDS,storage=digest(storage),topology="d"*64,
                network_name="fixture",volume_mounts={n:{} for n in IDS},
                legacy=legacy.pin,daemons=digest(ds),health=digest(hs),public_route=route.pin)
        with self.assertRaises(RuntimeError):
            RuntimeScope(rs,digest(rs),guard,lambda n,m: ({},{}),
                         legacy_scope=legacy.scope,frontend_health=health)
        wrong_hs=dict(hs,address="10.253.1.8")
        wrong_health=FrontendHealth(wrong_hs,digest(wrong_hs))
        wrong_rs=dict(rs,health=digest(wrong_hs))
        with self.assertRaisesRegex(RuntimeError,"Proxy upstream differs"):
            RuntimeScope(wrong_rs,digest(wrong_rs),guard,lambda n,m: ({},{}),
                         legacy_scope=legacy.scope,frontend_health=wrong_health,public_route=public)
        runtime=RuntimeScope(rs,digest(rs),guard,lambda n,m: ({},{}),
                             legacy_scope=legacy.scope,frontend_health=health,public_route=public)
        root=self.root/"public-scoped"
        root.mkdir(mode=0o700)
        for n in ("boots","daily"):
            (root/n).mkdir(mode=0o700)
        record=make_enrollment(IDS,self.objects,{n:False for n in IDS},digest(rs))
        self.pin=digest(record)
        enroll(root,self.lock,record,self.pin,"ENROLL-REVIEWED-PERMANENT-IDENTITY")
        self.binding=Binding(root,self.lock,self.pin,self.binding.inspect,runtime_scope=runtime)
        self.root=root
        from deployment_preflight import preflight
        review_config=dict(schema=1,root=str(root),lock=str(self.lock),enrollment=self.pin,
                    runtime=rs,storage=storage,daemons=ds,legacy=legacy.scope,
                    health=hs,public=route.scope)
        config_pin=digest(review_config)
        with patch("runtime_binding.verify_scope_topology"),patch(
             "runtime_inspector.daemon_observation",return_value=(entry,(10,20,30,40))),patch(
             "storage_identity.verify_storage_scope",return_value=("fixture",)),patch(
             "frontend_health.FrontendHealth.__call__",return_value=True),patch(
             "public_route.PublicRoute.configuration",return_value=b"fixture") as config,patch(
             "public_route.PublicRoute.public_verified",return_value=True) as https:
            gate=RuntimeAdmission(self.binding,lambda ids: True)
            config.side_effect=RuntimeError("config drift")
            with self.assertRaises(RuntimeError):
                self.boot_run(gate=gate)
            self.assertFalse((root/"boots"/("boot-"+self.boot)).exists())
            https.assert_not_called()
            config.side_effect=None
            from hold_resume import exclusive_lock
            def unit_state(unit,keys):
                return {"ActiveState":"active" if all(o["State"]["Running"] for o in self.objects.values()) else "inactive"}
            with patch("deployment_preflight.inspect_containers",side_effect=lambda ids:copy.deepcopy(self.objects)),patch(
                 "deployment_preflight.inspect_topology",return_value=({},{})),patch(
                 "deployment_preflight.unit_properties",side_effect=unit_state):
                with self.assertRaises(RuntimeError):
                    preflight(review_config,"0"*64)
                cold=preflight(review_config,config_pin)
                self.assertEqual(cold["runtime"],"cold")
                self.assertFalse(cold["deployment_authorized"])
                self.assertFalse(cold["nas_live_verified"])
                with exclusive_lock(self.lock):
                    with self.assertRaises(BlockingIOError):
                        preflight(review_config,config_pin)
                self.assertFalse(list((root/"boots").iterdir()))
            # Prove the extra check actually follows the durable commit,
            # rather than merely counting another equivalent precommit probe.
            from boot_history import BOOT,read_markers
            observed=[]
            def inspect_https(*args):
                phases=read_markers(root/"boots"/("boot-"+self.boot),"boot")
                observed.append(phases)
                return True
            https.side_effect=inspect_https
            self.assertEqual(self.boot_run(gate=gate),"PUBLIC_VERIFIED")
            self.assertTrue(gate.allowed())
            self.assertEqual(https.call_count,2)
            self.assertEqual(observed,[BOOT[:-1],BOOT])
            https.side_effect=None
            with patch("deployment_preflight.inspect_containers",side_effect=lambda ids:copy.deepcopy(self.objects)),patch(
                 "deployment_preflight.inspect_topology",return_value=({},{})),patch(
                 "deployment_preflight.unit_properties",side_effect=unit_state):
                admitted=preflight(review_config,config_pin)
                self.assertEqual(admitted["runtime"],"running")
                self.assertTrue(admitted["public_https_verified"])
                self.assertFalse(admitted["barriers_independently_verified"])
                self.assertFalse(admitted["caddy_live_route_verified"])
                from test_caddy_route import fixture
                caddy=fixture(route.scope)
                caddy["backend_host"]=hs["host"]
                revised=dict(review_config,schema=2,caddy=caddy,caddy_listener={"fixture":True})
                with patch("deployment_preflight.validate_caddy_listener"),patch(
                     "deployment_preflight.verify_caddy_listener",return_value={
                         "enrolled_process_listeners_observed":True,"loaded_route_verified":True,
                         "tls_file_pins_observed":True,"https_observed":True,"authorized":False}) as listener:
                    observed=preflight(revised,digest(revised))
                    self.assertTrue(observed["caddy_live_route_verified"])
                    self.assertFalse(observed["caddy_complete_routes_verified"])
                    self.assertFalse(observed["deployment_authorized"])
                    self.assertEqual(listener.call_count,2)
                    bad=dict(revised,caddy=dict(caddy,backend_host="wrong.local"))
                    with self.assertRaisesRegex(RuntimeError,"backend Host"):
                        preflight(bad,digest(bad))
                    listener.side_effect=RuntimeError("listener changed")
                    with self.assertRaisesRegex(RuntimeError,"listener changed"):
                        preflight(revised,digest(revised))
                self.objects["db"]["State"]["Pid"]+=1
                with self.assertRaises(RuntimeError):
                    preflight(review_config,config_pin)
                self.objects["db"]["State"]["Pid"]-=1
            self.assertEqual(https.call_count,4)
            config.side_effect=RuntimeError("config drift")
            self.assertFalse(gate.allowed())
            with self.assertRaises(RuntimeError):
                self.daily_run(gate=gate)
            self.assertFalse((root/"daily/daily-2026-12-06").exists())
            config.side_effect=None
            https.side_effect=RuntimeError("TLS failed after reopen")
            with self.assertRaises(RuntimeError):
                self.daily_run(gate=gate)
            self.assertFalse(self.a.ingress)
            self.assertFalse(gate.allowed())
            self.assertFalse((root/"daily/daily-2026-12-06/publication-eligible.json").exists())
            self.assertEqual(https.call_count,5)
