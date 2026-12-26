"""Read-only private rehearsal admission; never run on persistent sites.
Run from sites directory in the existing isolated rehearsal container.
No business data or credentials are printed.
"""
import os
import socket
import subprocess
from pathlib import Path
import frappe

def require(condition, label):
    if not condition:
        raise RuntimeError(label)

require(socket.gethostname() == os.environ["CCPC_LAB_APP_HOSTNAME"], "lab app identity")
require(os.environ["CCPC_LAB_DB_HOSTNAME"] != os.environ["CCPC_LIVE_DB_HOSTNAME"], "distinct database identity")
require(subprocess.check_output(["git", "-C", "../apps/ccpcerp", "rev-parse", "HEAD"], text=True).strip() ==
        "cf03e734be2b307249a0a15bd85a088f3d7b9777", "candidate pin")
site = "development.localhost"
issuer = "Cagayan Corn Products Corporation"
requester = "Ricor Mills Corporation"
frappe.init(site=site, sites_path=".")
connected = False
try:
    require(frappe.conf.db_host == "mariadb", "lab database alias")
    frappe.connect()
    database, host = frappe.db.sql("SELECT DATABASE(), @@hostname")[0]
    connected = True
    require(host == os.environ["CCPC_LAB_DB_HOSTNAME"] and database == frappe.conf.db_name, "lab database identity")
    frappe.db.sql("START TRANSACTION READ ONLY")
    for role in ("CCPC Billing Preparer", "Finance Controller"):
        users = frappe.db.sql("""
            SELECT DISTINCT u.name FROM tabUser u JOIN `tabHas Role` r ON r.parent=u.name
            WHERE u.enabled=1 AND r.parenttype='User' AND r.parentfield='roles' AND r.role=%s
        """, (role,), pluck=True)
        eligible = set()
        for user in users:
            if user.casefold() in ("administrator", "guest") or "Stockroom Personnel" in frappe.get_roles(user):
                continue
            grants = set(frappe.db.sql("""
                SELECT for_value FROM `tabUser Permission`
                WHERE user=%s AND allow='Company' AND apply_to_all_doctypes=1
                AND IFNULL(applicable_for,'')=''
            """, (user,), pluck=True))
            if {issuer, requester}.issubset(grants):
                eligible.add(user)
        print(role, "eligible count:", len(eligible))
        if role == "CCPC Billing Preparer":
            makers = eligible
        else:
            require(any(m != c for m in makers for c in eligible), "distinct maker/checker")
    print("PRIVATE REHEARSAL ACTOR PREFLIGHT: PASS")
finally:
    if connected:
        frappe.db.rollback()
    frappe.destroy()
