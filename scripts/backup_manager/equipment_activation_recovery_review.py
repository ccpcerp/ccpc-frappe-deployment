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
