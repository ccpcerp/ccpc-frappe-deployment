"""Pure daily backup policy. No live I/O, scheduler, capture or authorization."""
from datetime import datetime, time, timedelta
import re
from zoneinfo import ZoneInfo

MANILA = ZoneInfo("Asia/Manila")
CALENDAR = "*-*-* 02:00:00 Asia/Manila"
RETENTION = (7, 30, 12)


def check(ok, message):
    if not ok:
        raise ValueError(message)


def aware(value):
    check(isinstance(value, datetime) and value.utcoffset() is not None,
          "timezone-aware datetime required")
    return value.astimezone(MANILA)


def slot(now):
    now = aware(now)
    due = datetime.combine(now.date(), time(2), MANILA)
    return due if now >= due else due - timedelta(days=1)


def latest(receipts, target, now):
    """Caller supplies freshly verified trusted receipt inventory."""
    entries = {}
    for r in receipts:
        check(set(r) == {"manifest", "target", "run_id", "class", "captured_at"},
              "invalid receipt fields")
        check(r["target"] == target and re.fullmatch("[0-9a-f]{64}", r["manifest"])
              and re.fullmatch("[0-9a-f]{32}", r["run_id"]), "wrong receipt identity")
        check(r["run_id"] not in entries, "duplicate receipt run")
        check(r["class"] in ("daily", "pre-upgrade"), "invalid receipt class")
        stamp = aware(datetime.fromisoformat(r["captured_at"]))
        check(stamp <= now, "future receipt")
        entries[r["run_id"]] = (stamp, r)
    return entries


def assess(now, target, local, nas, attempted_slot=None):
    """Planning only; NAS receipts require independent mount/readback evidence.

    Proposed capture window 02:00-04:00 Manila; missed timer outside window
    alerts rather than authorizes daytime interruption. No deletion or retry.
    """
    now = aware(now)
    check(isinstance(target, str) and re.fullmatch("[0-9a-f]{64}", target),
          "invalid target")
    due = slot(now)
    if attempted_slot is not None:
        attempted_slot = aware(attempted_slot)
        check(attempted_slot == slot(attempted_slot) and attempted_slot <= due,
              "invalid attempt slot")
    l, n = latest(local, target, now), latest(nas, target, now)
    for run in l.keys() & n.keys():
        check(l[run][1] == n[run][1], "local and NAS receipt mismatch")
    def current(entries):
        return {run for run, (stamp, r) in entries.items()
                if stamp >= due and r["class"] == "daily"}
    lc, nc = current(l), current(n)
    if lc & nc:
        decision = "CURRENT_PAIR_VERIFIED"
    elif lc:
        decision = "REVIEW_PUBLICATION_ONLY"
    elif nc:
        decision = "REVIEW_LOCAL_MISSING"
    elif attempted_slot == due:
        decision = "REVIEW_PREVIOUS_ATTEMPT"
    elif now >= due + timedelta(hours=2):
        decision = "MISSED_WINDOW_REVIEW"
    else:
        decision = "REVIEW_CAPTURE_ELIGIBILITY"
    return {"slot": due.isoformat(), "decision": decision,
            "local_current": bool(lc), "nas_current": bool(nc),
            "alert_required": decision != "CURRENT_PAIR_VERIFIED",
            "capture_authorized": False, "deletion_authorized": False}
