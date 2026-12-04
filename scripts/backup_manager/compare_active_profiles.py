"""Read-only comparison against operator-reported 7A-06J recovery profiles.
No signals, service changes, NAS access, enrollment or backup.
Legacy signal fields intentionally excluded from identity comparison.
"""
import hashlib
import json
import os
from pathlib import Path
import stat

EXPECTED = {
    "backend": ("9b02ed5aff2144bba5621a671e9e188674d6134edfc850220bd70eab80905f70", "/usr/local/bin/python3.14", "8bbce3720be5532820bfd0d2267e2f37d66989a6199d64062abe27332fb8b084"),
    "frontend": ("306112c2d70610ca66651cb59163eaba8d47f2fe8938fab620d86260d3a670c7", "/usr/bin/bash", "ae841ffb3d34ea82ad959341a1461278b309b410ddb29d46ba26fbb17be0dd3a"),
    "websocket": ("639125a2f8fdbbe5d7ec590c32255ee15cbf8ef3a667c4cbf9a0969b710913bf", "/home/frappe/.nvm/versions/node/v24.13.0/bin/node", "2e690aadb804dbf7e134f621bf59a60f8bdee04eb0b4ef1e6776f54b51e9d323"),
}
PIN = "63eea92578fda118a5f80f9ee686340d95d01800"

def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def main():
    p = Path("/home/ccpcadmin/.ccpc-active-probe-9002d46/preflight_active_backup.py")
    with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_size < 65536, "Invalid staged source")
        data = f.read(65536)
    need(hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == PIN, "Source mismatch")
    env = {"__name__": "profile_library", "__file__": str(p)}
    exec(compile(data, str(p), "exec"), env)
    sc, _, _, _ = env["load"]()
    t = sc.target
    with sc.exclusive_lock(sc.LOCK):
        record = sc.load_record()
        need(sc.record_id(record) == env["EXPECTED"] and t.probe() == record, "Enrolled target changed")
        def snapshot(n):
            cid = record["services"][n]["id"]
            o = json.loads(t.docker("inspect", cid))[0]
            need(t.identity(o, n, cid) == record["services"][n], "Service changed")
            c = o["Config"]
            cfg = hashlib.sha256(json.dumps([o["Image"], c["Cmd"], c["Entrypoint"], c["User"], c["WorkingDir"]], sort_keys=True).encode()).hexdigest()
            pid = o["State"]["Pid"]
            need(type(pid) is int and pid > 1, "Invalid PID")
            p = Path("/proc") / str(pid)
            fields = dict(l.split(":", 1) for l in (p/"status").read_text().splitlines() if ":" in l)
            need(fields["NSpid"].split()[-1] == "1", "Not PID1")
            exe = (p/"exe").readlink()
            argv = (p/"cmdline").read_bytes()
            need(exe.is_absolute() and not str(exe).endswith(" (deleted)") and 0 < len(argv) <= 65536, "Invalid PID1 identity")
            ticks = int((p/"stat").read_text().rsplit(")", 1)[1].split()[19])
            term = bool(int(fields["SigCgt"], 16) & (1 << 14) and not (int(fields["SigIgn"], 16) | int(fields["SigBlk"], 16)) & (1 << 14))
            return (pid, o["State"]["StartedAt"], ticks, (cfg, str(exe), hashlib.sha256(argv).hexdigest()), o["Image"], term)
        results = {}
        for n in EXPECTED:
            a = snapshot(n)
            need(snapshot(n) == a, "Process changed during comparison")
            results[n] = a
        need(t.probe() == record, "Target changed")
        for n, a in results.items():
            print(n, json.dumps({"config": a[3][0], "exe": a[3][1], "argv_sha256": a[3][2], "image": a[4], "term_caught_unblocked": a[5], "matches": dict(zip(("config", "exe", "argv"), (x == y for x,y in zip(a[3], EXPECTED[n]))))}, sort_keys=True))
        if all(a[3] == EXPECTED[n] for n,a in results.items()) and results["backend"][5]:
            print("PASS: All three runtime fingerprints match; backend TERM preflight")
        else:
            print("HOLD: Runtime fingerprint or backend TERM mismatch; review before maintenance")
        print("HOLD: Read-only comparison; no service, backup or NAS operation")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)
        raise SystemExit(1)
