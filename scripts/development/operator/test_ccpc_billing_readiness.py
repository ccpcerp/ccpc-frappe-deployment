"""Synthetic inventory only. No database, business records or activation."""
import unittest
from ccpc_billing_readiness import evaluate, STOCK, MAKER, CHECKER


def fixture():
    names = ("Issuer", "Requester")
    users = [
        dict(name="stock@example.invalid", enabled=1, user_type="System User", roles=[STOCK]),
        dict(name="maker@example.invalid", enabled=1, user_type="System User", roles=[MAKER]),
        dict(name="checker@example.invalid", enabled=1, user_type="System User", roles=[CHECKER]),
    ]
    grants = [dict(user=u["name"], allow="Company", for_value=c,
                   apply_to_all_doctypes=1, applicable_for=None)
              for u in users for c in names]
    def item(name, uom):
        return dict(name=name, stock_uom=uom, disabled=0, is_stock_item=0,
                    is_fixed_asset=0, has_serial_no=0, has_batch_no=0,
                    is_sales_item=1, is_purchase_item=1)
    return dict(issuing=names[0], requesting=names[1],
                companies=[dict(name=c, default_currency="PHP") for c in names],
                users=users, grants=grants,
                sources=[dict(item_code="Material-A", stock_uom="Nos"),
                         dict(item_code="Material-B", stock_uom="Pcs")],
                items=[item("Recharge-N", "Nos"), item("Recharge-P", "Pcs")],
                approved_by_uom={"Nos": "Recharge-N", "Pcs": "Recharge-P"},
                item_read={"checker@example.invalid": ["Recharge-N", "Recharge-P"]})


class Readiness(unittest.TestCase):
    def test_two_uoms_and_distinct_actors(self):
        r = evaluate(**fixture())
        self.assertTrue(r["inventory_gates_pass"])
        self.assertFalse(r["live_release_authorized"])
        self.assertEqual(r["distinct_readable_pair_count"], 1)
        self.assertEqual(r["uom_coverage"]["Pcs"]["source_rows"], 1)

    def test_no_dual_stockroom_grant(self):
        f = fixture()
        f["grants"].pop(1)
        r = evaluate(**f)
        self.assertFalse(r["gates"]["stockroom"])
        self.assertFalse(r["inventory_gates_pass"])

    def test_restricted_grants_not_counted(self):
        for field, value in (("applicable_for", "Item"), ("apply_to_all_doctypes", 0),
                             ("allow", "Department"), ("for_value", "requester")):
            with self.subTest(field=field):
                f = fixture()
                f["grants"][1][field] = value
                self.assertFalse(evaluate(**f)["gates"]["stockroom"])

    def test_disabled_or_non_system_stockroom(self):
        for field, value in (("enabled", 0), ("user_type", "Website User"),
                             ("roles", [STOCK, MAKER])):
            with self.subTest(field=field):
                f = fixture()
                f["users"][0][field] = value
                self.assertFalse(evaluate(**f)["gates"]["stockroom"])

    def test_no_self_approval(self):
        f = fixture()
        f["users"][1]["roles"] = [MAKER, CHECKER]
        f["users"][2]["enabled"] = 0
        r = evaluate(**f)
        self.assertEqual(r["checker_count"], 1)
        self.assertFalse(r["gates"]["distinct_billing_actors"])

    def test_candidate_does_not_imply_approved_selection(self):
        f = fixture()
        f["approved_by_uom"] = {}
        r = evaluate(**f)
        self.assertEqual(r["uom_coverage"]["Nos"]["candidate_count"], 1)
        self.assertFalse(r["gates"]["recharge_master_coverage"])

    def test_wrong_uom_and_duplicate_recharge(self):
        for mapping in ({"Nos": "Recharge-P", "Pcs": "Recharge-N"},
                        {"Nos": "Recharge-N", "Pcs": "Recharge-N"},
                        {"Nos": "Recharge-N"}):
            with self.subTest(mapping=mapping):
                f = fixture()
                f["approved_by_uom"] = mapping
                self.assertFalse(evaluate(**f)["gates"]["recharge_master_coverage"])

    def test_native_item_flags(self):
        for field, value in (("disabled", 1), ("is_stock_item", 1), ("is_fixed_asset", 1),
                             ("has_serial_no", 1), ("has_batch_no", 1),
                             ("is_sales_item", 0), ("is_purchase_item", 0)):
            with self.subTest(field=field):
                f = fixture()
                f["items"][0][field] = value
                self.assertFalse(evaluate(**f)["gates"]["recharge_master_coverage"])

    def test_checker_must_read_every_selected_item(self):
        f = fixture()
        f["item_read"]["checker@example.invalid"] = ["Recharge-N"]
        r = evaluate(**f)
        self.assertTrue(r["gates"]["distinct_billing_actors"])
        self.assertFalse(r["gates"]["distinct_checker_with_item_read"])

    def test_no_source_rows(self):
        f = fixture()
        f["sources"] = []
        self.assertFalse(evaluate(**f)["inventory_gates_pass"])

    def test_invalid_company_currency(self):
        f = fixture()
        f["companies"][0]["default_currency"] = "USD"
        self.assertFalse(evaluate(**f)["gates"]["php_companies"])

    def test_source_item_not_recharge_item(self):
        f = fixture()
        f["sources"][0]["item_code"] = "Recharge-N"
        self.assertFalse(evaluate(**f)["gates"]["recharge_master_coverage"])

    def test_malformed_flags_and_duplicate_identities_refused(self):
        f = fixture()
        f["users"][0]["enabled"] = "1"
        with self.assertRaises(ValueError):
            evaluate(**f)
        f = fixture()
        f["users"].append(dict(f["users"][0], name="STOCK@example.invalid"))
        with self.assertRaises(ValueError):
            evaluate(**f)


if __name__ == "__main__":
    unittest.main()
