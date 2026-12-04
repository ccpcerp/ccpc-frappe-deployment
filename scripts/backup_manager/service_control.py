"""Bounded same-target service control, library only; no standalone live entrypoint.

Caller must use hold_resume.execute with its existing lock, an enrolled active
record and independently reviewed operator gates. Never auto-select a target.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import time

import active_target as target
from capture_local import encode, private_dir, syncdir
from hold_resume import APPS, DATA, exclusive_lock, signal_plan, start_plan

RECORD = target.RUN / "active-target.json"
LOCK = target.RUN / "maintenance.lock"
PORTS = {"backend": 8000, "websocket": 9000, "frontend": 8080}


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def record_id(record):
    return hashlib.sha256(encode(record)).hexdigest()


def enroll(approval):
    """Explicit owner-approved root-private enrollment, no service changes."""
    need(approval == "ENROLL-VERIFIED-ACTIVE-CANDIDATE-ONLY",
         "Separate active target enrollment approval required")
    with exclusive_lock(LOCK):
        record = target.probe()
        private_dir(RECORD.parent)
        fd = os.open(RECORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(encode(record))
            f.flush()
            os.fsync(f.fileno())
        syncdir(RECORD.parent)
        return record_id(record)


def load_record():
    private_dir(RECORD.parent)
    s = RECORD.lstat()
    need(s.st_uid == 0 and s.st_mode & 0o777 == 0o600,
         "Active record not private")
    record = json.loads(target.trusted_file(RECORD))
    need(record.get("schema") == 1 and record.get("run") == target.RUN.name
         and record.get("site") == target.SITE, "Wrong enrolled target")
    target.validate_ids({s: v["id"] for s, v in record["services"].items()})
    return record


def run(argv, timeout=30):
    p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout, check=False)
    need(p.returncode == 0, "Bounded service command failed")
    return p.stdout.decode().strip()


def ping(host, port):
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request("GET", "/api/method/ping", headers={"Host": target.SITE})
        res = conn.getresponse()
        need(res.status == 200 and json.loads(res.read(65536)).get("message") == "pong",
             "Candidate HTTP ping failed")
    finally:
        conn.close()


def await_check(check, timeout=45, interval=1, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + timeout
    while True:
        if check():
            return
        remaining = deadline - clock()
        need(remaining > 0, "Service readiness/exit timeout; no forced kill")
        sleep(min(interval, remaining))


class ServiceControl:
    """Exact same enrolled candidate only, no container creation or removal.

    gates is a separately reviewed interface: before_hold(record) proves
    operator scope, disk budget, no prior unresolved run, writer/route exclusion;
    drained(record) attests request drain after socket/service stopped;
    writers_held(record) independently checks host processes/direct writers;
    public_verified(record) checks actual public HTTPS/login and correct route.
    Each must raise on failure; a generic True/no-op is not a live gate.
    """
    def __init__(self, record, gates):
        self.record = record
        self.gates = gates
        self.ids = {s: v["id"] for s, v in record["services"].items()}
        target.validate_ids(self.ids)
        self.stopped = ()
        self.ready = False

    def match(self, stopped, ingress):
        need(target.probe(stopped, ingress) == self.record,
             "Enrolled active target changed")

    def preflight(self, ids):
        need(ids == self.ids and load_record() == self.record,
             "Active target enrollment mismatch")
        self.match((), "active")
        self.gates.before_hold(self.record)
        ping("127.0.0.1", 8080)

    def close_ingress(self):
        self.match((), "active")
        run(("systemctl", "stop", target.SOCKET, target.UNIT.name), timeout=45)
        self.match((), "inactive")
        self.gates.drained(self.record)

    def assert_held(self, ids, stopped):
        need(ids == self.ids and set(stopped) == set(self.stopped),
             "Unexpected stopped service set")
        self.match(stopped, "inactive")
        self.gates.writers_held(self.record)
        if set(stopped) == set(APPS):
            sql = ("SELECT @@event_scheduler; "
                   "SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; "
                   "SELECT COUNT(*) FROM information_schema.PROCESSLIST "
                   "WHERE ID<>CONNECTION_ID() AND COMMAND<>'Daemon';")
            out = target.command(target.D + ("exec", "-i", ids["db"], "sh", "-c",
                     'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; '
                     'exec mariadb --protocol=socket -uroot --binary-mode -N'), sql.encode())
            need(out == "OFF\n0\n0", "Database not quiet")

    def stop_app(self, command, cid):
        expected = tuple(reversed(APPS))[len(self.stopped)]
        need(cid == self.ids[expected] and command == signal_plan(self.ids, expected),
             "Unexpected stop command")
        self.assert_held(self.ids, self.stopped)
        run(command)
        def exited():
            obj = json.loads(target.docker("inspect", cid))[0]
            if obj["State"]["Running"]:
                target.identity(obj, expected, cid)
                return False
            target.identity(obj, expected, cid, False)
            need(obj["State"]["ExitCode"] in (0, 143)
                 and not obj["State"]["OOMKilled"], "Unexpected application exit")
            return True
        await_check(exited)
        self.stopped += (expected,)

    def start_app(self, command, cid):
        expected = next((s for s in APPS if s in self.stopped), None)
        need(expected is not None and cid == self.ids[expected]
             and command == start_plan(self.ids, expected), "Unexpected start command")
        self.assert_held(self.ids, self.stopped)
        run(command)
        def listening():
            obj = json.loads(target.docker("inspect", cid))[0]
            target.identity(obj, expected, cid)
            probe = "import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),2); s.close()"
            p = subprocess.run(target.D + ("exec", cid, target.BENCH + "/env/bin/python",
                               "-c", probe, str(PORTS[expected])),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            return p.returncode == 0
        await_check(listening)
        self.stopped = tuple(s for s in self.stopped if s != expected)

    def assert_ready(self, ids):
        self.assert_held(ids, ())
        ping("172.22.0.7", 8080)
        self.ready = True

    def open_ingress(self):
        need(self.ready and not self.stopped, "Candidate readiness not established")
        self.match((), "inactive")
        run(("systemctl", "start", target.SOCKET), timeout=30)
        self.match((), "active")
        ping("127.0.0.1", 8080)

    def assert_public(self, ids):
        need(ids == self.ids, "Unexpected public target")
        self.match((), "active")
        self.gates.public_verified(self.record)

    def hold_on_failure(self):
        # No stop/start of app containers here. If target/proxy identity
        # cannot be established, report unverified hold for manual recovery.
        need(target.trusted_file(target.UNIT) ==
             target.trusted_file(target.RUN / "proxy-attempt/original-unit")
             and target.trusted_file(target.DROP) ==
             target.trusted_file(target.RUN / "proxy-attempt/expected-override")
             and target.digest(target.trusted_file(target.UNIT)) == self.record["proxy_unit_sha256"]
             and target.digest(target.trusted_file(target.DROP)) == self.record["proxy_override_sha256"]
             and target.prop(target.UNIT.name, "FragmentPath") == str(target.UNIT)
             and target.prop(target.UNIT.name, "DropInPaths") == str(target.DROP)
             and target.prop(target.SOCKET, "Listen") == "127.0.0.1:8080 (Stream)"
             and target.prop(target.SOCKET, "DropInPaths") == "", "Proxy identity uncertain")
        target.proxy_target(target.prop(target.UNIT.name, "ExecStart"))
        run(("systemctl", "stop", target.SOCKET, target.UNIT.name), timeout=45)
        need(all(target.prop(u, "ActiveState") == "inactive"
                 for u in (target.SOCKET, target.UNIT.name)), "Ingress hold unverified")
