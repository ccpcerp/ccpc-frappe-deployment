"""Collect a minimal billing inventory through an admitted local read adapter.

No entrypoint, credentials, host commands, writes, grants, or activation.
The caller must independently admit DEVELOPMENT, establish a fresh consistent
read-only snapshot and provide an explicit-user native Item read checker.
The identity tuple below is a secondary check, not host or site admission.
Never export raw inventory or run against a hosted CI service with real data.
"""
from ccpc_billing_readiness import evaluate, STOCK, MAKER, CHECKER

ITEM_FIELDS = ("name, stock_uom, disabled, is_stock_item, is_fixed_asset, "
               "has_serial_no, has_batch_no, is_sales_item, is_purchase_item")
COMPANY_SQL = "SELECT name, default_currency FROM tabCompany WHERE name IN (%s, %s)"
ROLE_SQL = (
    "SELECT u.name, u.enabled, u.user_type, r.role FROM tabUser u "
    "JOIN `tabHas Role` r ON r.parent=u.name "
    "WHERE r.parenttype='User' AND r.parentfield='roles' "
    "AND r.role IN (%s, %s, %s) ORDER BY u.name, r.role"
)
GRANT_SQL = (
    "SELECT user, allow, for_value, apply_to_all_doctypes, applicable_for "
    "FROM `tabUser Permission` WHERE allow='Company' AND for_value IN (%s, %s)"
)
SOURCE_SQL = ("SELECT " + ITEM_FIELDS +
              ", valuation_method FROM tabItem WHERE name=%s")
RECHARGE_SQL = ("SELECT " + ITEM_FIELDS +
                " FROM tabItem WHERE stock_uom=%s AND disabled=0 AND is_stock_item=0 "
                "AND is_fixed_asset=0 AND has_serial_no=0 AND has_batch_no=0 "
                "AND is_sales_item=1 AND is_purchase_item=1 ORDER BY name")
IDENTITY_SQL = "SELECT DATABASE() AS database_name, @@hostname AS server_name"


def _token(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def collect_and_evaluate(db, *, expected_identity, issuing, requesting,
                         intended_item_codes, approved_by_uom, item_can_read):
    """Return only readiness result, not raw users, grants or Item identifiers.

    db.sql must use the admitted read-only snapshot. item_can_read(user, item)
    must return a native effective permission decision for the named checker
    in that same site, using fresh permission evidence and no role switching
    or permission override. If unavailable or uncertain, do not report PASS.
    Source selection and recharge approvals are explicit external decisions.
    """
    _require(isinstance(expected_identity, tuple) and len(expected_identity) == 2
             and all(_token(v) for v in expected_identity), "Exact expected database identity required")
    _require(_token(issuing) and _token(requesting)
             and issuing.casefold() != requesting.casefold(), "Two distinct Companies required")
    _require(isinstance(intended_item_codes, (list, tuple)) and 0 < len(intended_item_codes) <= 1000
             and all(_token(v) for v in intended_item_codes)
             and len({v.casefold() for v in intended_item_codes}) == len(intended_item_codes),
             "Explicit unique intended source Items required (1-1000)")
    _require(isinstance(approved_by_uom, dict) and all(_token(k) and _token(v)
             for k, v in approved_by_uom.items()), "Invalid approved recharge selection")
    _require(callable(item_can_read), "Native explicit-user permission checker required")

    def rows(statement, args=()):
        return [dict(row) for row in db.sql(statement, args, as_dict=True)]

    def identity():
        found = rows(IDENTITY_SQL)
        _require(len(found) == 1 and
                 (found[0]["database_name"], found[0]["server_name"]) == expected_identity,
                 "Database identity mismatch")

    identity()
    pair = (issuing, requesting)
    companies = rows(COMPANY_SQL, pair)
    grouped = {}
    for row in rows(ROLE_SQL, (STOCK, MAKER, CHECKER)):
        user = row["name"]
        entry = grouped.setdefault(user, dict(name=user, enabled=row["enabled"],
                                               user_type=row["user_type"], roles=[]))
        _require(entry["enabled"] == row["enabled"] and entry["user_type"] == row["user_type"],
                 "Inconsistent User inventory")
        entry["roles"].append(row["role"])
    grants = rows(GRANT_SQL, pair)
    sources = []
    for code in sorted(intended_item_codes):
        found = rows(SOURCE_SQL, (code,))
        _require(len(found) == 1 and found[0]["name"] == code, "Intended source Item missing")
        item = found[0]
        _require(item["disabled"] == 0 and item["is_stock_item"] == 1
                 and item["is_fixed_asset"] == 0 and item["has_serial_no"] == 0
                 and item["has_batch_no"] == 0 and item["valuation_method"] == "Moving Average"
                 and _token(item["stock_uom"]), "Intended source Item outside explicit Moving Average scope")
        sources.append(dict(item_code=code, stock_uom=item["stock_uom"]))
    units = {row["stock_uom"] for row in sources}
    items = []
    for unit in sorted(units):
        # MariaDB collations can match a different case; exact UOM is required.
        items.extend(row for row in rows(RECHARGE_SQL, (unit,)) if row["stock_uom"] == unit)

    # First evaluate without Item permissions to avoid asking the native checker
    # for unapproved, invalid or missing masters. Never infer approval from candidates.
    args = dict(issuing=issuing, requesting=requesting, companies=companies,
                users=list(grouped.values()), grants=grants, sources=sources,
                items=items, approved_by_uom=approved_by_uom, item_read={})
    preliminary = evaluate(**args)
    if preliminary["gates"]["php_companies"] and preliminary["gates"]["recharge_master_coverage"]:
        general = {}
        for g in grants:
            if (g["allow"] == "Company" and g["apply_to_all_doctypes"] == 1
                    and g["applicable_for"] in ("", None)):
                general.setdefault(g["user"], set()).add(g["for_value"])
        selected = sorted({approved_by_uom[u] for u in units})
        for user, row in sorted(grouped.items()):
            if (row["enabled"] != 1 or row["user_type"] != "System User"
                    or user.casefold() in ("administrator", "guest")
                    or CHECKER not in row["roles"] or STOCK in row["roles"]
                    or not set(pair) <= general.get(user, set())):
                continue
            permitted = []
            for item in selected:
                decision = item_can_read(user, item)
                _require(type(decision) is bool, "Native Item permission decision is not definitive")
                if decision:
                    permitted.append(item)
            args["item_read"][user] = permitted

    result = evaluate(**args)
    identity()
    return result
