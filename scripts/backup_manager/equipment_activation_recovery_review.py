"""Pure classification of the Equipment activation journal.

No host access, permissions, service actions or database operations.
A result is a review category, never a restart or import authorization.
"""
import re

APPS=("backend","websocket","frontend")
START=("PREFLIGHT_PASS","HOLD_ATTEMPTED","INGRESS_HELD")
STOP=tuple("STOP_"+n.upper()+"_"+suffix for n in reversed(APPS)
           for suffix in ("ATTEMPTED","PASS"))
CREATE=tuple(verb+"_"+n.upper()+"_"+suffix for n in APPS
             for verb in ("CREATE","START") for suffix in ("ATTEMPTED","PASS"))
END=("METADATA_APPLY_ATTEMPTED","METADATA_APPLY_PASS","PATCH_ATTEMPTED",
     "PATCH_PASS","CANDIDATE_READY","SUCCESSOR_RECORDED",
     "REOPEN_ATTEMPTED","PUBLIC_RESUMED")
CHECKPOINTS=(("EXISTING_CHECKPOINT_MATCH",),
             ("CONDITIONAL_CHECKPOINT_ATTEMPTED","CONDITIONAL_CHECKPOINT_NAS_PASS"))
SEQUENCES=tuple(START+STOP+c+CREATE+END for c in CHECKPOINTS)
RECEIPTS={"predecessor.json","baseline.json","cutover-checkpoint.json",
          "protected-sha256","successor.json","successor-binding.json","PASS"}

def classify(journal_names, receipts):
    """Accept only a contiguous prefix of the reviewed executor journal.
    Check evidence presence, not authenticity; independent readback required.
    """
    def hold(reason):
        return {"category":"HOLD_UNRECONCILED","reason":reason}
    if type(journal_names) not in (list,tuple) or type(receipts) not in (list,tuple,set):
        return hold("Malformed evidence")
    if any(type(x) is not str for x in journal_names) or any(type(x) is not str for x in receipts):
        return hold("Malformed evidence")
    ordered=sorted(journal_names)
    if len(ordered)!=len(set(ordered)):
        return hold("Duplicate journal entries")
    phases=[]
    for index,name in enumerate(ordered,1):
        match=re.fullmatch(r"([0-9]{3})-([A-Z0-9_-]+)",name)
        if not match or int(match.group(1))!=index:
            return hold("Invalid journal sequence")
        phases.append(match.group(2))
    phases=tuple(phases)
    if not phases or not any(seq[:len(phases)]==phases for seq in SEQUENCES):
        return hold("Unknown or incomplete journal ordering")
    files=set(receipts)
    if not {"predecessor.json","baseline.json"}<=files:
        return hold("Missing predecessor evidence")
    attempted={n for n in APPS if "CREATE_"+n.upper()+"_ATTEMPTED" in phases}
    created={n for n in APPS if n+".id" in files}
    if not created<=attempted:
        return hold("Unexpected candidate receipt")
    if attempted and not attempted<=created:
        return hold("Candidate create attempt without durable ID; inventory reconciliation required")
    if any(n+".id" not in files for n in APPS if "CREATE_"+n.upper()+"_PASS" in phases):
        return hold("Missing created candidate receipt")
    if attempted and "cutover-checkpoint.json" not in files:
        return hold("Missing cutover checkpoint")
    if "METADATA_APPLY_ATTEMPTED" in phases and "protected-sha256" not in files:
        return hold("Missing prewrite protected SQL evidence")
    if "PASS" in files and "PUBLIC_RESUMED" not in phases:
        return hold("Unexpected completion receipt")
    if {"successor.json","successor-binding.json"} & files and "CANDIDATE_READY" not in phases:
        return hold("Unexpected successor evidence")
    if "SUCCESSOR_RECORDED" in phases and not {"successor.json","successor-binding.json"}<=files:
        return hold("Missing successor evidence")
    if "REOPEN_ATTEMPTED" in phases:
        return {"category":"PUBLIC_ADMISSION_REVIEW","reason":"Reconcile actual ingress, successor identity and public health; do not assume rollback is safe"}
    if "SUCCESSOR_RECORDED" in phases:
        return {"category":"SUCCESSOR_HELD_REVIEW","reason":"Authenticate successor and SQL evidence before any decision on reopening"}
    if "PATCH_ATTEMPTED" in phases:
        return {"category":"PATCH_OUTCOME_REVIEW","reason":"Inspect authentic Patch Log and protected SQL; no repeated patch or database restore"}
    if "METADATA_APPLY_ATTEMPTED" in phases:
        return {"category":"METADATA_OUTCOME_REVIEW","reason":"Inspect actual three permission flags and protected SQL; commit outcome may be ambiguous"}
    if attempted:
        return {"category":"PREWRITE_REPLACEMENT_REVIEW","reason":"Reconcile every candidate ID, held ingress and exact current checkpoint before separately approved original-image recovery"}
    if "HOLD_ATTEMPTED" in phases:
        return {"category":"PRE_REPLACEMENT_REVIEW","reason":"Existing original-resume mode may be considered only after all its own admission and approval checks"}
    return {"category":"PREFLIGHT_ONLY_REVIEW","reason":"No recorded ingress hold attempt; verify current live state"}



def recover_prewrite_held(*, journal_names, receipts, originals, candidates, running,
                          adapter, mark):
    """Bounded application-only recovery transition; ingress stays held.

    No host adapter, CLI, authorization issuer, SQL write, restore, removal,
    creation or reopen. The caller must authenticate durable receipts and
    current exclusive maintenance, prove the exact unchanged cutover SQL and
    files, separately obtain recovery approval, and retain a fresh durable
    recovery journal. Adapter methods must fail closed on drift, enforce
    per-service stop/start policy, and verify exact IDs, configuration,
    endpoints, retained objects and writer boundary at every transition.

    Do not invoke again following any attempted transition without separate
    reconciliation. The adapter's admit method must reject prior recovery.
    """
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    category=classify(journal_names,receipts)["category"]
    need(category=="PREWRITE_REPLACEMENT_REVIEW","Not a prewrite replacement recovery")
    need(type(originals) is dict and set(originals)==set(APPS)
         and type(candidates) is dict and set(candidates)<={n for n in APPS if n+".id" in receipts}
         and set(candidates)=={n for n in APPS if n+".id" in receipts}
         and bool(candidates),"Wrong recovery service inventory")
    ids=list(originals.values())+list(candidates.values())
    need(all(type(cid) is str and re.fullmatch("[0-9a-f]{64}",cid) for cid in ids)
         and len(ids)==len(set(ids)),"Invalid or aliased recovery IDs")
    need(type(running) is set and running<=set(candidates.values()),
         "Unexpected running application during prewrite recovery")
    # All original apps must have stopped before any create attempt. A
    # resumed original or unexpected ID therefore requires separate review.
    originals=dict(originals); candidates=dict(candidates); current=set(running)
    adapter.admit(dict(originals),dict(candidates),set(current))
    adapter.assert_held(set(current))
    mark("PREWRITE_RECOVERY_ATTEMPTED")
    for name in reversed(APPS):
        if name not in candidates or candidates[name] not in current:
            continue
        cid=candidates[name]
        adapter.assert_held(set(current))
        mark("STOP_CANDIDATE_"+name.upper()+"_ATTEMPTED")
        adapter.stop_candidate(name,cid)
        current.remove(cid)
        adapter.assert_held(set(current))
        mark("STOP_CANDIDATE_"+name.upper()+"_PASS")
    need(not current,"Candidate still active")
    for name in APPS:
        cid=originals[name]
        adapter.assert_held(set(current))
        mark("START_ORIGINAL_"+name.upper()+"_ATTEMPTED")
        adapter.start_original(name,cid)
        current.add(cid)
        adapter.assert_held(set(current))
        mark("START_ORIGINAL_"+name.upper()+"_PASS")
    adapter.verify_original_held(dict(originals),dict(candidates))
    adapter.assert_held(set(originals.values()))
    mark("ORIGINAL_READY_HELD")
    return {"state":"ORIGINAL_READY_HELD","public_reopen_authorized":False,
            "database_restore_authorized":False}
