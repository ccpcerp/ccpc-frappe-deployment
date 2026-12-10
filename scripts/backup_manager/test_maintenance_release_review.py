import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock,patch
from boot_identity import digest
from boot_history import DAILY_HEAD,pair
from hold_resume import APPS,DATA
from maintenance_release_review import review,release_prefix

class ReleaseTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.lock=self.root/"lock"
        self.lock.touch(mode=0o600)
        self.boot="00000000-0000-0000-0000-000000000001"
        self.ids={n:format(i+1,"064x") for i,n in enumerate(APPS+DATA)}
        self.record={"ids":self.ids,"profiles":{n:"a"*64 for n in self.ids}}
        self.data={"data":{"db":{"pid":101,"started_at":"fixture"}}}
        self.ident=[101,102,1,2]
        self.config=dict(schema=2,storage={"sites":"/sites","protected_paths":["/"]},
                         public={"socket":"fixture.socket","service":"fixture.service"},
                         caddy_listener={"evidence":{"process":self.ident}})
        self.config_pin=digest(self.config)
        fs=dict(root="/sites",protected="/",fstype="ext4",boot_id=self.boot,
                device="7:1",views=[{"process":self.ident}])
        self.scope=dict(schema=1,configuration=self.config_pin,slot="2026-12-06",
            journal=[1,2],phases=list(DAILY_HEAD+("CAPTURE_REJECTED",)+pair("RELEASE",("files","db"))),
            database=dict(container=self.ids["db"],profile="a"*64,boot_id=self.boot,pid=101,started_at="fixture"),
            filesystem=fs,writers={"boot_id":self.boot,"filesystem":digest(fs),
                                    "groups":[{"processes":[self.ident]}]})
        self.b=MagicMock()
        self.b.root=self.root
        self.b.lock=self.lock
        self.b.pinned="b"*64
        self.b.record.return_value=self.record
        self.b.history.return_value={self.boot:self.data}
        self.b.check_boot_epoch.return_value=digest(self.data)
        self.b.snapshot.return_value=({}, {n:n in DATA for n in self.ids})
        self.b.runtime_scope.check_boot_storage.return_value=("pin",(self.boot,"7:1"))
        self.b.runtime_scope.daemon_epoch.return_value={"dockerd":self.ident}
        def start(name,value):
            p=patch("maintenance_release_review."+name,return_value=value)
            m=p.start();self.addCleanup(p.stop);return m
        self.build=start("build_binding",self.b)
        start("kernel_boot_id",self.boot)
        start("private",(1,2))
        start("intent",dict(schema=2,target=self.b.pinned,slot=self.scope["slot"],ids=self.ids,
                            mode="recurring-review",epoch=digest(self.data)))
        self.markers=start("read_markers",tuple(self.scope["phases"]))
        self.units=start("observe_inactive_units",True)
        start("observe_caddy",{"authorized":False})
        self.db=start("verify_db_release",{"specific_session_absent":True,"strict_quiet_observed":True})
        self.fs=start("verify_filesystem",{"readwrite_observed":True})
        self.writers=start("verify_group_writers",{"enrolled_leaf_membership_verified":True,
                                          "writable_handles_absent_in_observations":True})
    def check(self):
        return review(self.config,self.config_pin,self.scope,digest(self.scope))
    def test_review_not_restart_authority(self):
        result=self.check()
        self.assertTrue(result["journal_matches_pin"])
        self.assertTrue(result["enrolled_writer_observation_clear"])
        for k in ("all_barriers_clear","complete_writer_exclusion","restart_authorized",
                  "admission_authorized","publication_authorized","replay_authorized"):
            self.assertFalse(result[k])
        self.assertFalse(result["installation_local_verified"])
        self.assertFalse(result["installation_nas_live_verified"])
        self.assertEqual(self.db.call_count,2)
        self.assertTrue(self.db.call_args.kwargs["quiet"])
    def installation_fixture(self):
        from installation_history import BootInstallation
        provider=object.__new__(BootInstallation)
        provider.pin="c"*64
        self.config.update(schema=3,runtime={"installation":provider.pin})
        self.config_pin=digest(self.config)
        self.scope["configuration"]=self.config_pin
        self.b.installation=provider
        return provider

    def test_schema3_local_installation_review_only(self):
        self.installation_fixture()
        with patch("installation_history.BootInstallation.local",
                   return_value={"completion":"fixture"}) as local, \
             patch("installation_history.BootInstallation.remote") as remote:
            result=self.check()
            self.assertEqual(local.call_count,2)
            self.assertTrue(result["installation_local_verified"])
            self.assertFalse(result["installation_nas_live_verified"])
            self.assertFalse(result["admission_authorized"])
            self.assertFalse(result["restart_authorized"])
            remote.assert_not_called()

    def test_schema3_missing_or_changed_installation_custody(self):
        provider=self.installation_fixture()
        self.b.installation=None
        with self.assertRaisesRegex(RuntimeError,"custody provider mismatch"):
            self.check()
        self.b.installation=provider
        with patch("installation_history.BootInstallation.local",
                   side_effect=RuntimeError("local custody denied")):
            with self.assertRaisesRegex(RuntimeError,"local custody denied"):
                self.check()
        self.db.assert_not_called()
        with patch("installation_history.BootInstallation.local",
                   side_effect=[{"completion":"first"},{"completion":"changed"}]):
            with self.assertRaisesRegex(RuntimeError,"Installation custody changed"):
                self.check()

    def test_phase_and_pin_rejection(self):
        self.assertFalse(release_prefix(tuple(self.scope["phases"])+("START_BACKEND_ATTEMPTED",)))
        self.assertFalse(release_prefix(tuple(self.scope["phases"][:-1])))
        with self.assertRaises(RuntimeError): review(self.config,self.config_pin,self.scope,"0"*64)
        self.build.assert_not_called()
    def test_mismatched_db_and_fs(self):
        self.scope["database"]["pid"]+=1
        with self.assertRaisesRegex(RuntimeError,"data epoch"): self.check()
        self.scope["database"]["pid"]-=1
        self.scope["filesystem"]["root"]="/wrong"
        with self.assertRaisesRegex(RuntimeError,"filesystem scope"): self.check()
        self.db.assert_not_called()
    def test_live_ingress_or_app_denied(self):
        self.units.return_value=False
        with self.assertRaisesRegex(RuntimeError,"Ingress"): self.check()
        self.units.return_value=True
        self.b.snapshot.return_value=({},dict.fromkeys(self.ids,True))
        with self.assertRaisesRegex(RuntimeError,"Apps"): self.check()
        self.db.assert_not_called()
    def test_changed_journal_or_writer_denied(self):
        self.markers.side_effect=[tuple(self.scope["phases"]),()]
        with self.assertRaisesRegex(RuntimeError,"journal changed"): self.check()
        self.markers.side_effect=None
        self.writers.side_effect=RuntimeError("writer")
        with self.assertRaisesRegex(RuntimeError,"writer"): self.check()
    def test_lock_contention(self):
        from hold_resume import exclusive_lock
        with exclusive_lock(self.lock):
            with self.assertRaises(BlockingIOError): self.check()
        self.db.assert_not_called()

if __name__=="__main__": unittest.main()
