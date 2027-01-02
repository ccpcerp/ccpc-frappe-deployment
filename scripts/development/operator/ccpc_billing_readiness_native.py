"""Native Frappe bridge for the scoped billing readiness inventory.

Not an entrypoint, web API, or live admission mechanism. Call only in a
dedicated independently admitted DEVELOPMENT or disposable review process
with the read-only consistent snapshot already established. The caller owns
the connection and rollback, and must establish fresh permission/cache
evidence separately. Frappe's normal permission reads may populate caches;
this bridge does not invalidate shared caches or impersonate any user.
"""
from ccpc_billing_readiness_collect import collect_and_evaluate


def _exact(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _need(ok, message):
    if not ok:
        raise ValueError(message)


def native_item_reader(frappe, *, expected_site, expected_db):
    """Use pinned Frappe's explicit-user document permission API.

    The exact document, including child fields, is loaded by get_doc as in
    invoice creation. No doc.flags.ignore_permissions, no session switching,
    no ignore_share_permissions override. Only definitive boolean results
    are accepted. This proves a native decision, not cache freshness.
    """
    _need(_exact(expected_site), "Expected site required")
    session_user = frappe.session.user

    def guard():
        _need(frappe.local.site == expected_site and frappe.local.db is expected_db
              and frappe.session.user == session_user, "Native context changed")

    guard()

    def read(user, item):
        guard()
        _need(_exact(user) and user.casefold() not in ("guest", "administrator")
              and _exact(item), "Named checker and exact Item required")
        doc = frappe.get_doc("Item", item)
        _need(doc.doctype == "Item" and doc.name == item
              and not doc.flags.get("ignore_permissions"), "Native Item identity or flags mismatch")
        result = frappe.has_permission("Item", ptype="read", doc=doc,
                                       user=user, throw=False)
        guard()
        _need(type(result) is bool, "Native permission result not definitive")
        return result

    return read


def review_admitted_snapshot(frappe, *, expected_site, expected_identity,
                             issuing, requesting, intended_item_codes,
                             approved_by_uom):
    """Bridge an already admitted snapshot to the tested collector.

    It is deliberately not responsible for opening the transaction: starting
    a transaction on a reused connection can commit pending work implicitly.
    The dedicated caller must enforce database read-only and consistent
    snapshot, no concurrent permission/config edits, and cache freshness.
    The aggregate result is labeled observational, never release approval.
    """
    _need(_exact(expected_site) and frappe.local.site == expected_site,
          "Expected native site mismatch")
    db = frappe.local.db
    actor = frappe.session.user
    _need(_exact(actor), "Initialized native session required")
    reader = native_item_reader(frappe, expected_site=expected_site, expected_db=db)
    result = collect_and_evaluate(db, expected_identity=expected_identity,
                                  issuing=issuing, requesting=requesting,
                                  intended_item_codes=intended_item_codes,
                                  approved_by_uom=approved_by_uom,
                                  item_can_read=reader)
    _need(frappe.local.site == expected_site and frappe.local.db is db
          and frappe.session.user == actor, "Native context changed")
    # Do not promote a cache-backed decision to actual live acceptance.
    result["native_permission_observation"] = True
    result["permission_freshness_verified_by_bridge"] = False
    result["live_release_authorized"] = False
    return result
