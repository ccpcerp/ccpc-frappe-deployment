import unittest
from ccpc_billing_private_restore import clone_config, PAIR, check_encryption_scope, Stop

class CloneConfigTests(unittest.TestCase):
    def setUp(self):
        self.common = dict(db_user="source", db_password="old", db_host="old",
                           redis_queue="redis://old:6379", pause_scheduler=0)
        self.site = dict(db_name="source_schema", db_user="source", db_password="old",
                         encryption_key="fixture-key", db_socket="/old.sock",
                         ccpc_intercompany_ui_review_pairs=PAIR, maintenance_mode=0)
        self.c,self.s=clone_config(self.common,self.site,"new")
        self.effective=dict(self.c,**self.s)

    def test_credentials(self):
        self.assertEqual(self.effective["db_name"],"source_schema")
        self.assertEqual(self.effective["db_user"],"ccpc_billing_lab")
        self.assertEqual(self.effective["db_password"],"new")
        self.assertNotIn("db_password",self.c)
        self.assertNotIn("db_socket",self.effective)

    def test_endpoints(self):
        self.assertEqual(self.effective["db_host"],"mariadb")
        self.assertEqual(self.effective["db_port"],3306)
        self.assertEqual(self.effective["redis_cache"],"redis://redis-cache:6379")
        self.assertEqual(self.effective["redis_queue"],"redis://redis-queue:6379")
        self.assertEqual(self.effective["redis_socketio"],self.effective["redis_queue"])

    def test_holds_and_policy(self):
        for k in ("pause_scheduler","disable_scheduler","maintenance_mode","mute_emails"):
            self.assertEqual(self.effective[k],1)
        self.assertEqual(self.effective["ccpc_intercompany_ui_review_pairs"],PAIR)
        self.assertNotIn("ccpc_intercompany_invoice_post_review_pairs",self.effective)
        self.assertEqual(self.effective["encryption_key"],"fixture-key")

    def test_source_unchanged(self):
        self.assertEqual(self.site["db_password"],"old")
        self.assertEqual(self.common["redis_queue"],"redis://old:6379")
        self.assertEqual(self.site["maintenance_mode"],0)
        self.assertEqual(self.common["pause_scheduler"],0)

class EncryptionScopeTests(unittest.TestCase):
    def test_missing_unused_key(self):
        self.assertIn("Stage A only", check_encryption_scope({}, 0))

    def test_missing_required_key(self):
        with self.assertRaisesRegex(Stop, "Missing original key"):
            check_encryption_scope({}, 1)

    def test_preserve_existing_key(self):
        self.assertIn("existing key preserved", check_encryption_scope({"encryption_key":"fixture-key"}, 3))

    def test_invalid_config_or_count(self):
        for value in (None, "", " ", 3):
            with self.assertRaises(Stop):
                check_encryption_scope({"encryption_key":value},0)
        for count in (-1, True, "0"):
            with self.assertRaises(Stop):
                check_encryption_scope({},count)

if __name__=="__main__":
    unittest.main()
