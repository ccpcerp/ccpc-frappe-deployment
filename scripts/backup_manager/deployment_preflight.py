"""Consolidated read-only preflight for the latest REVIEW enrollment.

No enrollment creation, installation, mount, service or database mutation.
The reviewed configuration digest must come from independent custody, not
from the candidate configuration itself. No live CLI or deployment authority.
This is post-storage/setup evidence: absence of an enrolled mount or units
is a HOLD, not permission to create them. Legacy NAS receipt is not live NAS
readback; release, writer and rollback proof remain separate. Schema 2
adds enrolled Caddy listener and route observations, not complete fencing.
"""
import os
from pathlib import Path
from boot_identity import digest
from boot_evidence import kernel_boot_id,daily_inventory,private
from hold_resume import exclusive_lock
from runtime_binding import Binding,RuntimeScope,hex_digest
from runtime_inspector import DaemonInspector,inspect_containers,inspect_topology
from storage_identity import StorageGuard
from frontend_health import FrontendHealth
from public_route import PublicRoute,unit_properties
from caddy_listener import validate as validate_caddy_listener,verify as verify_caddy_listener

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def canonical(path):
    need(isinstance(path,str) and Path(path).is_absolute()
         and str(Path(path))==path and Path(path).resolve()==Path(path)
         and path!="/","Unsafe reviewed path")
    return Path(path)

def build_binding(config,pinned):
    need(type(config) is dict and type(config.get("schema")) is int and
         config["schema"] in (1,2,3) and hex_digest(pinned) and digest(config)==pinned,
         "Review configuration pin mismatch")
    fields={"schema","root","lock","enrollment","runtime","storage","daemons","legacy","health","public"}
    if config["schema"]>=2:
        fields.update(("caddy","caddy_listener"))
    if config["schema"]==3:
        fields.add("installation")
    need(set(config)==fields,"Incomplete review configuration")
    root,lock=canonical(config["root"]),canonical(config["lock"])
    need(root!=lock and hex_digest(config["enrollment"]),"Invalid review namespace")
    rs=config["runtime"]
    need(type(rs) is dict and rs.get("schema")== (6 if config["schema"]==3 else 5),
         "Latest scoped review enrollment required")
    # No caller-supplied inspectors or success flags in the factory.
    inspector=DaemonInspector(config["daemons"],rs["daemons"],config["storage"]["daemon_roles"])
    storage=StorageGuard(config["storage"],rs["storage"],inspector)
    health=FrontendHealth(config["health"],rs["health"])
    public=PublicRoute(config["public"],rs["public_route"])
    installation=None
    if config["schema"]==3:
        from installation_history import BootInstallation
        installation=BootInstallation(config["installation"],rs["installation"],
                                      config["storage"],rs["storage"])
    scope=RuntimeScope(rs,digest(rs),storage,inspect_topology,
                       legacy_scope=config["legacy"],frontend_health=health,public_route=public,
                       installation=installation)
    if config["schema"]>=2:
        check_caddy_binding(config)
    return Binding(root,lock,config["enrollment"],inspect_containers,runtime_scope=scope)

def check_caddy_binding(config):
    c=config["caddy"]
    listener=config["caddy_listener"]
    validate_caddy_listener(listener,digest(listener),c,digest(c),
                            config["public"],config["runtime"]["public_route"])
    need(c["backend_host"]==config["health"]["host"],
         "Caddy backend Host differs from enrolled frontend")

def observe_caddy(config,scope,*,https):
    """Only schema 2; no caller-supplied success flags."""
    check_caddy_binding(config)
    c,listener=config["caddy"],config["caddy_listener"]
    ca=scope.public_route.configuration()
    result=verify_caddy_listener(listener,digest(listener),c,digest(c),
        config["public"],config["runtime"]["public_route"],ca,https=https)
    need(result["enrolled_process_listeners_observed"] is True and
         result["loaded_route_verified"] is True and result["tls_file_pins_observed"] is True
         and result["https_observed"] is https and result["authorized"] is False,
         "Caddy review evidence unavailable")
    return result

def preflight(config,pinned):
    """Collect exact enrolled evidence under existing nonblocking lock.

    Raises on any mismatch. Returns only a sanitized observation, never a
    token usable for mutation. Ingress checks are point-in-time snapshots.
    """
    b=build_binding(config,pinned)
    s=b.runtime_scope
    with exclusive_lock(b.lock) as fd:
        root_id=private(b.root)
        if b.installation is not None:
            b.installation.remote(fd)
        boot=kernel_boot_id()
        record=b.record()
        legacy=s.check_history(record)
        need(legacy["local_bytes_verified"] is True and legacy["replay_authorized"] is False,
             "Historical local evidence unavailable")
        def inventory():
            epochs=b.history(record)
            daily=daily_inventory(b.root/"daily",b.pinned,record["ids"],
                                  epochs={digest(e) for e in epochs.values()})
            need(all(status!="HOLD_RECONCILE" for _,status in daily),"Unresolved daily history")
            return epochs,daily
        first=inventory()
        def state():
            objects,running=b.snapshot(record)
            need(all(running.values()) or not any(running.values()),"Partial runtime; reconcile")
            return running,{n:(o["State"]["Pid"],o["State"]["StartedAt"]) for n,o in objects.items()}
        current=state()
        running=all(current[0].values())
        storage=s.check_boot_storage()
        daemons=s.daemon_epoch()
        s.check_public_config()
        route=s.public_route.scope
        def ingress():
            states={r:unit_properties(route[r],("ActiveState",))["ActiveState"]
                    for r in ("socket","service","gate")}
            if running:
                need(states["socket"]=="active" and states["gate"]=="active"
                     and states["service"] in ("active","inactive"),"Expected admitted ingress")
            else:
                need(states["socket"]=="inactive" and states["service"]=="inactive",
                     "Cold review requires held ingress")
            return states
        ingress()
        caddy=None
        if running:
            need(boot in first[0],"Running target has no completed boot receipt")
            need(b.check_boot_epoch(b.root/"boots"/("boot-"+boot),record["ids"],boot,
                                    require_all=True)==digest(first[0][boot]),"Runtime epoch changed")
            s.check_frontend_health(record["ids"])
            if config["schema"]>=2:
                caddy=observe_caddy(config,s,https=True)
            s.check_public_https()
        else:
            need(boot not in first[0],"Consumed current boot; no replay")
            if config["schema"]>=2:
                caddy=observe_caddy(config,s,https=False)
        need(s.check_boot_storage()==storage and s.daemon_epoch()==daemons,
             "Storage or daemon identity changed")
        s.check_public_config()
        ingress()
        if caddy is not None:
            need(observe_caddy(config,s,https=running)==caddy,"Caddy review changed")
        need(kernel_boot_id()==boot and b.record()==record and state()==current
             and inventory()==first and private(b.root)==root_id
             and digest(config)==pinned,"Review evidence changed")
        return {"schema":1,"status":"REVIEW_EVIDENCE_ONLY","runtime":"running" if running else "cold",
                "enrollment":b.pinned,"configuration":pinned,"boot_id":boot,
                "legacy_sets":len(legacy["completed"]),"legacy_local_bytes_verified":True,
                "nas_live_verified":False,"boot_receipts":len(first[0]),"daily_receipts":len(first[1]),
                "daily_alert":any(x=="CLEAR_HISTORY_ALERT" for _,x in first[1]),
                "private_http_verified":running,"public_https_verified":running,
                "barriers_independently_verified":False,"writers_independently_verified":False,
                "caddy_live_route_verified":caddy is not None,
                "caddy_enrolled_listeners_observed":caddy is not None,
                "caddy_complete_routes_verified":False,"rollback_verified":False,
                "deployment_authorized":False,"replay_authorized":False}


def review_daily_backups(config,config_pin,scope,pin,now,*,advance=False,budget=None):
    """Read-only, independently pinned recurring backup evidence review.

    Schema 2 additionally binds earlier-generation receipts to the existing
    independently pinned legacy inventory. Unknown/test/partial entries
    remain denied, never implicitly excluded. Caller must
    provide independent snapshot authorization and a reviewed private NAS
    namespace. No service mutation, capture, publication, delivery or pruning.
    This is a point-in-time review, not a scheduled worker or admission gate.
    Advance mode proposes exactly one new current daily receipt relative to
    the independently pinned schema2 baseline; it never persists a new pin.
    """
    # Optional caller-reviewed budget is shared by all explicit artifact
    # verification passes, including repeat local/historical checks. It
    # does not count journal bytes or interrupt blocked kernel calls.
    from backup_set import VerificationBudget
    if budget is not None:
        need(type(budget) is VerificationBudget,"Invalid daily verification budget")
        budget.check()
    options={} if budget is None else {"budget":budget}
    from backup_alerts import event,plan_daily_alerts
    from boot_evidence import local_daily_receipts
    from daily_policy import aware,latest,slot,propose_inventory_advance
    from nas_mount import NasMount
    from publish_nas import review_nas_inventory
    now=aware(now)
    need(type(scope) is dict and type(scope.get("schema")) is int
         and scope["schema"] in (1,2)
         and set(scope)==({"schema","configuration","expected"} if scope["schema"]==1
                          else {"schema","configuration","expected","historical"})
         and scope["configuration"]==config_pin and hex_digest(pin)
         and digest(scope)==pin and type(scope["expected"]) is list
         and len(scope["expected"])<=10000,"Daily review scope mismatch")
    need(type(config) is dict and config.get("schema")==3,
         "Installation-bound configuration required")
    need(type(advance) is bool and (not advance or scope["schema"]==2),
         "Inventory advancement requires schema2 baseline")
    b=build_binding(config,config_pin)
    expected=scope["expected"]
    expected_rows=latest(expected,b.pinned,now)
    with exclusive_lock(b.lock):
        if budget is not None:
            budget.check()
        root_id=private(b.root)
        record=b.record()
        completion=b.installation.local()
        epochs=b.history(record)
        root=b.root/"daily"
        def local():
            return local_daily_receipts(root,b.pinned,record["ids"],
                                        epochs={digest(e) for e in epochs.values()},**options)
        first=local()
        if advance:
            observed=list(first["expected"])
            need(len(observed)==len(expected)+1 and observed[:-1]==expected,
                 "Inventory advancement requires exactly one append to independent pin")
            expected=observed
            expected_rows=latest(expected,b.pinned,now)
        else:
            need(list(first["expected"])==expected,
                 "Expected daily receipt inventory differs from independent pin")
        historical=()
        def legacy():
            from legacy_history import verify_inventory
            return verify_inventory(config["legacy"],config["runtime"]["legacy"],include_receipts=True,**options)
        if scope["schema"]==2:
            observed_legacy=legacy()
            need(type(scope["historical"]) is list
                 and list(observed_legacy["receipts"])==scope["historical"],
                 "Historical NAS receipt inventory differs from independent pin")
            historical=tuple(scope["historical"])
        adapter=NasMount()
        remote=review_nas_inventory(b.pinned,expected,root,adapter.mount,adapter.assert_mount,
                                    historical=historical,**options)
        if scope["schema"]==2:
            need(legacy()==observed_legacy,"Historical backup evidence changed")
        need(remote["nas_live_verified"] is True and remote["publication_authorized"] is False
             and remote["replay_authorized"] is False and remote["deletion_authorized"] is False,
             "Incomplete NAS review evidence")
        need(local()==first and b.record()==record and b.history(record)==epochs
             and b.installation.local()==completion and private(b.root)==root_id
             and digest(config)==config_pin and digest(scope)==pin,
             "Daily review evidence changed")
        if budget is not None:
            budget.check()
        if advance:
            need(not first["missing_local"] and not remote["missing"]
                 and not remote["historical_missing"]
                 and sorted(remote["historical_nas"],key=lambda r:r["run_id"])==
                     sorted(historical,key=lambda r:r["run_id"]),
                 "Inventory advancement requires complete historical and daily evidence")
            proposal=propose_inventory_advance(now,b.pinned,scope,pin,expected,
                          first["local"],remote["nas"],first["history"])
            if budget is not None:
                budget.check()
            return dict(proposal,configuration=config_pin,nas_live_verified=True,
                        historical_nas_verified=len(historical),
                        delivery_authorized=False,deployment_authorized=False,
                        restore_authorized=False)
        result=plan_daily_alerts(now,b.pinned,first["local"],remote["nas"],first["history"])
        missing_local=set(first["missing_local"])
        missing_nas=set(remote["missing"])
        events={e["event_id"]:e for e in result["events"]}
        for run in sorted(missing_local|missing_nas):
            stamp,_=expected_rows[run]
            due=slot(stamp)
            code=("EXPECTED_BACKUP_BOTH_MISSING" if run in missing_local and run in missing_nas
                  else "EXPECTED_LOCAL_COPY_MISSING" if run in missing_local
                  else "EXPECTED_NAS_COPY_MISSING")
            item=event(b.pinned,due,code)
            events[item["event_id"]]=item
        if remote.get("historical_missing",()):
            item=event(b.pinned,slot(now),"HISTORICAL_NAS_COPY_MISSING")
            events[item["event_id"]]=item
        result["events"]=tuple(sorted(events.values(),key=lambda e:(e["slot"],e["code"])))
        result["review_required"]=bool(events)
        if budget is not None:
            budget.check()
        return dict(result,status="DAILY_BACKUP_EVIDENCE_ONLY",
                    configuration=config_pin,scope=pin,
                    local_verified=len(first["local"]),nas_verified=len(remote["nas"]),
                    missing_local=tuple(sorted(missing_local)),missing_nas=tuple(sorted(missing_nas)),
                    historical_nas_verified=len(remote.get("historical_nas",())),
                    historical_missing=remote.get("historical_missing",()),
                    nas_live_verified=True,publication_authorized=False,
                    deployment_authorized=False,restore_authorized=False)


def review_daily_with_policy(config,config_pin,scope,pin,now,policy,policy_pin,*,advance=False):
    """Budget-required review entry point; historical unbudgeted API is not live authority.

    The caller independently authenticates the policy pin, configuration and
    inventory scope. The policy is operation-specific, not a user-provided
    mutable budget object. This is still a cooperative artifact budget,
    not a hard operation timeout or a scheduler/admission decision.
    """
    from backup_set import VerificationBudget
    from copy import deepcopy
    need(type(policy) is dict and set(policy)==
         {"schema","configuration","inventory","operation","max_bytes","max_seconds"}
         and type(policy["schema"]) is int and policy["schema"]==1
         and hex_digest(config_pin) and hex_digest(pin) and hex_digest(policy_pin)
         and type(advance) is bool
         and policy["configuration"]==config_pin and policy["inventory"]==pin
         and policy["operation"]==("advance-review" if advance else "daily-review")
         and digest(policy)==policy_pin,
         "Daily verification policy mismatch")
    checked=deepcopy(policy)
    need(digest(checked)==policy_pin,"Daily verification policy changed")
    budget=VerificationBudget(checked["max_bytes"],checked["max_seconds"])
    result=review_daily_backups(config,config_pin,scope,pin,now,advance=advance,budget=budget)
    budget.check()
    need(digest(policy)==policy_pin and digest(checked)==policy_pin
         and digest(config)==config_pin and digest(scope)==pin,
         "Daily verification policy or scope changed")
    return dict(result,verification_policy=policy_pin,
                artifact_bytes_reserved=budget.reserved,
                artifact_byte_limit=checked["max_bytes"],
                cooperative_seconds_limit=checked["max_seconds"],
                hard_timeout_verified=False,policy_custody_established=False)


def _daily_worker_namespace(parent_namespace):
    """Worker-only private mount namespace; no parent namespace changes."""
    import ctypes
    from nas_mount import records
    need(os.geteuid()==0,"Daily NAS worker requires root")
    libc=ctypes.CDLL(None,use_errno=True)
    need(libc.unshare(0x00020000)==0,"Daily worker mount namespace creation failed")
    libc.mount.argtypes=[ctypes.c_char_p,ctypes.c_char_p,ctypes.c_char_p,
                         ctypes.c_ulong,ctypes.c_void_p]
    need(libc.mount(None,b"/",None,16384|262144,None)==0,
         "Daily worker mount propagation failed")
    observed=os.readlink("/proc/self/ns/mnt")
    need(observed!=parent_namespace and observed!=os.readlink("/proc/1/ns/mnt")
         and not any(any(x.startswith(("shared:","master:","propagate_from:"))
                         for x in row["propagation"]) for row in records()),
         "Daily worker namespace not private")
    return observed


class DailyReviewWorker:
    """One-shot supervised READ-ONLY review, not a live installed controller.

    The worker acquires and releases its own existing maintenance lock in
    review_daily_with_policy. A timeout revokes the parent's result, not the
    worker's lock. Do not kill, unlock, remount or start another operation
    on timeout. A blocked worker can remain alive with the lock held.
    Worker creates a separate private mount namespace and checks controller
    identity before review and result emission. Caller must be single-threaded;
    external process/cgroup custody and operator reconciliation
    remain mandatory before live use. No automatic retry or scheduler.
    """
    def __init__(self):
        self.used=False
        self.pid=None
        self.exit_status=None

    def poll_exit(self):
        if self.pid is not None:
            got,status=os.waitpid(self.pid,os.WNOHANG)
            if got:
                self.pid=None
                self.exit_status=status
        return self.exit_status

    def run(self,config,config_pin,scope,pin,now,policy,policy_pin,*,advance=False):
        import json
        import select
        import time
        need(not self.used,"Daily review worker already consumed; HOLD")
        self.used=True
        need(len(os.listdir("/proc/self/task"))==1,"Single-threaded review controller required")
        need(type(policy) is dict and hex_digest(policy_pin)
             and digest(policy)==policy_pin
             and type(policy.get("max_seconds")) is int
             and 1<=policy["max_seconds"]<=86400,"Daily worker policy mismatch")
        parent=os.getpid()
        parent_namespace=os.readlink("/proc/self/ns/mnt")
        deadline=time.monotonic()+policy["max_seconds"]
        limit=8*1024*1024
        r,w=os.pipe2(os.O_CLOEXEC)
        try:
            self.pid=os.fork()
            if self.pid==0:
                os.close(r)
                try:
                    need(os.getppid()==parent,"Daily worker controller disappeared")
                    worker_namespace=_daily_worker_namespace(parent_namespace)
                    need(os.getppid()==parent and time.monotonic()<deadline,
                         "Daily worker controller lost or deadline elapsed")
                    result=review_daily_with_policy(config,config_pin,scope,pin,now,
                                                    policy,policy_pin,advance=advance)
                    need(os.getppid()==parent and
                         os.readlink("/proc/self/ns/mnt")==worker_namespace,
                         "Daily worker controller or namespace lost")
                    raw=json.dumps(result,sort_keys=True,separators=(",",":"),
                                   allow_nan=False).encode()
                    need(0<len(raw)<=limit,"Daily worker result exceeds limit")
                    view=memoryview(raw)
                    while view:
                        written=os.write(w,view)
                        need(written>0,"Daily worker result truncated")
                        view=view[written:]
                    os._exit(0)
                except BaseException:
                    os._exit(1)
            os.close(w)
            w=None
            raw=bytearray()
            while True:
                remaining=deadline-time.monotonic()
                if remaining<=0:
                    raise TimeoutError("Daily review deadline; HOLD worker/lock state uncertain")
                ready,_,_=select.select([r],[],[],remaining)
                if not ready:
                    raise TimeoutError("Daily review deadline; HOLD worker/lock state uncertain")
                part=os.read(r,min(65536,limit+1-len(raw)))
                if not part:
                    break
                raw.extend(part)
                need(len(raw)<=limit,"Oversized daily worker result; HOLD")
            while self.poll_exit() is None:
                if time.monotonic()>=deadline:
                    raise TimeoutError("Daily review worker exit uncertain; HOLD")
                time.sleep(.01)
            if time.monotonic()>=deadline:
                raise TimeoutError("Daily review deadline; HOLD")
            need(os.WIFEXITED(self.exit_status) and os.WEXITSTATUS(self.exit_status)==0,
                 "Daily review worker failed; HOLD")
            result=json.loads(raw)
            need(type(result) is dict and result.get("verification_policy")==policy_pin
                 and result.get("configuration")==config_pin
                 and result.get("hard_timeout_verified") is False
                 and result.get("policy_custody_established") is False
                 and os.readlink("/proc/self/ns/mnt")==parent_namespace
                 and digest(policy)==policy_pin and digest(config)==config_pin and digest(scope)==pin,
                 "Daily review worker result or scope mismatch; HOLD")
            return result
        finally:
            os.close(r)
            if w is not None:
                os.close(w)
            # No signal or unlock: an uninterruptible read-only child must
            # retain its own lock until it really exits. Caller can poll_exit.


def review_daily_recorded(config,config_pin,scope,pin,now,policy,policy_pin,
                          authorization,authorization_pin,*,advance=False):
    """Durable one-shot review attempt, no live installer or scheduler.

    Caller independently authenticates every pin, pre-provisions the fixed
    private journal root, and retains returned completion pins externally.
    The existing maintenance lock serializes attempt and completion records;
    the worker independently obtains that lock for artifact verification.
    A missing/partial/unknown record is HOLD, even after worker exit.
    No automatic retry, cleanup, reconciliation or deployment authority.
    This guards callers of this entry point, not other legacy review APIs.
    """
    from boot_evidence import intent
    from capture_local import encode,syncdir
    from recurring_capture import write_private
    from copy import deepcopy
    need(type(config) is dict and hex_digest(config_pin) and digest(config)==config_pin
         and type(scope) is dict and hex_digest(pin) and digest(scope)==pin
         and type(policy) is dict and hex_digest(policy_pin) and digest(policy)==policy_pin
         and type(advance) is bool,"Recorded review input pin mismatch")
    root=canonical(config["root"])/"daily-review-attempts"
    lock=canonical(config["lock"])
    need(root!=lock and root not in lock.parents and lock not in root.parents,
         "Overlapping review journal and lock")
    need(type(authorization) is dict and set(authorization)==
         {"schema","configuration","inventory","policy","advance","attempt","root_identity","previous"}
         and type(authorization["schema"]) is int and authorization["schema"]==1
         and authorization["configuration"]==config_pin and authorization["inventory"]==pin
         and authorization["policy"]==policy_pin and authorization["advance"] is advance
         and hex_digest(authorization["attempt"]) and hex_digest(authorization_pin)
         and digest(authorization)==authorization_pin,
         "Recorded review authorization mismatch")
    checked=deepcopy(authorization)
    previous=checked["previous"]
    identity=checked["root_identity"]
    need(type(identity) is list and len(identity)==2
         and all(type(x) is int and x>=0 for x in identity) and identity[1]>0
         and type(previous) is list and len(previous)<1000,
         "Invalid review history scope")
    rows={}
    for row in previous:
        need(type(row) is dict and set(row)=={"attempt","completion"}
             and hex_digest(row["attempt"]) and hex_digest(row["completion"])
             and row["attempt"] not in rows,"Invalid or duplicate prior review")
        rows[row["attempt"]]=row["completion"]
    attempt=checked["attempt"]
    need(attempt not in rows,"Review attempt already consumed; HOLD")
    directory=root/("attempt-"+attempt)
    marker={"schema":1,"attempt":attempt,"authorization":authorization_pin,
            "configuration":config_pin,"inventory":pin,"policy":policy_pin,"advance":advance}
    def guard(current):
        need(list(private(root))==identity and digest(authorization)==authorization_pin
             and digest(checked)==authorization_pin and digest(config)==config_pin
             and digest(scope)==pin and digest(policy)==policy_pin,
             "Review journal or scope changed")
        names={"attempt-"+name for name in rows}
        if current:
            names.add(directory.name)
        need(set(os.listdir(root))==names,"Unresolved or unknown review attempt; HOLD")
        for name,completion in rows.items():
            old=root/("attempt-"+name)
            old_id=private(old)
            need(set(os.listdir(old))=={"attempted.json","completed.json"},
                 "Unresolved prior review; HOLD")
            first=intent(old/"attempted.json")
            final=intent(old/"completed.json")
            need(type(first) is dict and first.get("attempt")==name
                 and type(final) is dict and set(final)=={"schema","attempt","attempted","result"}
                 and type(final["schema"]) is int and final["schema"]==1
                 and final["attempt"]==name and final["attempted"]==digest(first)
                 and hex_digest(final["result"]) and digest(final)==completion
                 and private(old)==old_id and intent(old/"attempted.json")==first
                 and intent(old/"completed.json")==final,
                 "Prior review completion differs from independent pin; HOLD")
    with exclusive_lock(lock):
        guard(False)
        directory.mkdir(mode=0o700)
        syncdir(root)
        directory_id=private(directory)
        write_private(directory/"attempted.json",encode(marker))
        syncdir(directory)
        guard(True)
        need(intent(directory/"attempted.json")==marker,"Attempt receipt mismatch")
    result=DailyReviewWorker().run(config,config_pin,scope,pin,now,policy,policy_pin,advance=advance)
    with exclusive_lock(lock):
        guard(True)
        need(private(directory)==directory_id
             and set(os.listdir(directory))=={"attempted.json"}
             and intent(directory/"attempted.json")==marker,"Attempt custody changed; HOLD")
        final={"schema":1,"attempt":attempt,"attempted":digest(marker),"result":digest(result)}
        write_private(directory/"completed.json",encode(final))
        syncdir(directory)
        need(intent(directory/"completed.json")==final and private(directory)==directory_id
             and set(os.listdir(directory))=={"attempted.json","completed.json"},
             "Review completion receipt mismatch; HOLD")
        guard(True)
    return dict(result,review_attempt=attempt,review_completion=digest(final),
                review_history_custody_established=False)
