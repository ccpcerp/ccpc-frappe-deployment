"""Adapter contract tests: synthetic records, no actual database."""
import unittest
from ccpc_billing_readiness_collect import (
    collect_and_evaluate, IDENTITY_SQL, COMPANY_SQL, ROLE_SQL, GRANT_SQL,
    SOURCE_SQL, RECHARGE_SQL,
)
from test_ccpc_billing_readiness import fixture


class FakeReadDB:
    def __init__(self):
        self.data = fixture()
        self.calls = []
        self.identity = ("synthetic", "synthetic-db")
        self.changed = False
        self.source_overrides = {}
        self.identity_count = 0

    def sql(self, statement, args, as_dict):
        assert as_dict is True
        assert statement.startswith("SELECT ")
        assert "FOR UPDATE" not in statement
        self.calls.append((statement, args))
        f = self.data
        if statement == IDENTITY_SQL:
            self.identity_count += 1
            database, server = self.identity
            if self.changed and self.identity_count > 1:
                server = "other-db"
            return [dict(database_name=database, server_name=server)]
        if statement == COMPANY_SQL:
            return f["companies"]
        if statement == ROLE_SQL:
            return [dict(name=u["name"], enabled=u["enabled"], user_type=u["user_type"], role=r)
                    for u in f["users"] for r in u["roles"] if r in args]
        if statement == GRANT_SQL:
            return f["grants"]
        if statement == SOURCE_SQL:
            code = args[0]
            for row in f["sources"]:
                if row["item_code"] == code:
                    result = dict(f["items"][0], name=code, stock_uom=row["stock_uom"],
                                  is_stock_item=1, valuation_method="Moving Average")
                    result.update(self.source_overrides.get(code, {}))
                    return [result]
            return []
        if statement == RECHARGE_SQL:
            return [item for item in f["items"] if item["stock_uom"] == args[0]]
        raise AssertionError("Unexpected query")


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeReadDB()
        self.permission_calls = []
        f = self.db.data
        self.args = dict(expected_identity=self.db.identity, issuing=f["issuing"],
                         requesting=f["requesting"],
                         intended_item_codes=[r["item_code"] for r in f["sources"]],
                         approved_by_uom=f["approved_by_uom"], item_can_read=self.can_read)

    def can_read(self, user, item):
        self.permission_calls.append((user, item))
        return item in self.db.data["item_read"].get(user, ())

    def run_collection(self):
        return collect_and_evaluate(self.db, **self.args)

    def test_collect_and_return_counts_only(self):
        result = self.run_collection()
        self.assertTrue(result["inventory_gates_pass"])
        self.assertFalse(result["live_release_authorized"])
        self.assertEqual(self.db.identity_count, 2)
        self.assertEqual(self.permission_calls, [("checker@example.invalid", "Recharge-N"),
                                                ("checker@example.invalid", "Recharge-P")])
        for private in ("checker@example.invalid", "Material-A", "Recharge-N"):
            self.assertNotIn(private, repr(result))

    def test_wrong_identity_stops_before_inventory(self):
        self.args["expected_identity"] = ("other", "synthetic-db")
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            self.run_collection()
        self.assertEqual(len(self.db.calls), 1)
        self.assertEqual(self.permission_calls, [])

    def test_identity_change_rejects_result(self):
        self.db.changed = True
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            self.run_collection()

    def test_missing_or_wrong_source_refused(self):
        self.args["intended_item_codes"] = ["Missing"]
        with self.assertRaisesRegex(ValueError, "missing"):
            self.run_collection()
        self.args["intended_item_codes"] = ["Material-A"]
        for field, value in (("disabled", 1), ("is_stock_item", 0), ("is_fixed_asset", 1),
                             ("has_serial_no", 1), ("has_batch_no", 1),
                             ("valuation_method", ""), ("valuation_method", "FIFO")):
            with self.subTest(field=field, value=value):
                self.db.source_overrides["Material-A"] = {field: value}
                with self.assertRaisesRegex(ValueError, "Moving Average"):
                    self.run_collection()

    def test_invalid_selection_skips_native_permission_reads(self):
        self.args["approved_by_uom"] = {"Nos": "Recharge-N"}
        r = self.run_collection()
        self.assertFalse(r["gates"]["recharge_master_coverage"])
        self.assertEqual(self.permission_calls, [])

    def test_no_grant_no_native_permission_read(self):
        self.db.data["grants"].pop()
        r = self.run_collection()
        self.assertFalse(r["gates"]["distinct_checker_with_item_read"])
        self.assertEqual(self.permission_calls, [])

    def test_native_denial_or_unknown_is_not_pass(self):
        self.args["item_can_read"] = lambda user, item: False
        self.assertFalse(self.run_collection()["inventory_gates_pass"])
        self.args["item_can_read"] = lambda user, item: None
        with self.assertRaisesRegex(ValueError, "not definitive"):
            self.run_collection()

    def test_empty_or_duplicate_sources_are_rejected_before_queries(self):
        for value in ([], ["Material-A", "material-a"]):
            self.args["intended_item_codes"] = value
            with self.assertRaises(ValueError):
                self.run_collection()
        self.assertEqual(self.db.calls, [])

    def test_parameters_not_interpolated(self):
        self.args["intended_item_codes"] = ["quote'item"]
        with self.assertRaises(ValueError):
            self.run_collection()
        self.assertIn((SOURCE_SQL, ("quote'item",)), self.db.calls)

if __name__ == "__main__":
    unittest.main()
