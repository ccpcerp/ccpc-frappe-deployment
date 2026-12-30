"""Pure, offline readiness evaluation for one proposed intercompany direction.

Input is an independently collected local inventory, not an authorization.
No Frappe import, database access, credentials, configuration writes or commands.
Never upload actual employee or item inventory to GitHub/hosted CI.
"""
from collections import Counter

STOCK = "Stockroom Personnel"
MAKER = "CCPC Billing Preparer"
CHECKER = "Finance Controller"


def _token(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _flag(value):
    # Accept SQL integer flags and booleans, not strings or arbitrary truthiness.
    if type(value) not in (int, bool) or value not in (0, 1):
        raise ValueError("Invalid inventory flag")
    return bool(value)


def _index(rows, key):
    result = {}
    for row in rows:
        value = row[key]
        if not _token(value) or value.casefold() in result:
            raise ValueError("Missing or duplicate inventory identity")
        result[value.casefold()] = row
    return result


def evaluate(issuing, requesting, companies, users, grants, sources, items,
             approved_by_uom, item_read):
    """Return counts and per-UOM gates; never grant, choose or activate anything.

    User rows: name, enabled, user_type, roles (explicit User roles).
    Grant rows: user, allow, for_value, apply_to_all_doctypes, applicable_for.
    Sources: explicit intended source rows, item_code and stock_uom.
    Items: name, stock_uom, native Item flags. approved_by_uom is the
    externally approved selection, not a suggestion inferred from candidates.
    item_read: checker name -> list of selected Items with verified read access.
    Other release gates (tax, stock, signed mappings, workflow, month close,
    party/account defaults, release approval) deliberately remain outside.
    """
    if not _token(issuing) or not _token(requesting) or issuing.casefold() == requesting.casefold():
        raise ValueError("Two distinct Companies required")
    company_index = _index(companies, "name")
    company_ok = all(company_index.get(c.casefold(), {}).get("name") == c
                     and company_index[c.casefold()].get("default_currency") == "PHP"
                     for c in (issuing, requesting))
    user_index = _index(users, "name")
    item_index = _index(items, "name")
    pair = {issuing, requesting}
    eligible_grants = {}
    for grant in grants:
        if (grant["allow"] == "Company" and _flag(grant["apply_to_all_doctypes"])
                and grant["applicable_for"] in (None, "")):
            eligible_grants.setdefault(grant["user"], set()).add(grant["for_value"])
    stock, makers, checkers = set(), set(), set()
    for row in user_index.values():
        name = row["name"]
        roles = row["roles"]
        if not isinstance(roles, list) or not all(_token(role) for role in roles):
            raise ValueError("Invalid explicit role inventory")
        if (not _flag(row["enabled"]) or row["user_type"] != "System User"
                or name.casefold() in ("administrator", "guest")
                or not pair <= eligible_grants.get(name, set())):
            continue
        if STOCK in roles:
            # Exclude conflicting stockroom/billing role assignments from
            # this readiness recommendation, even though issue guard alone
            # does not prohibit them.
            if MAKER not in roles and CHECKER not in roles:
                stock.add(name)
        else:
            if MAKER in roles:
                makers.add(name)
            if CHECKER in roles:
                checkers.add(name)

    counts = Counter()
    source_codes = set()
    for row in sources:
        code, unit = row["item_code"], row["stock_uom"]
        if not _token(code) or not _token(unit):
            raise ValueError("Explicit source Item and UOM required")
        counts[unit] += 1
        source_codes.add(code.casefold())

    candidates = {}
    for row in item_index.values():
        good = not any(_flag(row[k]) for k in ("disabled", "is_stock_item",
                    "is_fixed_asset", "has_serial_no", "has_batch_no"))
        good = good and _flag(row["is_sales_item"]) and _flag(row["is_purchase_item"])
        if good and _token(row["stock_uom"]) and row["name"].casefold() not in source_codes:
            candidates.setdefault(row["stock_uom"], set()).add(row["name"])

    if not isinstance(approved_by_uom, dict) or not all(
            _token(k) and _token(v) for k, v in approved_by_uom.items()):
        raise ValueError("Invalid approved recharge selection")
    selected = {u: approved_by_uom.get(u) for u in counts}
    selected_names = [v.casefold() for v in selected.values() if v is not None]
    duplicate = len(selected_names) != len(set(selected_names))
    coverage = {u: {"source_rows": counts[u], "candidate_count": len(candidates.get(u, ())),
                    "approved_item_valid": selected[u] in candidates.get(u, ()) and not duplicate}
                for u in sorted(counts)}
    master_ok = bool(coverage) and all(v["approved_item_valid"] for v in coverage.values())
    readable = {c for c in checkers if master_ok
                and set(selected.values()) <= set(item_read.get(c, ()))}
    distinct = {(m, c) for m in makers for c in checkers if m.casefold() != c.casefold()}
    distinct_readable = {(m, c) for m, c in distinct if c in readable}
    gates = {"php_companies": company_ok, "stockroom": bool(stock),
             "distinct_billing_actors": bool(distinct), "recharge_master_coverage": master_ok,
             "distinct_checker_with_item_read": bool(distinct_readable)}
    return {"gates": gates, "stockroom_count": len(stock), "preparer_count": len(makers),
            "checker_count": len(checkers), "distinct_pair_count": len(distinct),
            "distinct_readable_pair_count": len(distinct_readable), "uom_coverage": coverage,
            "inventory_gates_pass": all(gates.values()), "live_release_authorized": False}
