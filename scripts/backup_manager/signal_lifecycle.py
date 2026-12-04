"""Signal-specific application stop adapter for review/disposable tests only.

The historical TERM plan from hold_resume.execute is an ordered stop intent,
not the command to execute here. No live entrypoint. A caller must supply
profiles from an independently reviewed exact-runtime lifecycle rehearsal.
A caught signal alone is NOT approval or proof of graceful termination.
"""
import hashlib
import json
from pathlib import Path
import stat

import active_target as target
import service_control as sc
from hold_resume import APPS, signal_plan, DOCKER

SIGNALS = {"frontend": ("INT", 2), "websocket": ("TERM", 15),
           "backend": ("TERM", 15)}
COMMANDS = {"frontend": ["nginx-entrypoint.sh"], "backend": ["start.sh"],
            "websocket": ["node", target.BENCH + "/apps/frappe/socketio.js"]}


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def check_masks(status, number):
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    need(fields.get("NSpid", "").split()[-1:] == ["1"], "Not container PID1")
    bit = 1 << (number - 1)
    caught, ignored, blocked = (int(fields[k].strip(), 16)
                                for k in ("SigCgt", "SigIgn", "SigBlk"))
    need(caught & bit and not (ignored | blocked) & bit,
         "Selected signal not caught and unblocked")


def config_fingerprint(obj, name):
    config = obj["Config"]
    need(name in SIGNALS and config["Cmd"] == COMMANDS[name]
         and config["Entrypoint"] == ["/usr/local/bin/entrypoint.sh"],
         "Unexpected application launch command")
    # No environment values or process arguments leave the host.
    value = [obj["Image"], config["Cmd"], config["Entrypoint"],
             config["User"], config["WorkingDir"]]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def snapshot(cid, name, record, proc=Path("/proc")):
    """Return private process identity and stable runtime profile, no signal."""
    need(name in SIGNALS and record["services"][name]["id"] == cid,
         "Unexpected application target")
    obj = json.loads(target.docker("inspect", cid))[0]
    need(target.identity(obj, name, cid) == record["services"][name],
         "Enrolled service changed")
    fingerprint = config_fingerprint(obj, name)
    pid = obj["State"]["Pid"]
    need(type(pid) is int and pid > 1, "Invalid PID")
    p = proc / str(pid)
    start = obj["State"]["StartedAt"]
    check_masks((p / "status").read_text(), SIGNALS[name][1])
    exe = (p / "exe").readlink()
    need(exe.is_absolute() and not str(exe).endswith(" (deleted)"),
         "Uncertain executable identity")
    args = (p / "cmdline").read_bytes()
    need(0 < len(args) <= 65536, "Uncertain PID1 command line")
    # Linux /proc stat field 22, after the final ')' delimiting comm.
    stat_fields = (p / "stat").read_text().rsplit(")", 1)[1].split()
    ticks = int(stat_fields[19])
    again = json.loads(target.docker("inspect", cid))[0]
    need(target.identity(again, name, cid) == record["services"][name]
         and again["State"]["Pid"] == pid and again["State"]["StartedAt"] == start
         and config_fingerprint(again, name) == fingerprint,
         "Process changed during inspection")
    check_masks((p / "status").read_text(), SIGNALS[name][1])
    need(int((p / "stat").read_text().rsplit(")", 1)[1].split()[19]) == ticks
         and (p / "exe").readlink() == exe and (p / "cmdline").read_bytes() == args,
         "PID1 changed during inspection")
    profile = {"config": fingerprint, "exe": str(exe),
               "argv_sha256": hashlib.sha256(args).hexdigest(),
               "signal": SIGNALS[name][0]}
    return (pid, start, ticks, profile)


def checked_command(ids, name, profile, reviewed):
    need(name in SIGNALS and set(reviewed) == set(APPS)
         and reviewed[name] == profile and profile["signal"] == SIGNALS[name][0],
         "Exact runtime rehearsal profile missing or changed")
    # Reuse legacy validator for exact six distinct IDs and allowed app.
    signal_plan(ids, name)
    return DOCKER + ("kill", "--signal=" + SIGNALS[name][0], ids[name])


def acceptable_exit(state, name):
    need(name in SIGNALS and state["Running"] is False
         and state["OOMKilled"] is False
         and state["ExitCode"] in (0, 128 + SIGNALS[name][1]),
         "Unexpected application exit; no escalation")


class SignalAwareServiceControl(sc.ServiceControl):
    """Not wired to production. Same record and ordered hold/start contract.
    reviewed_profiles must come from a separately verified exact-image
    rehearsal; this class checks equality, not authenticity of that receipt.
    """
    def __init__(self, record, gates, reviewed_profiles):
        super().__init__(record, gates)
        need(set(reviewed_profiles) == set(APPS), "Incomplete rehearsal profiles")
        self.reviewed_profiles = reviewed_profiles

    def preflight(self, ids):
        super().preflight(ids)
        for name in APPS:
            _, _, _, profile = snapshot(self.ids[name], name, self.record)
            checked_command(self.ids, name, profile, self.reviewed_profiles)

    def stop_app(self, command, cid):
        remaining = tuple(reversed(APPS))[len(self.stopped):]
        need(bool(remaining), "No further application stop allowed")
        name = remaining[0]
        need(cid == self.ids[name] and command == signal_plan(self.ids, name),
             "Unexpected ordered stop intent")
        self.assert_held(self.ids, self.stopped)
        first = snapshot(cid, name, self.record)
        actual = checked_command(self.ids, name, first[3], self.reviewed_profiles)
        need(snapshot(cid, name, self.record) == first, "Signal target changed")
        sc.run(actual)
        def exited():
            obj = json.loads(target.docker("inspect", cid))[0]
            if obj["State"]["Running"]:
                need(target.identity(obj, name, cid) == self.record["services"][name]
                     and obj["State"]["Pid"] == first[0]
                     and obj["State"]["StartedAt"] == first[1],
                     "Application restarted while waiting for exit")
                return False
            need(target.identity(obj, name, cid, False) == self.record["services"][name],
                 "Stopped identity changed")
            acceptable_exit(obj["State"], name)
            return True
        sc.await_check(exited, timeout=90)
        self.stopped += (name,)
