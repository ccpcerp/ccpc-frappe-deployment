import unittest
from ccpc_billing_private_acceptance import expected_role, distinct_pairs, PAIR, ROLES

class ScopeTests(unittest.TestCase):
    def test_authorized(self):
        for role in ROLES.values():
            self.assertEqual(expected_role("maker@example.invalid", {role}, set(PAIR), role), "pair")

    def test_missing_company(self):
        for grants in (set(), {PAIR[0]}, {PAIR[1]}):
            self.assertEqual(expected_role("maker@example.invalid", {ROLES["preparer"]},
                                            grants, ROLES["preparer"]), "empty")

    def test_stockroom_conflict(self):
        for role in ROLES.values():
            self.assertEqual(expected_role("stock@example.invalid", {role, "Stockroom Personnel"},
                                            set(PAIR), role), "denied")

    def test_no_privileged_bypass(self):
        for user in ("Administrator", "Guest", "ADMINISTRATOR", "guest"):
            self.assertEqual(expected_role(user, set(ROLES.values()), set(PAIR),
                                            ROLES["checker"]), "denied")

    def test_wrong_role(self):
        self.assertEqual(expected_role("reader@example.invalid", {"System Manager"},
                                        set(PAIR), ROLES["checker"]), "denied")

    def test_distinct_pairs(self):
        self.assertEqual(distinct_pairs(["a"], ["A"]), 0)
        self.assertEqual(distinct_pairs(["a","b"], ["a","c"]), 3)

if __name__ == "__main__":
    unittest.main()
