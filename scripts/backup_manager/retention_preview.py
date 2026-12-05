"""Step 8E: receipt-based retention PREVIEW. No filesystem mutation or deletion.

All inputs must be fresh independently verified inventories under the shared
maintenance lock, with the approved target catalog and storage provenance.
Quarantined or incomplete attempts must never enter these inventories.
Monthly inventory represents actual separate verified monthly copies, not
a label on a daily NAS directory. This module does not create those copies.
"""
from datetime import datetime
import re
from daily_policy import aware, slot, RETENTION
from backup_set import retention_plan


def need(ok,msg):
    if not ok:
        raise ValueError(msg)


def inventory(rows,targets,now):
    result={}
    for row in rows:
        need(isinstance(row,dict) and set(row)=={"manifest","target","run_id","class","captured_at"},
             "Invalid receipt fields")
        need(row["target"] in targets and re.fullmatch("[0-9a-f]{64}",row["manifest"])
             and re.fullmatch("[0-9a-f]{32}",row["run_id"])
             and row["class"] in ("daily","pre-upgrade"),"Unknown receipt identity")
        when=aware(datetime.fromisoformat(row["captured_at"]))
        need(when<=now and row["run_id"] not in result,"Future or duplicate receipt")
        result[row["run_id"]]=dict(row)
    return result


def preview(now,current_target,approved_targets,local,nas,monthly,protected=()):
    """No age-only pruning: preserve unpaired, protected and pre-upgrade sets.

    Scope-specific historical target catalog must be authenticated by caller.
    Retention counts distinct Manila days/months, not number of runs.
    Keep all runs within retained periods, including same-day duplicates.
    Require a current verified local/NAS pair and current-month separate copy
    before even listing older daily candidates. Monthly candidates also need
    another independent verified matching copy, so this conservative preview
    may retain older monthly-only recovery points indefinitely.
    """
    now=aware(now)
    targets=frozenset(approved_targets)
    need(bool(targets) and current_target in targets
         and all(re.fullmatch("[0-9a-f]{64}",t) for t in targets),"Invalid approved target catalog")
    stores={name:inventory(rows,targets,now) for name,rows in
            (("local",local),("nas",nas),("monthly",monthly))}
    known={}
    for store in stores.values():
        for run,row in store.items():
            need(run not in known or known[run]==row,"Conflicting cross-store receipt")
            known[run]=row
    protected=set(protected)
    need(protected<=set(known),"Unknown protected run")
    l,n,m=(stores[k] for k in ("local","nas","monthly"))
    due=slot(now)
    current={run for run in l.keys()&n.keys() if l[run]["class"]=="daily"
             and l[run]["target"]==current_target
             and aware(datetime.fromisoformat(l[run]["captured_at"]))>=due}
    # Monthly selection is preview-only. Use latest verified pair in current
    # Manila month, never a quarantine candidate or unmatched local receipt.
    month=now.strftime("%Y-%m")
    month_pairs=[r for k,r in l.items() if k in n and r["class"]=="daily"
                 and r["target"]==current_target
                 and aware(datetime.fromisoformat(r["captured_at"])).strftime("%Y-%m")==month]
    month_pairs.sort(key=lambda r:(aware(datetime.fromisoformat(r["captured_at"])),r["run_id"]),reverse=True)
    existing_month=any(r["class"]=="daily" and r["target"]==current_target
                       and aware(datetime.fromisoformat(r["captured_at"])).strftime("%Y-%m")==month
                       for r in m.values())
    recommendation=None if existing_month or not month_pairs else month_pairs[0]["run_id"]
    reasons=[]
    if not current: reasons.append("CURRENT_PAIR_MISSING")
    if not existing_month: reasons.append("CURRENT_MONTH_COPY_MISSING")
    result={}
    for (name,store),keep in zip(stores.items(),RETENTION):
        plan=retention_plan(list(store.values()),keep,monthly=name=="monthly")
        older=set(plan["older_run_ids_for_review"])
        eligible=[]
        held={}
        for run in sorted(older):
            row=store[run]
            # The other NAS tier is not independent of NAS itself.
            paired=(run in n or run in m) if name=="local" else run in l
            if reasons:
                held[run]="GLOBAL_PREVIEW_HOLD"
            elif run in protected:
                held[run]="PROTECTED"
            elif not paired:
                held[run]="NO_INDEPENDENT_COPY"
            else:
                eligible.append(run)
        result[name]={"keep_periods":plan["keep_periods"],"older_for_review":eligible,
                      "held_older":held,"verified_count":len(store),
                      "pre_upgrade_protected":sorted(k for k,r in store.items() if r["class"]=="pre-upgrade")}
    # Never suggest removal of every independently stored copy in one plan.
    # Prefer the local daily window. If a local copy is listed for review,
    # preserve BOTH NAS tiers for that run. A later preview must use fresh
    # inventories, not concatenate historical candidates into a prune batch.
    local_review=set(result["local"]["older_for_review"])
    for name in ("nas","monthly"):
        collisions=local_review.intersection(result[name]["older_for_review"])
        result[name]["older_for_review"]=[r for r in result[name]["older_for_review"] if r not in collisions]
        result[name]["held_older"].update({r:"LOCAL_COPY_UNDER_REVIEW" for r in sorted(collisions)})
    return {"mode":"PREVIEW_ONLY","slot":due.isoformat(),"hold_reasons":reasons,
            "monthly_copy_review_run":recommendation,"stores":result,
            "deletion_authorized":False,"copy_authorized":False}
