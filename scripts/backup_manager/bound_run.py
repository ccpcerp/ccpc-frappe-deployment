"""Bind the reviewed lifecycle, one-shot receipt and recovery journal.

Library only. No CLI, receipt issuer, live gate implementation, capture or
publication launcher. All calls must be made under the existing maintenance
lock; independently approved gate implementations remain required.
"""
import os
from pathlib import Path
import stat
import json
import active_target as target
import service_control as sc
from hold_resume import APPS, exclusive_lock, execute
from verified_lifecycle import VerifiedLifecycle, snapshot
from websocket_authorization import WebsocketAuthorization
from recovery_plan import read_journal, classify

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def private(path):
    p=Path(path)
    s=p.lstat()
    need(p.is_absolute() and p.resolve()==p and stat.S_ISDIR(s.st_mode)
         and s.st_uid==os.geteuid() and stat.S_IMODE(s.st_mode)==0o700,
         "Unsafe run directory")

class BoundGates:
    """Only receipt validation/consumption is concrete here.

    Other gates deliberately remain explicit delegate calls, not defaults.
    Never construct this with mocks/no-ops for live execution.
    """
    def __init__(self, record, authorization, operations):
        need(type(authorization) is WebsocketAuthorization, "Durable receipt required")
        need(sc.record_id(record)==authorization.record_id
             and record["services"]["websocket"]["id"]==authorization.cid,
             "Receipt not bound to enrolled target")
        self.record=record
        self.authorization=authorization
        self.operations=operations

    def _check(self,record):
        need(record==self.record and sc.record_id(record)==self.authorization.record_id,
             "Bound record changed")
        private(self.authorization.directory.parent)
        private(self.authorization.directory)

    def before_hold(self,record):
        self._check(record)
        self.operations.before_hold(record)

    def drained(self,record):
        self._check(record)
        self.operations.drained(record)

    def writers_held(self,record):
        self._check(record)
        self.operations.writers_held(record)

    def public_verified(self,record):
        self._check(record)
        self.operations.public_verified(record)

    def require_websocket_authorization(self,record,cid):
        self._check(record)
        self.authorization.require(sc.record_id(record),cid)

    def consume_websocket_authorization(self,record,cid):
        self._check(record)
        self.authorization.consume(sc.record_id(record),cid)

def build(record,authorization,operations):
    """Return adapter and exact journal path for hold_resume.execute.

    No service actions here. The future approved caller must pass this
    exact journal path, existing lock and separately reviewed capture/publish.
    """
    gates=BoundGates(record,authorization,operations)
    gates._check(record)
    journal=authorization.directory/"journal"
    need(not os.path.lexists(journal),"Existing run; inspect recovery, never replay")
    return VerifiedLifecycle(record,gates),journal

def execute_bound(record,authorization,operations,capture,publish):
    """Review-only entry to orchestration; requires real independent gates.

    Uses only the enrolled target, exact receipt run and existing lock.
    This does not issue receipts or approve live execution.
    """
    adapter,journal=build(record,authorization,operations)
    return execute(adapter.ids,sc.LOCK,journal,adapter,capture,publish)

def inspect_recovery(record,authorization):
    """Read-only inspection under existing lock; no restart or signal.

    Authenticated run identity is supplied independently by the caller.
    The consumed receipt may be expired, so recovery is not a reauthorization.
    """
    with exclusive_lock(sc.LOCK):
        return inspect_recovery_locked(record,authorization)

def inspect_recovery_locked(record,authorization):
    """Caller holds exact existing maintenance lock; no service mutation."""
    need(type(authorization) is WebsocketAuthorization
         and sc.record_id(record)==authorization.record_id
         and record["services"]["websocket"]["id"]==authorization.cid,
         "Wrong recovery run identity")
    private(authorization.directory.parent)
    private(authorization.directory)
    journal=authorization.directory/"journal"
    need(sc.load_record()==record,"Enrolled target changed")
    authorization.verify_historical(sc.record_id(record),authorization.cid)
    phases=read_journal(journal)
    ids={n:v["id"] for n,v in record["services"].items()}
    target.validate_ids(ids)
    def states():
        result={}
        for n in APPS:
            o=json.loads(target.docker("inspect",ids[n]))[0]
            running=o["State"]["Running"]
            need(type(running) is bool and target.identity(o,n,ids[n],running)==record["services"][n],
                 "Application identity changed")
            result[n]=o["State"]
        return result
    first=states()
    socket=target.prop(target.SOCKET,"ActiveState")
    proxy=target.prop(target.UNIT.name,"ActiveState")
    need(socket in ("active","inactive") and proxy in
         (("active","inactive") if socket=="active" else ("inactive",)),
         "Ingress state ambiguous")
    stopped=tuple(n for n in reversed(APPS) if not first[n]["Running"])
    need(target.probe(stopped,socket)==record,"Target/data/proxy identity changed")
    for n in APPS:
        if first[n]["Running"]:
            snapshot(ids[n],n,record)
    need(states()==first and read_journal(journal)==phases
         and target.prop(target.SOCKET,"ActiveState")==socket
         and target.probe(stopped,socket)==record,
         "Recovery state changed during inspection")
    return classify(phases,first,socket)
