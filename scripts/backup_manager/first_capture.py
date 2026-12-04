"""First managed capture integration, review-only library, not a live CLI.

Requires independently issued exact-run owner approval, manually coordinated
exclusive access, root-private staging and private mount namespace.
No schedule, pruning, database restore, fallback or automatic recovery.
"""
import os
from pathlib import Path
import re
import stat
import active_target as target
import service_control as sc
import backup_set
import capture_local as local
import publish_nas as pub
from nas_mount import NasMount
from bound_run import execute_bound, private
from manual_gates import ManualGates, SCOPE
from recovery_plan import read_journal, NORMAL

RUNS=target.RUN/"managed-backup-runs"
SETS=target.RUN/"managed-backup-sets"
EXPECTED_RECORD="e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb"
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def tree_size(root):
    root=Path(root)
    s=root.lstat()
    need(stat.S_ISDIR(s.st_mode) and root.resolve()==root,"Unsafe capacity source")
    total=count=0
    def error(exc):
        raise exc
    for folder,dirs,files in os.walk(root,followlinks=False,onerror=error):
        for name in dirs+files:
            st=(Path(folder)/name).lstat()
            need(st.st_dev==s.st_dev and (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)),
                 "Unexpected capacity tree entry")
            count+=1
            if stat.S_ISREG(st.st_mode):
                total+=st.st_size
    return total,count

def allowance(record):
    site=Path(record["volumes"]["sites"])/target.SITE
    db,_=tree_size(record["volumes"]["db-data"])
    public,np=tree_size(site/"public/files")
    private_bytes,nr=tree_size(site/"private/files")
    return max(2*1024**3,4*db+2*(public+private_bytes)+4096*(np+nr))

def capacity(path,estimate):
    s=os.statvfs(path)
    need(s.f_bavail*s.f_frsize>=estimate and s.f_favail>=128,
         "Insufficient local planning capacity")

def prior_runs(current):
    private(RUNS)
    private(SETS)
    for p in RUNS.iterdir():
        need(re.fullmatch(r"[0-9a-f]{32}",p.name) is not None,
             "Unknown managed run; review before capture")
        private(p)
        if p==current:
            need(not os.path.lexists(p/"journal"),"Current run already attempted")
        else:
            phases=read_journal(p/"journal")
            need(phases==NORMAL,"Unresolved or invalid previous run")
    for p in SETS.iterdir():
        need(re.fullmatch(r"[0-9a-f]{32}",p.name) is not None,
             "Unresolved local backup staging or unknown entry")
        private(p)
        backup_set.verify(p,EXPECTED_RECORD)

class FirstCaptureGates(ManualGates):
    def __init__(self,record,authorization,host,scope,approval_ref,deadline,mount):
        super().__init__(record,authorization,host,scope,approval_ref,deadline)
        self.mount=mount

    def before_hold(self,record):
        need(sc.record_id(record)==EXPECTED_RECORD,"Wrong enrolled active release")
        prior_runs(self.authorization.directory)
        estimate=allowance(record)
        capacity(SETS,estimate)
        # Refresh actual remote capacity before downtime, no NAS write.
        with self.mount.mount("ro") as remote:
            self.mount.assert_mount(remote,"ro")
            s=os.statvfs(remote)
            need(s.f_bavail*s.f_frsize>=estimate,"Insufficient NAS planning capacity")
        super().before_hold(record)

def capture_callbacks(record,authorization,mount):
    run=authorization.directory
    need(run.parent==RUNS,"Wrong managed run parent")
    private(run)
    private(SETS)
    tid=sc.record_id(record)
    need(tid==EXPECTED_RECORD==authorization.record_id,"Wrong capture target")
    def capture(quiet):
        quiet()
        capacity(SETS,allowance(record))
        metadata={"target":tid,"maintenance_run":authorization.run_id,
                  "enrolled_record":record,
                  "consistency":"application hold; native global read lock; attachment hold",
                  "repair_source":"candidate-only Department repair; preserve exact release and repair evidence"}
        site=Path(record["volumes"]["sites"])/target.SITE
        def dump(raw):
            quiet()
            local.native_dump(record["services"]["db"]["id"],record["database"],
                              raw,run/"native-dump.log")
            quiet()
        dest,receipt=local.produce(SETS,site,tid,"daily",metadata,quiet,dump,backup_set.verify)
        need(backup_set.verify(dest,tid,receipt["manifest"])==receipt,"Local receipt changed")
        # Durable pointer outside backup set; no secret material in printed status.
        local.write(run/"local-receipt.json",local.encode(receipt))
        local.syncdir(run)
        return dest,receipt
    def publish(dest,receipt):
        need(backup_set.verify(dest,tid,receipt["manifest"])==receipt,
             "Local set not verified")
        result=pub.publish(dest,receipt,mount.mount,mount.assert_mount)
        local.write(run/"nas-receipt.json",local.encode(result))
        local.syncdir(run)
        return result
    return capture,publish

def execute_first(record,authorization,host,scope,approval_ref,deadline):
    """Reviewed caller only; this is not approval issuance or a CLI."""
    need(scope==SCOPE and authorization.directory.parent==RUNS,
         "Wrong coordinated first-capture scope")
    os.umask(0o077)
    NasMount.preflight()
    mount=NasMount()
    gates=FirstCaptureGates(record,authorization,host,scope,approval_ref,deadline,mount)
    capture,publish=capture_callbacks(record,authorization,mount)
    return execute_bound(record,authorization,gates,capture,publish)
