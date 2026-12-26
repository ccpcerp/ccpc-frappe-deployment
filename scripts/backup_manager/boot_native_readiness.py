"""Native readiness provider for boot_review.execute, not a live boot entrypoint.

Requires an independently verified enrollment/identity guard, called around
every probe. No startup, restore, migration, queue clearing or ingress change.
The caller owns the maintenance lock and continuous admission supervision.
"""
import re
import subprocess
import time

from hold_resume import DOCKER, validate_ids

DB_SQL = """SELECT @@event_scheduler;
SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED';
SELECT SCHEMA_NAME FROM information_schema.SCHEMATA
 WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys')
 ORDER BY SCHEMA_NAME;
"""
DB_COMMAND = (
    "sh", "-ec",
    'test "$(cat /proc/1/comm)" = mariadbd; '
    'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; '
    'exec mariadb --protocol=socket -uroot --binary-mode -N',
)
BENCH = "/home/frappe/frappe-bench"
SITE_PROBE = """import sys
import frappe
site,schema,host=sys.argv[1:]
frappe.init(site=site,sites_path=".")
try:
    if not frappe.conf.pause_scheduler or not frappe.conf.disable_scheduler:
        raise RuntimeError("scheduler not held")
    frappe.connect()
    frappe.db.sql("START TRANSACTION READ ONLY")
    if tuple(frappe.db.sql("SELECT DATABASE(), @@hostname")[0]) != (schema,host):
        raise RuntimeError("wrong site database")
    if not frappe.db.count("DocType"):
        raise RuntimeError("empty site schema")
    frappe.db.rollback()
    print("CCPC_NATIVE_SITE_READY")
finally:
    frappe.destroy()
"""

def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def run_probe(argv, data, timeout):
    # Raw stderr and SQL output are intentionally not propagated to a journal.
    try:
        p = subprocess.run(argv, input=data, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return None
    if p.returncode != 0:
        return None
    need(len(p.stdout) <= 4096, "Unexpected readiness response length")
    return p.stdout.decode("utf-8").strip()


class NativeReadiness:
    """Readiness callbacks for the six-service boot coordinator.

    ids, schema and db_hostname must come from independently authenticated
    enrollment/current-boot identity evidence, never from a guessed name.
    guard(name, cid) must raise on any identity/storage/route mismatch and
    must not change services. frontend() must perform the enrolled direct
    HTTP check (e.g. FrontendHealth), raising on failure.
    """
    def __init__(self, ids, schema, db_hostname, site, guard, frontend,
                 *, runner=run_probe, clock=time.monotonic, sleep=time.sleep,
                 budget=60, interval=1):
        validate_ids(ids)
        need(isinstance(schema, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", schema),
             "Invalid enrolled database schema")
        need(isinstance(db_hostname, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}", db_hostname),
             "Invalid enrolled database hostname")
        need(isinstance(site, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", site),
             "Invalid enrolled site")
        need(callable(guard) and callable(frontend), "Missing independent guard or frontend check")
        need(0 < interval <= budget <= 180, "Invalid readiness time budget")
        self.ids, self.schema, self.host, self.site = dict(ids), schema, db_hostname, site
        self.guard, self.frontend = guard, frontend
        self.runner, self.clock, self.sleep = runner, clock, sleep
        self.budget, self.interval = budget, interval

    def _wait(self, name, args, expected, *, data=None, stable=1):
        cid = self.ids[name]
        deadline = self.clock() + self.budget
        consecutive = 0
        while True:
            self.guard(name, cid)
            remaining = deadline - self.clock()
            need(remaining > 0, name + " readiness timeout")
            out = self.runner(DOCKER + ("exec", "-i", cid) + args,
                              data, min(5, remaining))
            self.guard(name, cid)
            need(self.clock() <= deadline, name + " readiness timeout")
            if out is None:
                consecutive = 0
            else:
                # Authenticated but incorrect data is an invariant failure,
                # not a reason to retry or start further services.
                need(out == expected, name + " unexpected readiness response")
                consecutive += 1
                if consecutive >= stable:
                    return
            remaining = deadline - self.clock()
            need(remaining > 0, name + " readiness timeout")
            self.sleep(min(self.interval, remaining))

    def ready(self, name, cid):
        need(name in self.ids and self.ids[name] == cid, "Wrong readiness identity")
        if name == "db":
            self._wait(name, DB_COMMAND, "OFF\n0\n" + self.schema,
                       data=DB_SQL.encode(), stable=3)
        elif name in ("redis-cache", "redis-queue"):
            self._wait(name, ("redis-cli", "PING"), "PONG")
        elif name == "backend":
            # First wait for the actual listening service; then check Frappe's
            # own configured database authentication and held scheduler.
            self._port(name, 8000)
            self._wait(name, ("env", "FRAPPE_STREAM_LOGGING=1", BENCH + "/env/bin/python",
                             "-B", "-c", "import os; os.chdir(" + repr(BENCH + "/sites") + ");\n" + SITE_PROBE,
                             self.site, self.schema, self.host),
                       "CCPC_NATIVE_SITE_READY")
        elif name == "websocket":
            self._port(name, 9000)
        elif name == "frontend":
            self._port(name, 8080)
            self.guard(name, cid)
            self.frontend()
            self.guard(name, cid)
        else:
            raise RuntimeError("Unknown readiness service")

    def _port(self, name, port):
        probe = ("import socket,sys; "
                 "s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),2); "
                 "s.close(); print('LISTENING')")
        self._wait(name, (BENCH + "/env/bin/python", "-B", "-c", probe, str(port)), "LISTENING")

    def assert_ready(self, ids):
        need(ids == self.ids, "Readiness scope changed")
        for name in ("db", "redis-cache", "redis-queue", "backend", "websocket", "frontend"):
            self.ready(name, ids[name])
