"""Corrected review-only lifecycle; NOT a production entrypoint.

Pinned live identity from 7B-02 and isolated 7A-06J; OCI index/config
mapping established in 9190f09abbf9649d5e30b3575f07d7b327cbdc91.
No generic forced fallback. Durable authorization and operational gates
must be separately implemented and reviewed before any live caller.
"""
import hashlib
import json
from pathlib import Path

import active_target as target
import service_control as sc
from hold_resume import APPS, DOCKER, signal_plan, start_plan
from signal_lifecycle import check_masks, config_fingerprint

LIVE_IMAGE = "sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c"
LIVE_PROFILES = {
    "backend": ("ce2e6e04b9c2c09235c705ba24f7ae76de8a4564a5a2117b96ee9a704adccbdc", "/usr/local/bin/python3.14", "8bbce3720be5532820bfd0d2267e2f37d66989a6199d64062abe27332fb8b084"),
    "frontend": ("abd6292f39af95d23a7199bf89e4d7541f528c0fbaabed7b775f548673a4a05f", "/usr/bin/bash", "ae841ffb3d34ea82ad959341a1461278b309b410ddb29d46ba26fbb17be0dd3a"),
    "websocket": ("650ee2eaaf7c06a9400252cb5e0e773651cc421d0c0107dad5797271b8754973", "/home/frappe/.nvm/versions/node/v24.13.0/bin/node", "2e690aadb804dbf7e134f621bf59a60f8bdee04eb0b4ef1e6776f54b51e9d323"),
}
EXIT_CODES = {"frontend": 0, "backend": 0, "websocket": 137}

def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def stop_command(ids, name):
    signal_plan(ids, name)  # exact six distinct IDs and app scope
    if name == "frontend":
        return DOCKER + ("exec", ids[name], "nginx", "-s", "quit")
    if name == "websocket":
        return DOCKER + ("kill", "--signal=KILL", ids[name])
    return DOCKER + ("kill", "--signal=TERM", ids[name])

def acceptable_exit(state, name):
    need(name in EXIT_CODES and state["Running"] is False
         and state["OOMKilled"] is False and state["ExitCode"] == EXIT_CODES[name],
         "Unexpected application exit; no escalation")

def snapshot(cid, name, record, proc=Path("/proc")):
    need(name in LIVE_PROFILES and record["services"][name]["id"] == cid,
         "Unexpected application target")
    def once():
        o = json.loads(target.docker("inspect", cid))[0]
        need(target.identity(o, name, cid) == record["services"][name]
             and o["Image"] == LIVE_IMAGE, "Enrolled app or image changed")
        cfg = config_fingerprint(o, name)
        pid = o["State"]["Pid"]
        need(type(pid) is int and pid > 1, "Invalid PID")
        p = proc / str(pid)
        status = (p/"status").read_text()
        fields = dict(l.split(":", 1) for l in status.splitlines() if ":" in l)
        need(fields.get("NSpid", "").split()[-1:] == ["1"], "Not PID1")
        if name == "backend":
            check_masks(status, 15)
        exe = (p/"exe").readlink()
        argv = (p/"cmdline").read_bytes()
        need(exe.is_absolute() and not str(exe).endswith(" (deleted)")
             and 0 < len(argv) <= 65536, "Invalid process identity")
        ticks = int((p/"stat").read_text().rsplit(")", 1)[1].split()[19])
        profile = (cfg, str(exe), hashlib.sha256(argv).hexdigest())
        need(profile == LIVE_PROFILES[name], "Exact reviewed runtime mismatch: " + name)
        return (pid, o["State"]["StartedAt"], ticks, profile)
    first = once()
    need(once() == first, "Process changed during inspection")
    return first

def no_websocket_clients(cid):
    # Snapshot in the exact container namespace; not a replacement for
    # ingress/alternate-route exclusion or a proof of future quiet.
    code = """from pathlib import Path
for n in ('tcp','tcp6'):
    p=Path('/proc/net')/n
    if p.exists():
        for line in p.read_text().splitlines()[1:]:
            f=line.split()
            if f[1].endswith(':2328') and f[3] not in ('0A','06'):
                raise SystemExit(1)
"""
    target.docker("exec", cid, target.BENCH + "/env/bin/python", "-c", code)

class VerifiedLifecycle(sc.ServiceControl):
    """Review-only adapter; no live CLI.

    Additional gate contract (NOT implemented here):
    require_websocket_authorization(record, cid): validate a durable,
      unconsumed, separately owner-approved exact run/target exception.
    consume_websocket_authorization(record, cid): atomically record its
      single use, after proving drain, no alternate route and no writes;
      failure must prevent command, no retry even if command fails.
    The caller must additionally review partial-failure recovery and
    authenticate all receipts; merely providing mock gates is not proof.
    """
    def __init__(self, record, gates):
        super().__init__(record, gates)
        self.websocket_attempted = False

    def preflight(self, ids):
        super().preflight(ids)
        need(not self.websocket_attempted, "Websocket exception already attempted")
        self.gates.require_websocket_authorization(self.record, self.ids["websocket"])
        for n in APPS:
            snapshot(self.ids[n], n, self.record)

    def stop_app(self, command, cid):
        remaining = tuple(reversed(APPS))[len(self.stopped):]
        need(bool(remaining), "No further application stop allowed")
        name = remaining[0]
        need(cid == self.ids[name] and command == signal_plan(self.ids, name),
             "Unexpected ordered stop intent")
        self.assert_held(self.ids, self.stopped)
        first = snapshot(cid, name, self.record)
        actual = stop_command(self.ids, name)
        if name == "websocket":
            need(not self.websocket_attempted, "Websocket exception already attempted")
            self.gates.require_websocket_authorization(self.record, cid)
            snapshot(self.ids["backend"], "backend", self.record)
            self.gates.drained(self.record)
            no_websocket_clients(cid)
            self.assert_held(self.ids, self.stopped)
            self.websocket_attempted = True
            self.gates.consume_websocket_authorization(self.record, cid)
            no_websocket_clients(cid)
        need(snapshot(cid, name, self.record) == first, "Stop target changed")
        sc.run(actual)
        def exited():
            obj = json.loads(target.docker("inspect", cid))[0]
            if obj["State"]["Running"]:
                need(target.identity(obj, name, cid) == self.record["services"][name]
                     and obj["State"]["Pid"] == first[0]
                     and obj["State"]["StartedAt"] == first[1],
                     "Application restarted while waiting")
                return False
            need(target.identity(obj, name, cid, False) == self.record["services"][name],
                 "Stopped identity changed")
            acceptable_exit(obj["State"], name)
            return True
        sc.await_check(exited, timeout=90)
        self.stopped += (name,)

    def start_app(self, command, cid):
        name = next((n for n in APPS if n in self.stopped), None)
        need(name is not None and command == start_plan(self.ids, name)
             and cid == self.ids[name], "Unexpected restart target")
        super().start_app(command, cid)
        snapshot(cid, name, self.record)
