"""Native bridge contract tests using synthetic Frappe-shaped doubles."""
import unittest
from types import SimpleNamespace
from ccpc_billing_readiness_native import native_item_reader, review_admitted_snapshot
from test_ccpc_billing_readiness_collect import FakeReadDB


class FakeFrappe:
    def __init__(self):
        self.local = SimpleNamespace(site="development.localhost", db=FakeReadDB())
        self.session = SimpleNamespace(user="review-operator@example.invalid")
        self.calls = []
        self.mutate = None
        self.permission_override = None
        self.ignore_permissions = False
        self.wrong_doc = False

    def get_doc(self, doctype, name):
        self.calls.append(("get_doc", doctype, name))
        return SimpleNamespace(doctype=doctype, name="other" if self.wrong_doc else name,
                               flags={"ignore_permissions": self.ignore_permissions})

    def has_permission(self, doctype, *, ptype, doc, user, throw):
        self.calls.append(("has_permission", doctype, ptype, doc.name, user, throw))
        if self.mutate:
            self.mutate()
        if self.permission_override is not None:
            return self.permission_override
        return doc.name in self.local.db.data["item_read"].get(user, ())


class NativeBridgeTests(unittest.TestCase):
    def setUp(self):
        self.frappe = FakeFrappe()
        self.db = self.frappe.local.db
        f = self.db.data
        self.args = dict(expected_site=self.frappe.local.site,
                         expected_identity=self.db.identity,
                         issuing=f["issuing"], requesting=f["requesting"],
                         intended_item_codes=[r["item_code"] for r in f["sources"]],
                         approved_by_uom=f["approved_by_uom"])
        self.reader = native_item_reader(self.frappe, expected_site=self.frappe.local.site,
                                        expected_db=self.db)

    def test_explicit_user_full_document(self):
        self.assertTrue(self.reader("checker@example.invalid", "Recharge-N"))
        self.assertEqual(self.frappe.calls,
                         [("get_doc", "Item", "Recharge-N"),
                          ("has_permission", "Item", "read", "Recharge-N",
                           "checker@example.invalid", False)])
        self.assertEqual(self.frappe.session.user, "review-operator@example.invalid")

    def test_full_bridge_preserves_non_release_boundary(self):
        result = review_admitted_snapshot(self.frappe, **self.args)
        self.assertTrue(result["inventory_gates_pass"])
        self.assertTrue(result["native_permission_observation"])
        self.assertFalse(result["permission_freshness_verified_by_bridge"])
        self.assertFalse(result["live_release_authorized"])

    def test_native_denial_is_retained(self):
        self.frappe.permission_override = False
        result = review_admitted_snapshot(self.frappe, **self.args)
        self.assertFalse(result["inventory_gates_pass"])
        self.assertFalse(result["gates"]["distinct_checker_with_item_read"])

    def test_refuse_non_boolean_decision(self):
        self.frappe.permission_override = 1
        with self.assertRaisesRegex(ValueError, "not definitive"):
            self.reader("checker@example.invalid", "Recharge-N")

    def test_refuse_guest_admin_or_bad_identifier(self):
        for user in ("Guest", "ADMINISTRATOR", "", " checker"):
            with self.subTest(user=user):
                with self.assertRaisesRegex(ValueError, "Named checker"):
                    self.reader(user, "Recharge-N")
        self.assertEqual(self.frappe.calls, [])

    def test_refuse_wrong_document_or_permission_override(self):
        for field in ("ignore_permissions", "wrong_doc"):
            with self.subTest(field=field):
                setattr(self.frappe, field, True)
                with self.assertRaisesRegex(ValueError, "identity or flags"):
                    self.reader("checker@example.invalid", "Recharge-N")
                setattr(self.frappe, field, False)
        self.assertFalse(any(c[0] == "has_permission" for c in self.frappe.calls))

    def test_refuse_wrong_site_before_queries(self):
        self.args["expected_site"] = "other.localhost"
        with self.assertRaisesRegex(ValueError, "site mismatch"):
            review_admitted_snapshot(self.frappe, **self.args)
        self.assertEqual(self.db.calls, [])

    def test_refuse_connection_replacement(self):
        self.frappe.local.db = FakeReadDB()
        with self.assertRaisesRegex(ValueError, "context changed"):
            self.reader("checker@example.invalid", "Recharge-N")

    def test_refuse_session_change_during_permission_check(self):
        self.frappe.mutate = lambda: setattr(self.frappe.session, "user", "another")
        with self.assertRaisesRegex(ValueError, "context changed"):
            self.reader("checker@example.invalid", "Recharge-N")

    def test_refuse_site_change_during_permission_check(self):
        self.frappe.mutate = lambda: setattr(self.frappe.local, "site", "other.localhost")
        with self.assertRaisesRegex(ValueError, "context changed"):
            self.reader("checker@example.invalid", "Recharge-N")

    def test_wrong_db_identity_fails_before_permission(self):
        self.args["expected_identity"] = ("other", "synthetic-db")
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            review_admitted_snapshot(self.frappe, **self.args)
        self.assertEqual(self.frappe.calls, [])


if __name__ == "__main__":
    unittest.main()
