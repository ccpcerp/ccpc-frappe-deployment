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


def propose_inventory_advance(now,target,previous,previous_pin,expected,local,nas,history):
    """Pure append-only candidate for an independently reviewed schema2 scope.

    All supplied evidence must be independently authenticated, with fresh
    local/NAS byte verification, complete journal inventory and shared lock.
    This does not establish custody, write a pin, or authorize a scheduler.
    Require an exact one-slot append and preserve the entire previous scope;
    ambiguous or missing copies require reconciliation, not automatic advance.
    """
    from boot_identity import digest
    from boot_history import TERMINAL
    from datetime import date
    from copy import deepcopy
    now=aware(now)
    due=slot(now)
    check(isinstance(target,str) and re.fullmatch("[0-9a-f]{64}",target),
          "invalid target")
    check(type(previous) is dict and set(previous)==
          {"schema","configuration","expected","historical"}
          and type(previous["schema"]) is int and previous["schema"]==2
          and isinstance(previous["configuration"],str)
          and re.fullmatch("[0-9a-f]{64}",previous["configuration"])
          and isinstance(previous_pin,str) and digest(previous)==previous_pin
          and type(previous["historical"]) is list and len(previous["historical"])<=10000,
          "invalid previous inventory pin")
    def daily_rows(rows):
        check(type(rows) in (list,tuple) and len(rows)<=10000,
              "invalid inventory length")
        result=latest(rows,target,now)
        days=[slot(stamp).date().isoformat() for stamp,r in result.values()]
        check(all(r["class"]=="daily" for _,r in result.values())
              and days==sorted(set(days)),"daily receipts not uniquely ordered by slot")
        return result,days
    check(type(previous["expected"]) is list,"invalid previous expected inventory")
    before,before_days=daily_rows(previous["expected"])
    after,after_days=daily_rows(expected)
    check(len(after)==len(before)+1
          and list(expected[:-1])==previous["expected"]
          and after_days[-1]==due.date().isoformat(),
          "inventory must append one current receipt without altering history")
    historical_ids=set()
    for r in previous["historical"]:
        check(type(r) is dict and set(r)=={"target","run_id","manifest","class","captured_at"}
              and isinstance(r["target"],str) and re.fullmatch("[0-9a-f]{64}",r["target"])
              and isinstance(r["run_id"],str) and re.fullmatch("[0-9a-f]{32}",r["run_id"])
              and isinstance(r["manifest"],str) and re.fullmatch("[0-9a-f]{64}",r["manifest"])
              and r["class"] in ("daily","pre-upgrade")
              and aware(datetime.fromisoformat(r["captured_at"]))<=now
              and r["run_id"] not in historical_ids,"invalid historical receipt")
        historical_ids.add(r["run_id"])
    check(not historical_ids.intersection(after),"duplicate historical/current run")
    check(type(history) in (list,tuple) and len(history)<=10000,
          "invalid journal inventory")
    observed={}
    for entry in history:
        check(type(entry) in (list,tuple) and len(entry)==2
              and type(entry[0]) is str and type(entry[1]) in (list,tuple),
              "invalid journal entry")
        day,phases=entry
        check(date.fromisoformat(day).isoformat()==day and day<=due.date().isoformat()
              and day not in observed and len(phases)<=80
              and all(type(p) is str for p in phases),"invalid journal slot")
        path=tuple(phases)
        check(path in TERMINAL["daily"],"unresolved daily journal")
        observed[day]=path
    eligible={d for d,p in observed.items() if p[-1] in
              ("NAS_VERIFIED","NAS_FAILED_LOCAL_PRESERVED")}
    check(eligible==set(after_days) and observed[due.date().isoformat()][-1]=="NAS_VERIFIED",
          "expected inventory does not match completed journal")
    # NAS enumeration may be ordered by run ID, not capture date.
    for rows in (local,nas):
        check(type(rows) in (tuple,list) and len(rows)<=10000,"invalid verified inventory")
        verified=latest(rows,target,now)
        check(verified==after,"incomplete or mismatched verified backup pair")
    candidate=deepcopy(previous)
    candidate["expected"]=deepcopy(list(expected))
    return {"status":"INVENTORY_ADVANCE_CANDIDATE_ONLY","previous_pin":previous_pin,
            "candidate":candidate,"candidate_pin":digest(candidate),
            "custody_established":False,"advance_authorized":False,
            "capture_authorized":False,"publication_authorized":False,
            "deletion_authorized":False,"replay_authorized":False}


def propose_inventory_checkpoint(now,target,previous,head_pin,expected,local,nas,history):
    """Prepare a chained checkpoint against an independently trusted head.

    No durable write, signing, remote anchor, or authority to adopt the new
    head. A digest of a caller-chosen old checkpoint is not proof of freshness.
    The caller must independently establish the latest head and authenticate
    complete fresh observations under the existing maintenance lock.
    """
    from boot_identity import digest
    from boot_history import TERMINAL
    from datetime import date
    from copy import deepcopy
    now=aware(now)
    due=slot(now).date().isoformat()
    check(type(previous) is dict and set(previous)==
          {"schema","sequence","previous","target","scope","history"}
          and type(previous["schema"]) is int and previous["schema"]==1
          and type(previous["sequence"]) is int and 0<=previous["sequence"]<10000
          and ((previous["sequence"]==0 and previous["previous"] is None)
               or (previous["sequence"]>0 and isinstance(previous["previous"],str)
                   and re.fullmatch("[0-9a-f]{64}",previous["previous"])))
          and previous["target"]==target and digest(previous)==head_pin,
          "inventory checkpoint head mismatch")
    def normalized(rows):
        check(type(rows) in (tuple,list) and len(rows)<=10000,"invalid checkpoint history")
        result=[]
        for entry in rows:
            check(type(entry) in (tuple,list) and len(entry)==2
                  and type(entry[0]) is str and type(entry[1]) in (tuple,list)
                  and len(entry[1])<=80 and all(type(p) is str for p in entry[1]),
                  "invalid checkpoint journal")
            day,phases=entry
            check(date.fromisoformat(day).isoformat()==day and day<=due
                  and (not result or result[-1][0]<day)
                  and tuple(phases) in TERMINAL["daily"],
                  "unordered or unresolved checkpoint journal")
            result.append([day,list(phases)])
        return result
    check(type(previous["history"]) is list,"invalid checkpoint history")
    old=normalized(previous["history"])
    new=normalized(history)
    check(old==previous["history"] and len(new)>len(old)
          and new[:len(old)]==old,"checkpoint journal history removed or rewritten")
    check(type(previous["scope"]) is dict,"invalid checkpoint scope")
    proposal=propose_inventory_advance(now,target,previous["scope"],
             digest(previous["scope"]),expected,local,nas,history)
    # The prior scope must account for every earlier eligible journal, while
    # also preserving exact terminal failure paths with no usable receipt.
    prior_days={slot(stamp).date().isoformat() for stamp,_ in
                latest(previous["scope"]["expected"],target,now).values()}
    check(prior_days=={day for day,phases in old if phases[-1] in
                       ("NAS_VERIFIED","NAS_FAILED_LOCAL_PRESERVED")},
          "previous checkpoint receipt/history mismatch")
    candidate={"schema":1,"sequence":previous["sequence"]+1,
               "previous":head_pin,"target":target,
               "scope":deepcopy(proposal["candidate"]),"history":new}
    return {"status":"CHECKPOINT_CANDIDATE_ONLY","previous_head":head_pin,
            "candidate":candidate,"candidate_head":digest(candidate),
            "custody_established":False,"latest_head_verified":False,
            "advance_authorized":False,"capture_authorized":False,
            "publication_authorized":False,"deletion_authorized":False,
            "replay_authorized":False}


def review_checkpoint_anchor(checkpoint,target,configuration,before,after):
    """Pure comparison of an exact local checkpoint with two external observations.

    The caller must independently authenticate both observations, ensure their
    freshness and obtain them around the locked local verification. This
    function cannot establish external custody, freshness, or permission to
    adopt or write a head. Never derive the external observations from the
    local checkpoint being checked.
    """
    from boot_identity import digest
    def hex64(value):
        return type(value) is str and re.fullmatch("[0-9a-f]{64}",value) is not None
    check(hex64(target) and hex64(configuration),"invalid anchor scope")
    check(type(checkpoint) is dict and set(checkpoint)==
          {"schema","sequence","previous","target","scope","history"}
          and type(checkpoint["schema"]) is int and checkpoint["schema"]==1
          and type(checkpoint["sequence"]) is int
          and 0<=checkpoint["sequence"]<=10000
          and checkpoint["target"]==target
          and ((checkpoint["sequence"]==0 and checkpoint["previous"] is None)
               or (checkpoint["sequence"]>0 and hex64(checkpoint["previous"])))
          and type(checkpoint["scope"]) is dict
          and set(checkpoint["scope"])=={"schema","configuration","expected","historical"}
          and type(checkpoint["scope"]["schema"]) is int
          and checkpoint["scope"]["schema"]==2
          and checkpoint["scope"]["configuration"]==configuration
          and type(checkpoint["scope"]["expected"]) is list
          and type(checkpoint["scope"]["historical"]) is list
          and type(checkpoint["history"]) is list,
          "invalid local checkpoint envelope")
    for observed in (before,after):
        check(type(observed) is dict and set(observed)==
              {"schema","target","configuration","sequence","head"}
              and type(observed["schema"]) is int and observed["schema"]==1
              and observed["target"]==target and observed["configuration"]==configuration
              and type(observed["sequence"]) is int
              and 0<=observed["sequence"]<=10000 and hex64(observed["head"]),
              "invalid independent anchor observation")
    check(before==after,"independent anchor changed during review")
    check(before["sequence"]==checkpoint["sequence"]
          and before["head"]==digest(checkpoint),
          "local checkpoint differs from independent anchor")
    return {"status":"ANCHOR_COMPARISON_ONLY","sequence":before["sequence"],
            "head":before["head"],"observations_match":True,
            "custody_established":False,"latest_head_verified":False,
            "advance_authorized":False}


def review_checkpoint_transition(target,configuration,previous,previous_pin,
                                 candidate,candidate_pin,local,before,after):
    """Classify interrupted two-copy custody, without recovery authority.

    Caller independently retains both exact proposal pins before attempting
    any write, authenticates fresh external observations, and verifies local
    bytes under the shared maintenance lock. The supplied candidate must be
    the earlier reviewed proposal, never regenerated to fit observed state.
    No state here authorizes retry, overwrite, rollback or adoption.
    """
    from boot_identity import digest
    def envelope(value,pin):
        check(type(value) is dict and type(value.get("sequence")) is int
              and digest(value)==pin,"transition checkpoint pin mismatch")
        return {"schema":1,"target":target,"configuration":configuration,
                "sequence":value["sequence"],"head":pin}
    old=envelope(previous,previous_pin)
    new=envelope(candidate,candidate_pin)
    # Self-comparison validates envelope shape only, not external custody.
    review_checkpoint_anchor(previous,target,configuration,old,old)
    review_checkpoint_anchor(candidate,target,configuration,new,new)
    check(new["sequence"]==old["sequence"]+1
          and candidate["previous"]==previous_pin and candidate_pin!=previous_pin,
          "nonconsecutive checkpoint transition")
    check(type(local) is dict,"missing local checkpoint")
    local_pin=digest(local)
    check(local_pin in (previous_pin,candidate_pin),"unknown local checkpoint")
    check(before==after,"external anchor changed during transition review")
    check(before in (old,new),"unknown external anchor")
    external_checkpoint=previous if before==old else candidate
    review_checkpoint_anchor(external_checkpoint,target,configuration,before,after)
    if local_pin==previous_pin and before==old:
        status="PREDECESSOR_PAIR_OBSERVED"
    elif local_pin==candidate_pin and before==new:
        status="CANDIDATE_PAIR_OBSERVED"
    elif local_pin==candidate_pin:
        status="HOLD_LOCAL_AHEAD"
    else:
        status="HOLD_EXTERNAL_AHEAD"
    return {"status":status,"local_head":local_pin,"external_head":before["head"],
            "custody_established":False,"latest_head_verified":False,
            "advance_authorized":False,"adoption_authorized":False,
            "retry_authorized":False,"rollback_authorized":False}
