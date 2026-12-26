import frappe
import socket
import time
import os
from frappe.utils import scheduler

assert socket.gethostname() == "48a951912597"

expected_db = os.environ["CCPC_DEV_DB_HOSTNAME"]

sites = (
    "development.localhost",
    "ccpc-integration2.localhost"
)

method = (
    "frappe.core.doctype.user_invitation."
    "user_invitation.mark_expired_invitations"
)

lock = scheduler.FileLock(
    scheduler._get_scheduler_lock_file()
)

with lock.acquire(timeout=0):

    print("CONTINUOUS RESTRICTED SCHEDULER STARTED",
          flush=True)

    tick = scheduler.get_scheduler_tick()

    assert tick > 0

    print("Scheduler interval:", tick, flush=True)

    while True:

        time.sleep(scheduler.sleep_duration(tick))

        for site in sites:

            frappe.init(site=site, sites_path=".")
            frappe.connect()

            try:
                database, server = frappe.db.sql(
                    "SELECT DATABASE(), @@hostname"
                )[0]

                assert server == expected_db
                assert database == frappe.conf.db_name

                assert not scheduler.is_scheduler_inactive()

                tasks = frappe.get_all(
                    "Scheduled Job Type",
                    filters={"stopped": 0},
                    fields=["method", "server_script"]
                )

                assert len(tasks) == 1
                assert tasks[0].method == method
                assert not tasks[0].server_script

                selected = scheduler.enqueue_events()

                print(
                    time.strftime("%Y-%m-%d %H:%M:%S"),
                    site,
                    "PERIODIC TICK: PASS",
                    "Selected:", selected,
                    flush=True
                )

            finally:
                frappe.destroy()
