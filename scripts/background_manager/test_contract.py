import copy
import unittest

import contract as c


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.ids = {k: format(i + 1, "064x") for i, k in enumerate(c.ALL)}
        self.image = "sha256:" + "a" * 64
        self.net = "b" * 64
        self.volumes = {"sites": "/private/sites", "logs": "/private/logs"}
        self.held = "c" * 64
        self.enabled = "d" * 64
        self.running = set(c.BASE) | set(c.WORKERS)
        self.objects = {}
        for role in c.ALL:
            mounts = [{"Type": "volume", "Name": c.PREFIX+"_"+k,
                       "Destination": c.BENCH+"/"+k, "Source": v, "RW": True}
                      for k, v in self.volumes.items()]
            self.objects[role] = {
                "Id": self.ids[role], "Name": "/"+c.PREFIX+"-"+role,
                "Image": self.image,
                "Config": {"User": "1000:1000", "WorkingDir": c.BENCH,
                           "Cmd": c.COMMANDS.get(role, ["fixture"]), "Env": []},
                "HostConfig": {"RestartPolicy": {"Name": "no"}, "Privileged": False,
                               "NetworkMode": c.NETWORK, "IpcMode": "private"},
                "Mounts": mounts,
                "NetworkSettings": {"Networks": {c.NETWORK: {"NetworkID": self.net}}},
                "State": {"Running": role in self.running, "Paused": False,
                          "Restarting": False, "StartedAt": "fixture"},
            }
        self.parent = {"schema": 1, "network_id": self.net, "volumes": self.volumes,
                       "config_sha256": self.held,
                       "services": {k: {"id": self.ids[k], "image": self.image,
                           "mounts": sorted(copy.deepcopy(self.objects[k]["Mounts"]),
                                            key=lambda x: c.json.dumps(x, sort_keys=True)),
                           **({"started_at": "fixture"} if k in c.BASE[3:] else {})}
                           for k in c.BASE}}
        self.profiles = {k: c.profile(v) for k,v in self.objects.items()}
        self.record = self.make()
        self.pin = c.digest(self.record)

    def make(self, **kw):
        args = dict(parent=self.parent, parent_pin=c.digest(self.parent), ids=self.ids,
                    profiles=self.profiles, held_config=self.held, enabled_config=self.enabled,
                    approval="REVIEW-EXPANDED-BACKGROUND-IDENTITY")
        args.update(kw)
        return c.enrollment(**args)

    def verify(self, **kw):
        args = dict(record=self.record, pin=self.pin, parent=self.parent, objects=self.objects,
                    running=self.running, endpoints={self.ids[k] for k in self.running},
                    config=self.held, scheduler_enabled=False)
        args.update(kw)
        return c.verify(**args)

    def repin(self):
        self.profiles = {k: c.profile(v) for k,v in self.objects.items()}
        self.record = self.make()
        self.pin = c.digest(self.record)

    def test_worker_stage(self):
        self.assertTrue(self.verify())

    def test_scheduler_stage(self):
        self.running.add(c.SCHEDULER)
        self.objects[c.SCHEDULER]["State"]["Running"] = True
        self.assertTrue(self.verify(config=self.enabled, scheduler_enabled=True))

    def test_scheduler_disabled_rejected(self):
        self.running.add(c.SCHEDULER)
        self.objects[c.SCHEDULER]["State"]["Running"] = True
        with self.assertRaises(ValueError):
            self.verify()

    def test_scheduler_without_worker_rejected(self):
        self.running.add(c.SCHEDULER)
        self.running.remove(c.WORKERS[0])
        with self.assertRaises(ValueError):
            self.verify(config=self.enabled, scheduler_enabled=True)

    def test_original_id_replacement(self):
        ids = dict(self.ids, backend="f"*64)
        with self.assertRaises(ValueError):
            self.make(ids=ids)

    def test_duplicate_id(self):
        ids = dict(self.ids, scheduler=self.ids["backend"])
        with self.assertRaises(ValueError):
            self.make(ids=ids)

    def test_parent_pin_and_review_scope(self):
        for change in ({"parent_pin":"f"*64}, {"approval":"wrong"},
                       {"enabled_config":self.held}, {"held_config":"f"*64}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.make(**change)

    def test_extra_endpoint(self):
        with self.assertRaises(ValueError):
            self.verify(endpoints={self.ids[k] for k in self.running}|{"f"*64})

    def test_config_epoch(self):
        with self.assertRaises(ValueError):
            self.verify(config=self.enabled)

    def test_mount_order_is_not_drift(self):
        self.objects["queue-short"]["Mounts"].reverse()
        self.assertTrue(self.verify())

    def test_profile_drift(self):
        self.objects["queue-short"]["Config"]["Env"].append("OTHER=1")
        with self.assertRaises(ValueError):
            self.verify()

    def test_semantic_policy_even_if_reapproved_profile(self):
        for field,value in (("Privileged",True),("PortBindings",{"8000/tcp":[]}),
                            ("RestartPolicy",{"Name":"always"}),("CapAdd",["SYS_ADMIN"]),
                            ("NetworkMode","host"),("PidMode","host"),("IpcMode","host")):
            with self.subTest(field=field):
                self.assertTrue(self.verify())
                old=copy.deepcopy(self.objects)
                self.objects["queue-short"]["HostConfig"][field]=value
                self.repin()
                with self.assertRaises(ValueError):
                    self.verify()
                self.objects=old
                self.repin()

    def test_wrong_command_even_if_reapproved(self):
        self.objects["queue-short"]["Config"]["Cmd"]=["bench","worker-pool"]
        self.repin()
        with self.assertRaises(ValueError):
            self.verify()

    def test_wrong_volume_even_if_reapproved(self):
        self.objects["queue-short"]["Mounts"][0]["Source"]="/wrong"
        self.repin()
        with self.assertRaises(ValueError):
            self.verify()

    def test_original_mount_preserved_even_if_reapproved(self):
        self.objects["backend"]["Mounts"][0]["Source"]="/wrong"
        self.repin()
        with self.assertRaises(ValueError):
            self.verify()

    def test_data_epoch_drift(self):
        self.objects["db"]["State"]["StartedAt"]="later"
        with self.assertRaises(ValueError):
            self.verify()

    def test_hold_and_resume_order(self):
        h=c.hold_order(True)
        self.assertLess(h.index("stop-scheduler"),h.index("close-ingress"))
        self.assertLess(h.index("drain-admitted-requests"),h.index("graceful-stop-workers"))
        self.assertLess(h.index("graceful-stop-workers"),h.index("stop-backend"))
        self.assertEqual(h[-1],"capture")
        r=c.resume_order(True)
        self.assertLess(r.index("verify-worker-readiness"),r.index("start-scheduler"))
        self.assertEqual(r[-1],"admit-ingress")
        self.assertNotIn("start-scheduler",c.resume_order(False))

    def test_capture_gate(self):
        counts=dict.fromkeys(("queued","started","deferred","scheduled","failed","unknown"),0)
        self.assertTrue(c.capture_gate(set(c.BASE[3:]),True,True,True,counts))
        for k in counts:
            with self.subTest(k=k), self.assertRaises(ValueError):
                c.capture_gate(set(c.BASE[3:]),True,True,True,dict(counts,**{k:1}))
        for flags in ((False,True,True),(True,False,True),(True,True,False)):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                c.capture_gate(set(c.BASE[3:]),*flags,counts)
        with self.assertRaises(ValueError):
            c.capture_gate(set(c.BASE[3:])|{"queue-short"},True,True,True,counts)


if __name__ == "__main__":
    unittest.main()
