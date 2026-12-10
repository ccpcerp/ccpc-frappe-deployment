"""Hosted isolated actual encrypted SMB publication and RO readback.

Only loopback inside a disposable private network and mount namespace.
No production share, credentials, host service or adapter substitution in
production. Linux CIFS/Samba semantics are tested, not NAS hardware.
"""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from unittest.mock import patch
from backup_set import verify
from capture_local import produce
import nas_mount
from publish_nas import publish,review_nas_inventory
from test_smb_native_restore_actual import capture as native_capture,retrieve,restore

def run(*args,stdin=None,timeout=30):
    p=subprocess.run(args,input=stdin,capture_output=True,timeout=timeout)
    if p.returncode:
        # Only synthetic fixture output; no credentials passed as argv.
        print("Fixture command failed:",args[0],p.stderr.decode(errors="replace")[-1000:],flush=True)
        p.check_returncode()
    return p.stdout

def reject(fn,error,match=None):
    try:
        fn()
    except error as e:
        if match is not None:
            assert match in str(e),str(e)
        return
    raise AssertionError("Unsafe fixture operation accepted")

def exercise_combined_review(root,local,receipt,*,legacy=None,legacy_remote=None):
    """Actual local bytes/journal/flock and encrypted RO NAS provider.
    Synthetic binding/epoch/installation receipt only; no live enrollment.
    Runs inside the existing independently guarded hosted SMB namespace.
    """
    import shutil
    from datetime import datetime,timezone
    from unittest.mock import MagicMock
    from boot_identity import digest
    from boot_history import DAILY_OK
    from hold_resume import APPS,DATA,Journal,exclusive_lock
    from recurring_capture import write_private
    from capture_local import encode
    from daily_policy import slot
    from deployment_preflight import review_daily_backups
    review_root=root/("combined-review" if legacy is None else "combined-historical-review")
    review_root.mkdir(mode=0o700)
    lock=review_root/"lock"
    lock.touch(mode=0o600)
    daily=review_root/"daily"
    daily.mkdir(mode=0o700)
    day=slot(datetime.fromisoformat(receipt["captured_at"])).date().isoformat()
    directory=daily/("daily-"+day)
    j=Journal(directory)
    candidate=directory/"candidate-quarantine"
    candidate.mkdir(mode=0o700)
    copied=candidate/local.name
    shutil.copytree(local,copied)
    assert verify(copied,receipt["target"])==receipt
    ids={n:format(i+1,"064x") for i,n in enumerate(APPS+DATA)}
    epoch={"fixture":"synthetic enrolled epoch"}
    write_private(directory/"intent.json",encode(dict(schema=2,target=receipt["target"],
        slot=day,ids=ids,mode="recurring-review",epoch=digest(epoch))))
    for name in ("local-verified.json","publication-eligible.json"):
        write_private(directory/name,encode(receipt))
    for phase in DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED"):
        j.mark(phase)
    config={"schema":3,"root":str(review_root),"lock":str(lock)}
    historical=()
    if legacy is not None:
        from legacy_history import verify_inventory
        assert legacy_remote is not None and legacy_remote.is_dir()
        historical=verify_inventory(legacy.scope,legacy.pin,include_receipts=True)["receipts"]
        assert len(historical)==1
        config.update(legacy=legacy.scope,runtime={"legacy":legacy.pin})
    cp=digest(config)
    scope={"schema":1,"configuration":cp,"expected":[receipt]}
    if legacy is not None:
        scope.update(schema=2,historical=list(historical))
    pin=digest(scope)
    binding=MagicMock(root=review_root,lock=lock,pinned=receipt["target"])
    binding.record.return_value={"ids":ids}
    binding.history.return_value={"fixture":epoch}
    binding.installation.local.return_value={"completion":"synthetic fixture"}
    now=datetime.now(timezone.utc)
    # The test uses real local and remote verifier functions. Only the
    # production configuration/installation binding factory is substituted.
    with patch("deployment_preflight.build_binding",return_value=binding):
        def invoke():
            return review_daily_backups(config,cp,scope,pin,now)
        result=invoke()
        assert result["local_verified"]==result["nas_verified"]==1
        assert not result["missing_local"] and not result["missing_nas"]
        assert result["nas_live_verified"] and not result["review_required"]
        assert result["historical_nas_verified"]==len(historical)
        assert not result["historical_missing"]
        from backup_set import VerificationBudget,FILES
        def cost(path):
            return sum((path/n).stat().st_size for n in FILES)+2*sum(
                (path/n).stat().st_size for n in ("manifest.json","COMPLETE"))
        total=3*(cost(copied)+(cost(legacy.backup) if legacy is not None else 0))
        def bounded(budget):
            return review_daily_backups(config,cp,scope,pin,now,budget=budget)
        full=VerificationBudget(total,90)
        assert bounded(full)==result and full.reserved==total
        short=VerificationBudget(total-1,90)
        reject(lambda:bounded(short),ValueError,"byte budget")
        assert short.exhausted and short.reserved<=total-1
        assert not any(r["source"]==nas_mount.SHARE for r in nas_mount.records())
        with exclusive_lock(lock):
            assert verify(copied,receipt["target"])==receipt
        assert invoke()==result
        from deployment_preflight import review_daily_with_policy
        policy={"schema":1,"configuration":cp,"inventory":pin,"operation":"daily-review",
                "max_bytes":total,"max_seconds":90}
        policy_pin=digest(policy)
        def reviewed(p=policy,pp=policy_pin,**kw):
            return review_daily_with_policy(config,cp,scope,pin,now,p,pp,**kw)
        bounded_result=reviewed()
        assert all(bounded_result[k]==v for k,v in result.items())
        assert bounded_result["verification_policy"]==policy_pin
        assert bounded_result["artifact_bytes_reserved"]==total
        assert not bounded_result["hard_timeout_verified"] and not bounded_result["policy_custody_established"]
        reject(lambda:reviewed(pp="0"*64),RuntimeError,"policy mismatch")
        reject(lambda:reviewed(advance=True),RuntimeError,"policy mismatch")
        for field,value in (("configuration","0"*64),("inventory","0"*64),
                            ("operation","advance-review"),("schema",True)):
            changed=dict(policy,**{field:value})
            reject(lambda:reviewed(changed,digest(changed)),RuntimeError,"policy mismatch")
        changed=dict(policy,max_bytes=total-1)
        reject(lambda:reviewed(changed,policy_pin),RuntimeError,"policy mismatch")
        reject(lambda:reviewed(changed,digest(changed)),ValueError,"byte budget")
        with exclusive_lock(lock):
            assert verify(copied,receipt["target"])==receipt
        assert not any(r["source"]==nas_mount.SHARE for r in nas_mount.records())
        print("PASS: Independently pinned daily review budget policy; wrong pin/scope/mode and exhaustion denied",flush=True)
        from deployment_preflight import DailyReviewWorker
        import json
        worker=DailyReviewWorker()
        parent_ns=os.readlink("/proc/self/ns/mnt")
        # Wrap only the real review to record its actual namespace. The
        # worker's real namespace creation, NAS and lock providers remain.
        from deployment_preflight import review_daily_with_policy as original_review
        evidence=review_root/"worker-namespace"
        def observed_review(*args,**kwargs):
            ns=os.readlink("/proc/self/ns/mnt")
            assert ns!=parent_ns and ns!=os.readlink("/proc/1/ns/mnt")
            evidence.write_text(ns) # synthetic fixture evidence only
            return original_review(*args,**kwargs)
        with patch("deployment_preflight.review_daily_with_policy",side_effect=observed_review):
            actual=worker.run(config,cp,scope,pin,now,policy,policy_pin)
        assert evidence.read_text()!=parent_ns
        assert os.readlink("/proc/self/ns/mnt")==parent_ns
        assert actual==json.loads(json.dumps(bounded_result))
        assert worker.pid is None and worker.exit_status==0
        reject(lambda:worker.run(config,cp,scope,pin,now,policy,policy_pin),
               RuntimeError,"already consumed")
        assert not any(r["source"]==nas_mount.SHARE for r in nas_mount.records())
        with exclusive_lock(lock):
            assert verify(copied,receipt["target"])==receipt
        print("PASS: Actual supervised read-only daily review with encrypted SMB, worker exit and lock release",flush=True)

        # Exercise the durable entry point using the actual worker and RO
        # SMB provider. Binding/epoch/installation remain synthetic.
        from deployment_preflight import review_daily_recorded
        from boot_evidence import private,intent
        import signal
        journal=review_root/"daily-review-attempts"
        journal.mkdir(mode=0o700)
        auth={"schema":1,"configuration":cp,"inventory":pin,"policy":policy_pin,
              "advance":False,"attempt":"a"*64,"root_identity":list(private(journal)),
              "previous":[]}
        def recorded(a):
            return review_daily_recorded(config,cp,scope,pin,now,policy,policy_pin,a,digest(a))
        completed=recorded(auth)
        assert all(completed[k]==v for k,v in actual.items())
        assert not completed["review_history_custody_established"]
        first=journal/("attempt-"+auth["attempt"])
        assert set(os.listdir(first))=={"attempted.json","completed.json"}
        final=intent(first/"completed.json")
        assert final["result"]==digest(actual) and digest(final)==completed["review_completion"]
        assert final["attempted"]==digest(intent(first/"attempted.json"))
        prior=[{"attempt":auth["attempt"],"completion":completed["review_completion"]}]
        reject(lambda:recorded(dict(auth,previous=prior)),RuntimeError,"already consumed")
        reject(lambda:recorded(dict(auth,attempt="b"*64)),RuntimeError,"Unresolved or unknown")
        if legacy is None:
            second=dict(auth,attempt="b"*64,previous=prior)
            # Crash at the exact result/receipt boundary: real worker has
            # completed and been reaped, but the controller never records
            # completion. No fabricated successful completion on restart.
            original_run=DailyReviewWorker.run
            def crash_after_worker(self,*args,**kwargs):
                observed=original_run(self,*args,**kwargs)
                assert observed==actual and self.pid is None and self.exit_status==0
                os.kill(os.getpid(),signal.SIGKILL)
                raise AssertionError("Controller survived SIGKILL")
            controller=os.fork()
            if controller==0:
                try:
                    with patch.object(DailyReviewWorker,"run",crash_after_worker):
                        recorded(second)
                    os._exit(2)
                except BaseException:
                    os._exit(3)
            deadline=time.monotonic()+100
            while True:
                got,status=os.waitpid(controller,os.WNOHANG)
                if got:
                    break
                if time.monotonic()>=deadline:
                    # Only this exact unreaped disposable fixture controller.
                    os.kill(controller,signal.SIGKILL)
                    os.waitpid(controller,0)
                    raise AssertionError("Recorded review crash fixture timed out")
                time.sleep(.02)
            assert os.WIFSIGNALED(status) and os.WTERMSIG(status)==signal.SIGKILL
            pending=journal/("attempt-"+second["attempt"])
            assert set(os.listdir(pending))=={"attempted.json"}
            with exclusive_lock(lock):
                assert verify(copied,receipt["target"])==receipt
            with patch.object(DailyReviewWorker,"run",side_effect=AssertionError("Unexpected replay")):
                reject(lambda:recorded(dict(second,attempt="c"*64)),RuntimeError,"Unresolved or unknown")
                reject(lambda:recorded(dict(second,attempt="c"*64,previous=prior+[
                    {"attempt":second["attempt"],"completion":"0"*64}])),RuntimeError,"Unresolved prior")
            assert set(os.listdir(pending))=={"attempted.json"}
            assert digest(intent(first/"completed.json"))==completed["review_completion"]
            print("PASS: Actual recorded SMB worker completion followed by controller SIGKILL before durable completion; restart denied even after lock release",flush=True)
        assert not any(r["source"]==nas_mount.SHARE for r in nas_mount.records())
        print("PASS: Actual durable recorded daily review with encrypted SMB and exact completion pin; replay refused",flush=True)


        print("PASS: Locked shared artifact budget across repeated daily, historical and RO SMB verification; exhaustion preserves evidence and releases lock",flush=True)
        if legacy is not None:
            baseline=dict(scope,expected=[])
            baseline_pin=digest(baseline)
            def advance():
                return review_daily_backups(config,cp,baseline,baseline_pin,now,advance=True)
            proposal=advance()
            assert proposal["candidate"]==scope and proposal["candidate_pin"]==pin
            assert proposal["previous_pin"]==baseline_pin and digest(baseline)==baseline_pin
            assert not proposal["custody_established"] and not proposal["advance_authorized"]
            assert proposal["nas_live_verified"] and proposal["historical_nas_verified"]==1
            for flag in ("capture_authorized","publication_authorized","deletion_authorized",
                         "replay_authorized","delivery_authorized","deployment_authorized","restore_authorized"):
                assert proposal[flag] is False
            reject(lambda:review_daily_backups(config,cp,scope,pin,now,advance=True),
                   RuntimeError,"exactly one append")
            with exclusive_lock(lock):
                reject(advance,BlockingIOError)
            # A different but self-consistent review pin cannot override the
            # exact independently pinned earlier-generation inventory.
            bad=dict(scope,historical=[])
            reject(lambda:review_daily_backups(config,cp,bad,digest(bad),now),
                   RuntimeError,"Historical NAS receipt inventory differs")
            preserved_old=review_root/"preserved-old"
            legacy_remote.rename(preserved_old)
            try:
                missing=invoke()
                assert missing["policy"]["decision"]=="CURRENT_PAIR_VERIFIED"
                assert missing["local_verified"]==missing["nas_verified"]==1
                assert missing["historical_nas_verified"]==0
                assert missing["historical_missing"]==(historical[0]["run_id"],)
                assert missing["review_required"]
                assert {e["code"] for e in missing["events"]}=={"HISTORICAL_NAS_COPY_MISSING"}
                reject(advance,RuntimeError,"complete historical and daily evidence")
                assert verify(preserved_old,historical[0]["target"])==historical[0]
            finally:
                preserved_old.rename(legacy_remote)
            # A damaged local historical artifact must stop the review before
            # it can classify the remote inventory as trusted.
            artifact=legacy.backup/"recovery.json"
            saved=artifact.read_bytes()
            artifact.write_bytes(b"fixture-corruption")
            try:
                reject(invoke,ValueError,"artifact mismatch")
            finally:
                artifact.write_bytes(saved)
            assert invoke()["historical_nas_verified"]==1
            print("PASS: Schema2 combined review with real legacy verification and encrypted RO NAS; missing historical alert despite current pair, pin and corruption denial",flush=True)
        for flag in ("capture_authorized","delivery_authorized","publication_authorized",
                     "restore_authorized","deployment_authorized","replay_authorized","deletion_authorized"):
            assert result[flag] is False
        with exclusive_lock(lock):
            reject(invoke,BlockingIOError)
        # Preserve the copied fixture bytes outside the journal, do not
        # delete or modify the independently retained native source.
        preserved=review_root/"preserved-copy"
        copied.rename(preserved)
        result=invoke()
        assert result["local_verified"]==0 and result["nas_verified"]==1
        assert result["missing_local"]==(receipt["run_id"],)
        assert result["review_required"]
        assert "EXPECTED_LOCAL_COPY_MISSING" in {e["code"] for e in result["events"]}
        if legacy is not None:
            reject(advance,RuntimeError,"complete historical and daily evidence")
            print("PASS: Locked inventory advancement candidate with actual local and historical SMB verification; duplicate/no-append, lock and missing-copy denial",flush=True)
        assert verify(preserved,receipt["target"])==receipt
        assert verify(local,receipt["target"])==receipt
        assert not any(r["source"]==nas_mount.SHARE for r in nas_mount.records())
    print("PASS: Combined daily evidence review with real local bytes/journal/flock and fresh encrypted RO NAS; missing local alert and lock contention denial; synthetic binding and history",flush=True)


def main():
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    for ns in ("mnt","net"):
        assert Path("/proc/self/ns/"+ns).readlink()!=Path("/proc/1/ns/"+ns).readlink()
    assert all(not any(x.startswith(("shared:","master:","propagate_from:"))
                       for x in r["propagation"]) for r in nas_mount.records())
    run("/usr/sbin/ip","link","set","lo","up")
    assert set(socket.if_nameindex())=={(1,"lo")}
    assert not run("/usr/sbin/ip","-4","route","show","default").strip()
    with tempfile.TemporaryDirectory(prefix="ccpc-smb-ci-") as tmp:
        root=Path(tmp)
        share=root/"share";share.mkdir(mode=0o700)
        (share/"daily").mkdir(mode=0o700)
        (share/"installation-anchors").mkdir(mode=0o700)
        for n in ("private","state","cache","lock","pid","rpc","mounts","sets"):
            (root/n).mkdir(mode=0o700)
        # Samba RPC runtime defaults may depend on service-created /run/samba.
        # The fixture deliberately blocks service startup; use private paths.
        (root/"rpc").chmod(0o755)
        config=root/"smb.conf"
        config.write_text(f"""[global]
server role = standalone server
workgroup = WORKGROUP
security = user
map to guest = Never
server min protocol = SMB3_11
server max protocol = SMB3_11
server smb encrypt = required
interfaces = 127.0.0.1
bind interfaces only = yes
smb ports = 445
disable netbios = yes
private dir = {root}/private
state directory = {root}/state
cache directory = {root}/cache
lock directory = {root}/lock
pid directory = {root}/pid
ncalrpc dir = {root}/rpc
netbios name = CCPCFIXTURE
passdb backend = tdbsam
log file = {root}/samba.log
logging = file
log level = 2
load printers = no
printing = bsd
printcap name = /dev/null
[fixture]
path = {share}
read only = no
valid users = root
admin users = root
""")
        run("/usr/bin/testparm","-s",str(config))
        password="disposable-ci-smb-fixture-only"
        run("/usr/bin/smbpasswd","-c",str(config),"-s","-a","root",
            stdin=(password+"\n"+password+"\n").encode())
        credentials=root/"credentials"
        credentials.write_text("username=root\npassword="+password+"\n")
        credentials.chmod(0o600)
        with (root/"server.log").open("wb") as log:
            daemon=subprocess.Popen(("/usr/sbin/smbd","--foreground","--no-process-group","--debug-stdout","-d","2",
                "--configfile="+str(config)),stdin=subprocess.PIPE,stdout=log,stderr=log,start_new_session=True)
            # smbd foreground monitors stdin for EOF as a parent-death signal.
            # Keep our write end open throughout the fixture, even in CI.
            assert daemon.stdin is not None and not daemon.stdin.closed
            try:
                end=time.monotonic()+10
                while True:
                    assert daemon.poll() is None,"Disposable Samba exited: "+str(daemon.returncode)
                    try:
                        with socket.create_connection(("127.0.0.1",445),timeout=.2):
                            break
                    except OSError:
                        assert time.monotonic()<end,"Disposable Samba readiness timeout"
                        time.sleep(.1)
                remote="//127.0.0.1/fixture"
                # The production adapter is unchanged. Override its fixed
                # constants/preflight only within this hosted test, after
                # independent namespace and loopback checks above.
                modes=[]
                adapter=nas_mount.NasMount()
                def preflight():
                    assert not any(r["source"]==remote for r in nas_mount.records())
                @contextmanager
                def mount(mode):
                    with adapter.mount(mode) as mounted:
                        modes.append((mode,adapter.identity))
                        assert mounted.stat().st_dev!=share.stat().st_dev
                        if mode=="ro":
                            try:
                                (mounted/"must-not-write").touch()
                            except OSError as e:
                                assert e.errno==errno.EROFS,str(e)
                            else:
                                raise AssertionError("Read-only SMB mount allowed write")
                        yield mounted
                    assert not any(r["source"]==remote for r in nas_mount.records())
                site=root/"sites"/"ccpcerp.local"
                for kind in ("public","private"):
                    folder=site/kind/"files";folder.mkdir(parents=True)
                    (folder/"proof.txt").write_text("synthetic "+kind)
                (site/"site_config.json").write_text('{"encryption_key":"fixture-only"}')
                (site.parent/"common_site_config.json").write_text("{}")
                target="a"*64
                with native_capture(root/"sets",site,target) as (cid,image,local,receipt), patch.object(nas_mount,"SHARE",remote),patch.object(nas_mount,"CREDENTIALS",credentials),patch.object(
                        nas_mount,"RUN",root/"mounts"),patch.object(nas_mount.NasMount,"preflight",staticmethod(preflight)):
                    from installation_history import NasAnchors,NasAnchorWorker,initialize,advance,encode
                    from sites_storage_review import review_digest,INSTALL_PHASES
                    from hold_resume import exclusive_lock
                    journal=root/"private"/"installation-journal"
                    lock=root/"private"/"installation.lock"
                    lock.touch(mode=0o600)
                    scope=dict(schema=1,journal=str(journal),lock=str(lock),
                               plan="a"*64,attempt="b"*64)
                    pin=review_digest(scope)
                    custody=NasAnchors(scope,pin)
                    latest=initialize(scope,pin)
                    with exclusive_lock(lock):
                        assert custody.acknowledge(latest)==latest
                        reject(lambda:custody.acknowledge(latest),RuntimeError,"already present")
                    parent_ns=Path("/proc/self/ns/mnt").readlink()
                    for phase in INSTALL_PHASES[1:5]:
                        latest=advance(scope,pin,latest,phase)
                        with exclusive_lock(lock) as fd:
                            worker=NasAnchorWorker(scope,pin,fd)
                            assert worker.acknowledge(latest)==latest
                            assert worker.read_latest()==latest
                            assert Path("/proc/self/ns/mnt").readlink()==parent_ns
                            assert not any(r["source"]==remote for r in nas_mount.records())
                    with exclusive_lock(lock) as fd:
                        worker=NasAnchorWorker(scope,pin,fd)
                        reject(lambda:worker.acknowledge(latest),RuntimeError,"NAS worker failed")
                        reject(worker.read_latest,RuntimeError,"Prior uncertain NAS worker")
                    print("PASS: Actual synchronous private namespace NAS worker; inherited lock, unchanged parent namespace, failure latch",flush=True)
                    remote_dir=share/"installation-anchors"/("install-"+pin)
                    assert (remote_dir/"005.json").read_bytes()==encode(latest)
                    from installation_history import restore_public,verify_public_history,public_path
                    remote_public=remote_dir.with_name(remote_dir.name+".public")
                    opened=[]
                    def held():
                        assert not opened
                    def open_route():
                        assert (remote_public/"001-attempted.json").read_bytes()==(
                            public_path(journal)/"001-attempted.json").read_bytes()
                        assert not (remote_public/"002-verified.json").exists()
                        opened.append(True)
                    def public():
                        assert opened==[True]
                    def failure_hold():
                        opened.clear()
                    auth=dict(schema=1,history=pin,latest=latest,attempt="c"*64,route="d"*64)
                    result=restore_public(scope,pin,auth,review_digest(auth),
                        nas_custody=True,verify_held=held,open_ingress=open_route,
                        verify_public=public,hold_on_failure=failure_hold)
                    final=result["anchor"]
                    assert final["seq"]==6
                    assert verify_public_history(scope,pin,final,nas_custody=True)==final
                    # This isolated fixture has an arbitrary historical plan pin;
                    # bind a separate exact plan/history for the real boot gate below.
                    from installation_history import BootInstallation,local_public_receipts
                    boot_plan=dict(sites=str(site.parent))
                    boot_scope=dict(scope,journal=str(journal.with_name("boot-installation")),
                                    plan=review_digest(boot_plan))
                    bp=review_digest(boot_scope)
                    ba=initialize(boot_scope,bp)
                    with exclusive_lock(lock) as fd:
                        NasAnchorWorker(boot_scope,bp,fd).acknowledge(ba)
                    for phase in INSTALL_PHASES[1:5]:
                        ba=advance(boot_scope,bp,ba,phase)
                        with exclusive_lock(lock) as fd:
                            NasAnchorWorker(boot_scope,bp,fd).acknowledge(ba)
                    boot_auth=dict(schema=1,history=bp,latest=ba,attempt="e"*64,route="f"*64)
                    boot_final=restore_public(boot_scope,bp,boot_auth,review_digest(boot_auth),
                        nas_custody=True,verify_held=lambda:None,open_ingress=lambda:None,
                        verify_public=lambda:None,hold_on_failure=lambda:None)["anchor"]
                    boot_j=Path(boot_scope["journal"])
                    storage=dict(sites=str(site.parent))
                    installed=dict(schema=1,history=boot_scope,history_pin=bp,plan=boot_plan,
                        storage=review_digest(storage),anchor=boot_final,
                        completion=review_digest(local_public_receipts(boot_j,bp,"complete")))
                    boot_gate=BootInstallation(installed,review_digest(installed),storage,review_digest(storage))
                    with exclusive_lock(lock) as fd:
                        assert boot_gate.remote(fd)==boot_gate.local()
                    boot_remote=share/"installation-anchors"/("install-"+bp+".public")
                    (boot_remote/"002-verified.json").write_bytes(b"{}")
                    with exclusive_lock(lock) as fd:
                        reject(lambda:boot_gate.remote(fd),RuntimeError,"NAS worker failed")
                    assert boot_gate.local()["scope"]==bp
                    print("PASS: Actual encrypted NAS completed installation boot prerequisite, remote corruption denies next boot",flush=True)
                    assert (remote_public/"002-verified.json").read_bytes()==(
                        public_path(journal)/"002-verified.json").read_bytes()
                    assert (remote_dir/"006.json").read_bytes()==encode(final)
                    reject(lambda:restore_public(scope,pin,auth,review_digest(auth),
                        nas_custody=True,verify_held=held,open_ingress=open_route,
                        verify_public=public,hold_on_failure=failure_hold),
                        RuntimeError,"Prior public attempt")
                    # NAS completion corruption is rejected even when all local
                    # and remote phase6 anchors remain unchanged.
                    (remote_public/"002-verified.json").write_bytes(b"{}")
                    reject(lambda:verify_public_history(scope,pin,final,nas_custody=True),
                           RuntimeError,"NAS worker failed")
                    assert (journal/"006.json").is_file()
                    assert (public_path(journal)/"002-verified.json").is_file()
                    print("PASS: Actual encrypted SMB public attempt before open, completion readback, corrupt remote completion denies admission",flush=True)
                    from test_sites_migration_actual import exercise as integrated_migration
                    integrated_migration(None,first_write="success",nas_root=share/"installation-anchors")
                    assert Path("/proc/self/ns/mnt").readlink()==parent_ns
                    assert not any(r["source"]==remote for r in nas_mount.records())
                    assert not list((share/"daily").iterdir())
                    # Exact remote corruption/partial evidence denies readback
                    # and subsequent append; preserve all actual journal files.
                    (remote_dir/"005.json").write_bytes(b"{}")
                    with exclusive_lock(lock):
                        reject(custody.read_latest,RuntimeError,"Invalid remote anchor")
                    assert (journal/"005.json").is_file()
                    print("PASS: Actual encrypted NAS installation anchors, independent RO readback, duplicate and corrupted anchor denial",flush=True)
                    assert publish(local,receipt,mount,adapter.assert_mount)==receipt
                    assert [m for m,_ in modes]==["rw","ro"]
                    assert verify(share/"daily"/local.name,target)==receipt
                    assert modes[0][1][3]=="rw" and modes[1][1][3]=="ro"
                    # Fresh inventory is read-only, matched to expected receipts.
                    missing=dict(receipt,run_id="e"*32)
                    assert missing["run_id"]!=receipt["run_id"]
                    result=review_nas_inventory(target,[receipt,missing],local.parent,mount,adapter.assert_mount)
                    assert result["nas"]==(receipt,) and result["missing"]==(missing["run_id"],)
                    assert result["nas_live_verified"] and not result["publication_authorized"]
                    assert not result["deletion_authorized"] and not result["replay_authorized"]
                    assert modes[-1][0]=="ro" and not any(r["source"]==remote for r in nas_mount.records())
                    reject(lambda:review_nas_inventory(target,[],local.parent,mount,adapter.assert_mount),
                           RuntimeError,"Unexpected NAS inventory")
                    reject(lambda:review_nas_inventory(target,[receipt,receipt],local.parent,mount,adapter.assert_mount),
                           RuntimeError,"duplicate expected NAS receipt")
                    assert verify(share/"daily"/local.name,target)==receipt
                    print("PASS: Actual fresh encrypted RO NAS inventory, missing/unknown/duplicate receipt handling",flush=True)
                    from backup_set import VerificationBudget,FILES
                    cost=sum((local/n).stat().st_size for n in FILES)+2*sum(
                        (local/n).stat().st_size for n in ("manifest.json","COMPLETE"))
                    budget=VerificationBudget(2*cost,90)
                    assert verify(local,target,budget=budget)==receipt
                    assert review_nas_inventory(target,[receipt],local.parent,mount,adapter.assert_mount,
                                                budget=budget)["nas"]==(receipt,)
                    assert budget.reserved==2*cost
                    reject(lambda:review_nas_inventory(target,[receipt],local.parent,mount,adapter.assert_mount,
                                budget=VerificationBudget(cost-1,90)),ValueError,"byte budget")
                    assert not any(r["source"]==remote for r in nas_mount.records())
                    assert verify(local,target)==verify(share/"daily"/local.name,target)==receipt
                    print("PASS: Actual local and encrypted RO NAS shared verification byte budget; exhaustion unmounts and preserves copies",flush=True)

                    # Explicitly pinned preserved entries are inspected separately;
                    # ordinary backup inventory still denies them.
                    import hashlib
                    from boot_identity import digest
                    from publish_nas import review_preserved_entries
                    partial_name=".partial-"+"f"*32
                    partial_dir=share/"daily"/partial_name
                    partial_dir.mkdir()
                    payload=b"synthetic interrupted bytes"
                    (partial_dir/"database.sql.gz").write_bytes(payload)
                    (partial_dir/"COMPLETE").write_bytes(b"")
                    scope={"schema":1,"target":target,"complete":[receipt["run_id"]],
                           "preserved":{partial_name:{"kind":"partial","members":{
                               "database.sql.gz":{"bytes":len(payload),"sha256":hashlib.sha256(payload).hexdigest()},
                               "COMPLETE":{"bytes":0,"sha256":hashlib.sha256(b"").hexdigest()}}}},
                           "byte_budget":len(payload)}
                    pin=digest(scope)
                    def reconcile():
                        return review_preserved_entries(scope,pin,local.parent,mount,adapter.assert_mount)
                    observed=reconcile()
                    assert observed["bytes_verified"]==len(payload) and observed["preserved_count"]==1
                    assert not any(observed[k] for k in ("complete_backups_verified","inventory_admission_authorized",
                               "publication_authorized","deletion_authorized","replay_authorized"))
                    reject(lambda:review_nas_inventory(target,[receipt],local.parent,mount,adapter.assert_mount),
                           RuntimeError,"Unexpected NAS inventory")
                    reject(lambda:review_preserved_entries(scope,"0"*64,local.parent,mount,adapter.assert_mount),
                           RuntimeError,"scope mismatch")
                    limited=dict(scope,byte_budget=len(payload)-1)
                    reject(lambda:review_preserved_entries(limited,digest(limited),local.parent,mount,adapter.assert_mount),
                           RuntimeError,"byte budget")
                    (partial_dir/"database.sql.gz").write_bytes(b"x"*len(payload))
                    reject(reconcile,RuntimeError,"bytes changed or mismatch")
                    (partial_dir/"database.sql.gz").write_bytes(payload)
                    unknown=partial_dir/"unexpected"
                    unknown.write_bytes(b"fixture")
                    reject(reconcile,RuntimeError,"directory mismatch")
                    unknown.unlink() # disposable fixture only
                    assert reconcile()==observed
                    assert (partial_dir/"database.sql.gz").read_bytes()==payload
                    assert modes[-1][0]=="ro" and not any(r["source"]==remote for r in nas_mount.records())
                    partial_dir.rename(root/"preserved-partial-fixture")
                    assert verify(share/"daily"/local.name,target)==receipt
                    print("PASS: Actual encrypted RO preserved partial reconciliation; pin, budget, tamper and inventory denial; no admission",flush=True)
                    exercise_combined_review(root,local,receipt)
                    # An independently pinned earlier-generation backup is
                    # verified separately and never counted as today's pair.
                    from test_legacy_history import LegacyTests
                    from legacy_history import verify_inventory
                    import shutil
                    old=LegacyTests("test_complete_history")
                    old.setUp()
                    try:
                        historical=verify_inventory(old.scope,old.pin,include_receipts=True)["receipts"]
                        old_receipt=historical[0]
                        old_remote=share/"daily"/old_receipt["run_id"]
                        assert not old_remote.exists()
                        shutil.copytree(old.backup,old_remote)
                        exercise_combined_review(root,local,receipt,legacy=old,legacy_remote=old_remote)
                        mixed=review_nas_inventory(target,[receipt],local.parent,mount,adapter.assert_mount,
                                                   historical=historical)
                        assert mixed["nas"]==(receipt,) and mixed["historical_nas"]==historical
                        assert not mixed["missing"] and not mixed["historical_missing"]
                        reject(lambda:review_nas_inventory(target,[receipt],local.parent,mount,adapter.assert_mount),
                               RuntimeError,"Unexpected NAS inventory")
                        reject(lambda:review_nas_inventory(target,[receipt],local.parent,mount,adapter.assert_mount,
                                    historical=(receipt,)),RuntimeError,"duplicate expected NAS receipt")
                        preserved=root/"preserved-historical"
                        old_remote.rename(preserved)
                        missing_old=review_nas_inventory(target,[receipt],local.parent,mount,adapter.assert_mount,
                                                         historical=historical)
                        assert missing_old["nas"]==(receipt,) and not missing_old["historical_nas"]
                        assert missing_old["historical_missing"]==(old_receipt["run_id"],)
                        assert verify(preserved,old.scope["target"])==old_receipt
                    finally:
                        old.doCleanups()
                    print("PASS: Actual encrypted mixed-generation NAS inventory; historical separation, duplicate/unknown denial and missing historical evidence",flush=True)
                    reject(lambda:publish(local,receipt,mount,adapter.assert_mount),RuntimeError,"already present")
                    assert verify(share/"daily"/local.name,target)==receipt
                    # Corrupt only the isolated remote fixture and restore exact bytes
                    # before the independent native restore exercise below.
                    remote_artifact=share/"daily"/local.name/"recovery.json"
                    saved=remote_artifact.read_bytes()
                    remote_artifact.write_bytes(b"fixture-corrupt")
                    reject(lambda:review_nas_inventory(target,[receipt],local.parent,mount,adapter.assert_mount),
                           ValueError,"artifact mismatch")
                    assert verify(local,target)==receipt
                    remote_artifact.write_bytes(saved)
                    assert verify(share/"daily"/local.name,target)==receipt
                    print("PASS: Fresh NAS inventory rejects corrupt remote artifact",flush=True)
                    # Atomic no-replace semantics, independently from the
                    # normal publication precheck. A destination collision
                    # must never replace an existing directory.
                    from publish_nas import rename_noreplace
                    with mount("rw") as mounted:
                        src=mounted/"fixture-source";dst=mounted/"fixture-dest"
                        src.mkdir();dst.mkdir()
                        (src/"source").write_bytes(b"new")
                        (dst/"keep").write_bytes(b"old")
                        reject(lambda:rename_noreplace(src,dst),OSError)
                        assert (dst/"keep").read_bytes()==b"old" and (src/"source").read_bytes()==b"new"
                    retrieved=root/"retrieved"
                    retrieve(mount,adapter.assert_mount,receipt,retrieved)
                    assert modes[-1][0]=="ro" and not any(r["source"]==remote for r in nas_mount.records())
                    restore(cid,image,retrieved,receipt,root/"restored")
                    assert verify(local,target)==receipt
                    assert verify(share/"daily"/local.name,target)==receipt
                    print("PASS: Actual native SQL and attachments restored from separately retrieved encrypted SMB read-only copy",flush=True)
                    from test_smb_interruption_actual import exercise as interrupt_publication
                    interrupt_publication(root,site,target,remote,share/"daily",adapter,mount)
                    # Test corrupted remote content only after successful restore.
                    # The synthetic server-side file is deliberately changed;
                    # the good local and retrieved copies must remain intact.
                    (share/"daily"/local.name/"database.sql.gz").write_bytes(b"fixture-corrupt")
                    reject(lambda:retrieve(mount,adapter.assert_mount,receipt,root/"rejected"),ValueError,"artifact mismatch")
                    assert not list((root/"rejected").iterdir())
                    assert verify(local,target)==verify(retrieved,target)==receipt
                    print("PASS: Corrupted remote backup rejected before retrieval/import; verified independent copies preserved",flush=True)
                    print("PASS: Actual encrypted SMB3.1.1 RW publication, atomic collision refusal, separate RO remount/readback, preserved local and remote bytes",flush=True)
            except BaseException:
                print("Disposable Samba exit status:",daemon.poll(),flush=True)
                for name in ("server.log","samba.log"):
                    path=root/name
                    if path.is_file():
                        print("Disposable Samba "+name+":",path.read_text(errors="replace")[-6000:],flush=True)
                # Never print credentials or general host logs. Only exact
                # synthetic fixture mount options and kernel mount result.
                print("Fixture CIFS mounts:",[r for r in nas_mount.records() if r["source"]=="//127.0.0.1/fixture"],flush=True)
                raise
            finally:
                if daemon.poll() is None:
                    import signal
                    os.killpg(daemon.pid,signal.SIGTERM)
                    daemon.wait(timeout=10)
                daemon.stdin.close()

if __name__=="__main__": main()
