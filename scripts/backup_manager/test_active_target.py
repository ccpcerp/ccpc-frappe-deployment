"""Pure checks of active target identity; no live operations."""
import copy
import unittest

from active_target import (APPS, DATA, APP_IMAGES, DB_IMAGE, NET, PREFIX, RUN, BENCH,
                           validate_ids, proxy_target, site_config, identity)


class ActiveTargetTests(unittest.TestCase):
    def setUp(self):
        self.ids = {s: str(i+1) * 64 for i, s in enumerate(APPS + DATA)}
        self.cfg = dict(db_host="phase1-db", db_port=3306, db_type="mariadb",
                        redis_cache="redis://phase1-cache:6379",
                        redis_queue="redis://phase1-queue:6379",
                        redis_socketio="redis://phase1-queue:6379",
                        maintenance_mode=0, pause_scheduler=1, disable_scheduler=1)
        self.site = dict(db_name="synthetic_db", db_password="synthetic", encryption_key="synthetic")
        self.proxy = "{ path=/usr/lib/systemd/systemd-socket-proxyd ; argv[]=/usr/lib/systemd/systemd-socket-proxyd 172.22.0.7:8080 ; ignore_errors=no ; }"

    def app(self, name="frontend"):
        return dict(Id=self.ids[name], Name="/" + PREFIX + "-" + name, Image=APP_IMAGES[0],
                    State={"Running": True, "StartedAt": "synthetic-start"},
                    Config={"Labels": {"ccpc.run": RUN.name}, "User": "1000:1000",
                            "WorkingDir": BENCH, "Env": []},
                    HostConfig={"PortBindings": {}, "Privileged": False,
                                "RestartPolicy": {"Name": "no"}},
                    NetworkSettings={"Networks": {NET: {"IPAMConfig": {"IPv4Address": "172.22.0.7"},
                                                         "IPAddress": "172.22.0.7"}}},
                    Mounts=[{"Name": PREFIX + "_" + s, "Destination": BENCH + "/" + s,
                             "RW": True, "Type": "volume"} for s in ("sites", "logs")])

    def test_ids(self):
        validate_ids(self.ids)
        self.ids["backend"] = self.ids["db"]
        with self.assertRaises(RuntimeError):
            validate_ids(self.ids)

    def test_proxy(self):
        proxy_target(self.proxy)
        for bad in (self.proxy.replace("172.22.0.7", "172.20.0.7"),
                    self.proxy.replace(":8080", ":8080 extra"), "bad"):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                proxy_target(bad)

    def test_config(self):
        self.assertEqual(site_config(self.cfg, self.site), "synthetic_db")
        for bad in ({"db_host": "db"}, {"disable_scheduler": 0},
                    {"db_socket": "/tmp/socket"}, {"encryption_key": ""},
                    {"db_name": "invalid-name"}, {"redis_queue": "redis://old:6379"}):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                site_config(self.cfg, dict(self.site, **bad))

    def test_app_identity_and_mount_order(self):
        obj = self.app()
        first = identity(obj, "frontend", self.ids["frontend"])
        obj["Mounts"].reverse()
        self.assertEqual(identity(obj, "frontend", self.ids["frontend"]), first)

    def test_app_wrong_id(self):
        with self.assertRaises(RuntimeError):
            identity(self.app(), "frontend", self.ids["backend"])

    def test_app_wrong_ip(self):
        obj = self.app()
        obj["NetworkSettings"]["Networks"][NET]["IPAddress"] = "172.20.0.7"
        with self.assertRaises(RuntimeError):
            identity(obj, "frontend", self.ids["frontend"])

    def test_app_wrong_mount(self):
        obj = self.app()
        obj["Mounts"][0]["Name"] = "ccpc_prod_erpnext_sites"
        with self.assertRaises(RuntimeError):
            identity(obj, "frontend", self.ids["frontend"])

    def test_app_connection_override(self):
        obj = self.app()
        obj["Config"]["Env"] = ["FRAPPE_DB_HOST=old"]
        with self.assertRaises(RuntimeError):
            identity(obj, "frontend", self.ids["frontend"])

    def test_db_mount(self):
        obj = self.app("db")
        obj["Image"] = DB_IMAGE
        obj["Mounts"] = [
            {"Name": PREFIX + "_db-data", "Destination": "/var/lib/mysql",
             "RW": True, "Type": "volume"},
            {"Source": str(RUN / "mariadb-root-password"),
             "Destination": "/run/secrets/mariadb-root-password", "RW": False, "Type": "bind"},
        ]
        identity(obj, "db", self.ids["db"])
        bad = copy.deepcopy(obj)
        bad["Mounts"][1]["RW"] = True
        with self.assertRaises(RuntimeError):
            identity(bad, "db", self.ids["db"])


if __name__ == "__main__":
    unittest.main()
