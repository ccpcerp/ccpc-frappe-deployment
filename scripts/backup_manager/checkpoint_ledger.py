"""Disposable SQLite checkpoint ledger reference, not a deployed trust anchor.

The caller supplies a dedicated connection and independently reviewed scope,
baseline and proposal pins. No connection creation, live configuration,
external authentication, scheduler, repair or recovery authority. A database
copy can be rolled back by its administrator; SQLite is not an independent
monotonic trust service merely because its transactions are durable.
"""
import re
import sqlite3
from daily_policy import review_checkpoint_transition


def require(ok,message):
    if not ok:
        raise ValueError(message)


def hex64(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}",value) is not None


def ready(db):
    require(isinstance(db,sqlite3.Connection) and not db.in_transaction
            and db.isolation_level is None,"Dedicated idle SQLite connection required")
    require(db.execute("PRAGMA main.journal_mode").fetchone()==("delete",)
            and db.execute("PRAGMA main.synchronous").fetchone()[0]>=2,
            "Durable disposable SQLite settings required")


def _read(db,target,configuration):
    require(hex64(target) and hex64(configuration),"Invalid ledger scope")
    rows=db.execute("SELECT sequence,target,configuration,head,previous "
                    "FROM main.checkpoint_anchor ORDER BY sequence LIMIT 10002").fetchall()
    require(1<=len(rows)<=10001,"Empty or oversized ledger")
    prior=None
    seen=set()
    for i,(seq,t,c,head,previous) in enumerate(rows):
        require(type(seq) is int and seq==i and t==target and c==configuration
                and hex64(head) and head not in seen and previous==prior,
                "Invalid ledger chain")
        seen.add(head)
        prior=head
    return {"schema":1,"target":target,"configuration":configuration,
            "sequence":len(rows)-1,"head":prior}


def read_anchor(db,target,configuration):
    """Read one consistent database snapshot; no freshness claim."""
    ready(db)
    db.execute("BEGIN")
    try:
        result=_read(db,target,configuration)
        db.execute("COMMIT")
        return result
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def append_anchor(db,target,configuration,previous,previous_pin,candidate,candidate_pin):
    """Atomic compare-and-append against the stored predecessor.

    Requires a previously verified proposal. An ambiguous commit must be
    inspected against independently retained pins, never blindly retried.
    The connection/database provisioning and trust boundary are outside
    this reference component.
    """
    ready(db)
    db.execute("BEGIN IMMEDIATE")
    try:
        observed=_read(db,target,configuration)
        result=review_checkpoint_transition(target,configuration,previous,previous_pin,
                     candidate,candidate_pin,previous,observed,observed)
        require(result["status"]=="PREDECESSOR_PAIR_OBSERVED",
                "Ledger predecessor mismatch; HOLD")
        sequence=candidate["sequence"]
        db.execute("INSERT INTO main.checkpoint_anchor"
                   "(sequence,target,configuration,head,previous) VALUES(?,?,?,?,?)",
                   (sequence,target,configuration,candidate_pin,previous_pin))
        expected={"schema":1,"target":target,"configuration":configuration,
                  "sequence":sequence,"head":candidate_pin}
        require(_read(db,target,configuration)==expected,"Ledger append mismatch")
        db.execute("COMMIT")
        return expected
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
