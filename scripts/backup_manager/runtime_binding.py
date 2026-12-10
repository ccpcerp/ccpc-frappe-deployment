"""Durable review-only boot and backup binding. No live entrypoint.

The caller supplies a reviewed exact-target inspector and independent
storage/route/barrier/legacy-history/health gates. All binding methods are
called under the existing shared maintenance lock by the coordinators.
No automatic enrollment replacement or data-epoch reauthorization.
"""
import os
import re
from pathlib import Path
from boot_evidence import BOOT_ID, kernel_boot_id, private, intent, daily_inventory
from boot_history import read_markers, classify, BOOT, ADOPT
from boot_identity import digest, profiles, verify_permanent, data_epoch, verify_epoch
from capture_local import encode, syncdir
from recurring_capture import write_private
from hold_resume import validate_ids, DATA, exclusive_lock, journal_guard
from boot_topology import validate_runtime_scope, verify_scope_topology
from storage_identity import StorageGuard
from runtime_inspector import DaemonInspector, validate_daemon_scope
from frontend_health import FrontendHealth, validate as validate_health
from public_route import PublicRoute, verify_frontend_binding
from legacy_history import validate_scope as validate_legacy_scope, verify_inventory as verify_legacy_inventory
from maintenance_admission import check_worker, worker_alive, worker_receipt, permit

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def hex_digest(x):
    return isinstance(x,str) and re.fullmatch("[0-9a-f]{64}",x) is not None

def make_enrollment(ids,objects,running,scope_digest):
    """Candidate record only; scope digest pins separately reviewed host,
    storage, route and network enrollment evidence. No trust in discovery."""
    need(hex_digest(scope_digest),"Invalid scope digest")
    return {"schema":1,"ids":dict(ids),"profiles":profiles(ids,objects,running),
            "scope":scope_digest}

def validate_enrollment(record,pinned):
    need(type(record) is dict and set(record)=={"schema","ids","profiles","scope"}
         and type(record["schema"]) is int and record["schema"]==1,
         "Invalid permanent enrollment")
    validate_ids(record["ids"])
    need(set(record["profiles"])==set(record["ids"])
         and all(hex_digest(x) for x in record["profiles"].values())
         and hex_digest(record["scope"]) and hex_digest(pinned)
         and digest(record)==pinned,"Enrollment pin mismatch")
    return record

def enroll(root,lock,record,pinned,approval):
    """Exclusive initial receipt, never replace; no production caller yet."""
    need(approval=="ENROLL-REVIEWED-PERMANENT-IDENTITY","Explicit enrollment approval required")
    validate_enrollment(record,pinned)
    root=Path(root)
    with exclusive_lock(lock):
        private(root)
        private(root/"boots")
        private(root/"daily")
        need(not list((root/"boots").iterdir()) and not list((root/"daily").iterdir()),
             "Existing history requires reviewed migration")
        write_private(root/"enrollment.json",encode(record))
        syncdir(root)

class RuntimeScope:
    """Composition of separately reviewed storage and Docker scope.
    Topology is checked on every binding snapshot, including maintenance.
    StorageGuard requires RW, so is used only for cold boot, not RO capture.
    Callers authenticate the inspector, daemon roles and legacy/route gates.
    """
    def __init__(self, scope, pinned, storage_guard, inspect_topology, *, legacy_scope=None, frontend_health=None, public_route=None, installation=None):
        validate_runtime_scope(scope,pinned,scope["ids"])
        need(isinstance(storage_guard,StorageGuard) and storage_guard.pinned==scope["storage"],
             "Storage scope not bound to runtime")
        self.scope=scope
        self.pinned=pinned
        self.storage_guard=storage_guard
        self.inspect_topology=inspect_topology
        self.legacy_scope=legacy_scope
        self.frontend_health=frontend_health
        self.public_route=public_route
        self.installation=installation
        self.check_installation_pin()
        self.check_legacy_pin()
        self.check_daemon_pin()
        self.check_health_pin()
        self.check_public_pin()

    def check_installation_pin(self):
        from installation_history import BootInstallation
        if self.scope["schema"]==6:
            i=self.installation
            need(type(i) is BootInstallation and i.pin==self.scope["installation"]
                 and digest(i.scope)==i.pin and i.storage_pin==self.scope["storage"]
                 and digest(i.storage)==i.storage_pin,
                 "Enrolled installation history provider required")
        else:
            need(self.installation is None,"Installation history must be pinned")

    def check_public_pin(self):
        if self.scope["schema"]>=5:
            p=self.public_route
            need(type(p) is PublicRoute and p.pinned==self.scope["public_route"],
                 "Enrolled public route verifier required")
            self.check_health_pin()
            verify_frontend_binding(p.scope,p.pinned,self.frontend_health.scope,
                                    self.frontend_health.pinned)
            # The public/private Host mapping still requires independent
            # review of the actual Caddy route; destination is now exact.
        else:
            need(self.public_route is None,"Public route must be pinned")

    def check_public_config(self):
        self.check_public_pin()
        if self.scope["schema"]>=5:
            self.public_route.configuration()

    def check_public_https(self):
        self.check_public_pin()
        if self.scope["schema"]>=5:
            need(self.public_route.public_verified() is True,"Public HTTPS denied")

    def check_health_pin(self):
        if self.scope["schema"]>=4:
            h=self.frontend_health
            need(type(h) is FrontendHealth and h.pinned==self.scope["health"],
                 "Enrolled frontend health verifier required")
            validate_health(h.scope,h.pinned)
            need(h.scope["frontend"]==self.scope["ids"]["frontend"]
                 and h.scope["network"]==self.scope["network_name"],"Health scope target mismatch")
        else:
            need(self.frontend_health is None,"Frontend health must be pinned")

    def check_frontend_health(self,ids):
        self.check_health_pin()
        if self.scope["schema"]>=4:
            need(self.frontend_health(ids) is True,"Frontend health denied")

    def check_daemon_pin(self):
        if self.scope["schema"]>=3:
            inspector=self.storage_guard.inspect_identities
            need(type(inspector) is DaemonInspector and inspector.pinned==self.scope["daemons"],
                 "Enrolled daemon inspector required")
            validate_daemon_scope(inspector.scope,inspector.pinned,
                                  self.storage_guard.scope["daemon_roles"])
            need(inspector.roles==tuple(self.storage_guard.scope["daemon_roles"]),
                 "Daemon role order changed")

    def daemon_epoch(self):
        self.check_daemon_pin()
        need(self.scope["schema"]>=3,"Daemon epoch requires schema 3")
        identities=self.storage_guard.inspect_identities()
        return {role:list(value) for role,value in identities.items()}

    def check_legacy_pin(self):
        if self.scope["schema"]>=2:
            validate_legacy_scope(self.legacy_scope,self.scope["legacy"])
        else:
            need(self.legacy_scope is None,"Legacy evidence must be pinned")

    def check_history(self,record):
        self.check_record(record)
        if self.scope["schema"]>=2:
            return verify_legacy_inventory(self.legacy_scope,self.scope["legacy"])
        # Schema 1 remains historical review compatibility, never live authority.
        return None

    def check_record(self,record):
        validate_runtime_scope(self.scope,self.pinned,record["ids"])
        need(record["scope"]==self.pinned and self.storage_guard.pinned==self.scope["storage"],
             "Runtime scope not bound to permanent enrollment")
        self.check_installation_pin()
        self.check_legacy_pin()
        self.check_daemon_pin()
        self.check_health_pin()
        self.check_public_pin()

    def check_topology(self,record,objects,running):
        self.check_record(record)
        network,volumes=self.inspect_topology(self.scope["network_name"],
                                              self.scope["volume_mounts"])
        verify_scope_topology(self.scope,self.pinned,record["ids"],objects,running,network,volumes)

    def check_boot_storage(self):
        validate_runtime_scope(self.scope,self.pinned,self.scope["ids"])
        need(self.storage_guard.pinned==self.scope["storage"],"Storage pin changed")
        self.check_daemon_pin()
        return self.storage_guard()


class MigrationAppStartup:
    """Ordered startup callback for installation_history.first_write.

    Exact independently pinned six-service profiles, topology, storage target
    and live data epoch. Use only after durable phase5 acknowledgment under
    the existing maintenance lock. Caller supplies actual continuous held
    ingress/writer evidence, concrete storage verification and readiness,
    and external failure supervision. No public open or replay. The fixed
    start callback must execute only the supplied exact same-ID command.
    """
    def __init__(self,scope,pin,*,verify_storage,verify_held,start,ready,
                 inspect=None,inspect_network=None):
        from hold_resume import APPS
        from boot_topology import name_ok
        from runtime_inspector import inspect_containers,inspect_topology
        need(type(scope) is dict and set(scope)==
             {"schema","ids","profiles","topology","network","mounts","sites",
              "device","protected","destination","data_epoch"}
             and type(scope["schema"]) is int and scope["schema"]==1
             and hex_digest(pin) and digest(scope)==pin,"Startup scope pin mismatch")
        validate_ids(scope["ids"])
        need(set(scope["profiles"])==set(scope["ids"])
             and all(hex_digest(v) for v in scope["profiles"].values())
             and hex_digest(scope["topology"]) and name_ok(scope["network"])
             and type(scope["mounts"]) is dict and set(scope["mounts"])==set(scope["ids"])
             and all(type(m) is dict for m in scope["mounts"].values())
             and all(isinstance(scope[k],str) and re.fullmatch(r"[0-9]+:[0-9]+",scope[k])
                     for k in ("device","protected")) and scope["device"]!=scope["protected"]
             and all(isinstance(scope[k],str) and Path(scope[k]).is_absolute()
                     and str(Path(scope[k]))==scope[k] and ".." not in Path(scope[k]).parts
                     and scope[k]!="/" for k in ("sites","destination")),
             "Invalid migrated startup scope")
        dest=scope["destination"]
        names=[scope["mounts"][n].get(dest) for n in APPS]
        need(all(name_ok(n) for n in names) and len(set(names))==1
             and all(names[0] not in scope["mounts"][n].values() for n in DATA),
             "Wrong enrolled application sites volume")
        need(all(callable(f) for f in (verify_storage,verify_held,start,ready)),
             "Missing startup evidence provider")
        self.scope,self.pin=scope,pin
        self.verify_storage,self.verify_held=verify_storage,verify_held
        self.start,self.ready=start,ready
        self.inspect=inspect if inspect is not None else inspect_containers
        self.inspect_network=inspect_network if inspect_network is not None else inspect_topology
        self.app_epochs={}
        self.consumed=False

    def check(self,started):
        from hold_resume import APPS
        from boot_topology import verify
        from storage_identity import process_identity,verify_container_sites
        s=self.scope
        need(digest(s)==self.pin and started==APPS[:len(started)],
             "Startup scope or running prefix changed")
        need(self.verify_storage() is None and self.verify_held(started) is None,
             "Invalid held startup evidence")
        def snapshot():
            objects=self.inspect(s["ids"])
            running={n:o["State"]["Running"] for n,o in objects.items()}
            need(set(running)==set(s["ids"]) and all(type(v) is bool for v in running.values())
                 and {n for n,v in running.items() if v}==set(DATA+started),
                 "Unexpected migrated startup state")
            verify_epoch(s["data_epoch"],s["ids"],s["profiles"],objects,running,kernel_boot_id())
            net,volumes=self.inspect_network(s["network"],s["mounts"])
            verify(s["topology"],s["ids"],objects,running,net,volumes,s["network"],s["mounts"])
            name=s["mounts"][APPS[0]][s["destination"]]
            need(volumes[name]["Mountpoint"]==s["sites"],"Wrong migrated sites volume source")
            identities={}
            for n in started:
                state=objects[n]["State"]
                pid=state["Pid"]
                need(type(pid) is int and pid>1 and isinstance(state["StartedAt"],str)
                     and not state["StartedAt"].startswith("0001-"),"Invalid application process")
                identities[n]=(process_identity(pid),state["StartedAt"])
            if started:
                verify_container_sites(s["sites"],s["device"],s["protected"],s["destination"],
                                       tuple(identities[n][0] for n in started))
            return identities
        first=snapshot()
        need(snapshot()==first,"Migrated application process evidence changed")
        need(all(first.get(n)==v for n,v in self.app_epochs.items()),
             "Previously started application changed")
        self.app_epochs.update(first)
        need(self.verify_storage() is None and self.verify_held(started) is None,
             "Held startup evidence lost")

    def pre_start(self):
        need(not self.consumed,"Migrated startup already consumed")
        self.check(())

    def start_apps(self,*,checkpoint):
        from hold_resume import APPS,start_plan
        need(not self.consumed,"Migrated startup already consumed")
        need(callable(checkpoint),"Missing first-write checkpoint verifier")
        self.consumed=True
        started=()
        for n in APPS:
            need(checkpoint() is None,"First-write checkpoint denied")
            self.check(started)
            need(checkpoint() is None,"First-write checkpoint denied")
            need(self.start(start_plan(self.scope["ids"],n),self.scope["ids"][n]) is None,
                 "Invalid application start result")
            started+=(n,)
            self.check(started)
            need(self.ready(n,self.scope["ids"][n]) is None,"Application readiness denied")
            self.check(started)

    def verify_started(self):
        from hold_resume import APPS
        need(self.consumed,"Migrated startup not attempted")
        self.check(APPS)


class Binding:
    def __init__(self,root,lock,pinned,inspect,*,runtime_scope=None):
        self.root=Path(root)
        self.lock=Path(lock)
        self.pinned=pinned
        self.inspect=inspect
        need(runtime_scope is None or isinstance(runtime_scope,RuntimeScope),"Invalid runtime scope provider")
        self.runtime_scope=runtime_scope
        self.installation=None if runtime_scope is None else runtime_scope.installation
        if self.installation is not None:
            need(self.installation.lock==self.lock,"Installation maintenance lock mismatch")
        self.installation_checked=None
        self.active=None
        self.start_epochs={}
        self.start_daemons=None

    def record(self):
        private(self.root)
        private(self.root/"boots")
        private(self.root/"daily")
        record=validate_enrollment(intent(self.root/"enrollment.json"),self.pinned)
        if self.runtime_scope is not None:
            self.runtime_scope.check_record(record)
        return record

    def boot_intent(self,record,boot):
        result={"schema":1,"enrollment":self.pinned,"boot_id":boot,"ids":record["ids"]}
        if self.installation is not None:
            self.runtime_scope.check_installation_pin()
            result.update(schema=2,installation=self.installation.pin,
                          completion=self.installation.scope["completion"])
        return result

    def epoch_shape(self,epoch,record,boot):
        need(type(epoch) is dict and set(epoch)=={"schema","boot_id","permanent","data"}
             and type(epoch["schema"]) is int and epoch["schema"]==1
             and epoch["boot_id"]==boot and epoch["permanent"]==digest(record["profiles"])
             and set(epoch["data"])==set(DATA),"Invalid historical epoch")
        for n,item in epoch["data"].items():
            need(type(item) is dict and set(item)=={"id","started_at","pid"}
                 and item["id"]==record["ids"][n] and type(item["pid"]) is int and item["pid"]>1
                 and isinstance(item["started_at"],str)
                 and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z",item["started_at"])
                 and not item["started_at"].startswith("0001-"),"Invalid data epoch receipt")

    def history(self,record,*,pending_boot=None):
        # Same parent-inode guard used by Journal.mark. Do not hold this
        # across Docker, route, or storage commands; history is local reads.
        with journal_guard(self.root/"boots",write=False):
            return self._history(record,pending_boot=pending_boot)

    def _history(self,record,*,pending_boot=None):
        need(pending_boot is None or (pending_boot==kernel_boot_id() and self.runtime_scope is not None
             and self.runtime_scope.scope["schema"]>=2),"Wrong or unscoped pending boot")
        root=self.root/"boots"
        identity=private(root)
        names=sorted(os.listdir(root))
        need(len(names)<=10000,"Boot history bound exceeded")
        epochs={}
        adopted=0
        for name in names:
            need(name.startswith("boot-") and re.fullmatch(BOOT_ID,name[5:]),"Unknown boot entry")
            boot=name[5:]
            p=root/name
            ident=private(p)
            expected=self.boot_intent(record,boot)
            need(intent(p/"intent.json")==expected,"Boot intent mismatch")
            phases=read_markers(p,"boot")
            adopted_path=os.path.lexists(p/"adoption.json")
            terminal=ADOPT if adopted_path else BOOT
            need(phases==terminal or (boot==pending_boot and phases==terminal[:-1]),
                 "Unresolved boot attempt; no replay")
            if adopted_path:
                adopted+=1
                need(adopted==1 and self.installation is not None,
                     "Unexpected migration adoption receipt")
            epoch=intent(p/"runtime-epoch.json")
            self.epoch_shape(epoch,record,boot)
            if self.runtime_scope is not None and self.runtime_scope.scope["schema"]>=2:
                worker=intent(p/"admission-worker.json")
                check_worker(worker,digest(epoch))
                need(worker["boot_id"]==boot,"Boot worker identity mismatch")
                need(phases==terminal or worker_alive(worker),"Pending boot worker exited")
                need(intent(p/"admission-worker.json")==worker,"Boot worker receipt changed")
            if self.runtime_scope is not None and self.runtime_scope.scope["schema"]>=3:
                receipt=intent(p/"daemon-epoch.json")
                need(type(receipt) is dict and set(receipt)==set(self.runtime_scope.storage_guard.scope["daemon_roles"])
                     and all(type(v) is list and len(v)==4 and all(type(x) is int and x>0 for x in v)
                             for v in receipt.values()),"Invalid historical daemon epoch")
            if adopted_path:
                adoption=intent(p/"adoption.json")
                need(type(adoption) is dict and set(adoption)=={"authorization","pin"},
                     "Invalid adoption receipt")
                self.validate_adoption(adoption["authorization"],adoption["pin"],record,boot)
                need(adoption["authorization"]["epoch"]==epoch
                     and adoption["authorization"]["daemons"]==receipt
                     and intent(p/"adoption.json")==adoption,"Adoption epoch mismatch")
            need(private(p)==ident and read_markers(p,"boot")==phases
                 and intent(p/"intent.json")==expected and intent(p/"runtime-epoch.json")==epoch,
                 "Boot history changed")
            epochs[boot]=epoch
        need(private(root)==identity and sorted(os.listdir(root))==names,"Boot inventory changed")
        return epochs

    def validate_adoption(self,auth,pin,record,boot):
        from hold_resume import APPS
        need(self.installation is not None and self.runtime_scope.scope["schema"]==6
             and type(auth) is dict and set(auth)=={"schema","enrollment","installation",
                  "boot","epoch","daemons","apps","attempt"}
             and type(auth["schema"]) is int and auth["schema"]==1
             and hex_digest(pin) and digest(auth)==pin and hex_digest(auth["attempt"])
             and auth["enrollment"]==self.pinned and auth["installation"]==self.installation.pin
             and auth["boot"]==boot,"Adoption authorization mismatch")
        self.epoch_shape(auth["epoch"],record,boot)
        need(type(auth["daemons"]) is dict and set(auth["daemons"])==
             set(self.runtime_scope.storage_guard.scope["daemon_roles"])
             and all(type(v) is list and len(v)==4 and all(type(x) is int and x>0 for x in v)
                     for v in auth["daemons"].values()),"Invalid adoption daemon epoch")
        need(type(auth["apps"]) is dict and set(auth["apps"])==set(APPS)
             and all(type(v) is dict and set(v)=={"id","pid","started_at"}
                     and v["id"]==record["ids"][n] and type(v["pid"]) is int and v["pid"]>1
                     and isinstance(v["started_at"],str)
                     and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z",v["started_at"])
                     and not v["started_at"].startswith("0001-")
                     for n,v in auth["apps"].items()),"Invalid adoption app epoch")

    def adopt_current(self,authorization,pin,*,verify_migration_supervisor,
                      handoff_supervisor,verify_runtime_supervisor,hold_on_failure):
        """One-time current-boot adoption AFTER completed initial migration.

        Existing independently enforced migration supervision MUST remain
        active until the runtime supervisor has accepted the pending receipt.
        No app start, proxy open, restart or simulated cold-start markers.
        Callbacks establish real supervision/route and barrier evidence;
        no live supervisor handoff adapter or production permission here.
        """
        from hold_resume import APPS,Journal,transition_guard
        from installation_history import assert_inherited_lock
        need(all(callable(f) for f in (verify_migration_supervisor,handoff_supervisor,
             verify_runtime_supervisor,hold_on_failure)),"Missing adoption supervision")
        with exclusive_lock(self.lock) as fd:
            record=self.record()
            boot=kernel_boot_id()
            self.validate_adoption(authorization,pin,record,boot)
            need(not list((self.root/"boots").iterdir())
                 and not list((self.root/"daily").iterdir()),
                 "Existing runtime history; adoption denied")
            self.runtime_scope.check_history(record)
            def guard(supervisor):
                assert_inherited_lock(self.lock,fd)
                self.validate_adoption(authorization,pin,record,boot)
                need(kernel_boot_id()==boot and self.record()==record,
                     "Adoption target changed")
                self.installation.local()
                objects,running=self.snapshot(record)
                need(all(running.values()),"Adoption requires existing running services")
                verify_epoch(authorization["epoch"],record["ids"],record["profiles"],
                             objects,running,boot)
                apps={n:dict(id=record["ids"][n],pid=objects[n]["State"]["Pid"],
                             started_at=objects[n]["State"]["StartedAt"]) for n in APPS}
                need(apps==authorization["apps"]
                     and self.runtime_scope.daemon_epoch()==authorization["daemons"],
                     "Adoption process identity changed")
                self.runtime_scope.check_boot_storage()
                self.runtime_scope.check_frontend_health(record["ids"])
                self.check_public_config()
                self.check_public_https()
                need(supervisor() is None,"Adoption supervision denied")
            self.installation.remote(fd)
            guard(verify_migration_supervisor)
            directory=self.root/"boots"/("boot-"+boot)
            j=Journal(directory)
            try:
                j.mark("ADOPTION_ATTEMPTED")
                guard(verify_migration_supervisor)
                self.installation.remote(fd)
                guard(verify_migration_supervisor)
                with journal_guard(directory.parent,write=True):
                    for name,value in (("intent.json",self.boot_intent(record,boot)),
                        ("adoption.json",dict(authorization=authorization,pin=pin)),
                        ("runtime-epoch.json",authorization["epoch"]),
                        ("daemon-epoch.json",authorization["daemons"]),
                        ("admission-worker.json",worker_receipt(digest(authorization["epoch"])))):
                        write_private(directory/name,encode(value))
                    syncdir(directory)
                j.mark("ADOPTION_RUNTIME_VERIFIED")
                guard(verify_migration_supervisor)
                with transition_guard(self.root):
                    j.mark("ADMISSION_ATTEMPTED")
                need(handoff_supervisor() is None,"Adoption supervisor handoff denied")
                guard(verify_runtime_supervisor)
                j.mark("PUBLIC_VERIFIED")
                guard(verify_runtime_supervisor)
                need(self.history(record).get(boot)==authorization["epoch"],
                     "Adoption history not verified")
            except BaseException:
                try:
                    need(hold_on_failure() is None,"Adoption failure hold unverified")
                    j.mark("FAILURE_INGRESS_HELD")
                except BaseException:
                    j.mark("FAILURE_INGRESS_UNVERIFIED")
                raise
            return "ADOPTED_CURRENT_BOOT"

    def snapshot(self,record):
        objects=self.inspect(record["ids"])
        running={n:o["State"]["Running"] for n,o in objects.items()}
        verify_permanent(record["ids"],record["profiles"],objects,running)
        if self.runtime_scope is not None:
            self.runtime_scope.check_topology(record,objects,running)
        return objects,running

    def preflight_boot(self,ids,boot,lock,root,*,lock_fd=None):
        need(Path(lock)==self.lock and Path(root)==self.root/"boots","Wrong boot binding namespace")
        record=self.record()
        need(ids==record["ids"] and boot==kernel_boot_id(),"Wrong boot target")
        if self.runtime_scope is not None:
            self.runtime_scope.check_history(record)
        epochs=self.history(record)
        need(boot not in epochs,"Current boot already consumed")
        daily=daily_inventory(self.root/"daily",self.pinned,ids,
                              epochs={digest(e) for e in epochs.values()})
        need(all(status!="HOLD_RECONCILE" for _,status in daily),"Unresolved backup history")
        _,running=self.snapshot(record)
        need(not any(running.values()),"Cold start requires all services stopped")
        self.installation_checked=None
        if self.installation is not None:
            self.installation.remote(lock_fd)
            self.installation_checked=boot
        self.start_epochs={}
        self.start_daemons=None
        if self.runtime_scope is not None and self.runtime_scope.scope["schema"]>=3:
            self.start_daemons=self.runtime_scope.daemon_epoch()

    def begin_boot(self,directory,ids,boot):
        record=self.record()
        need(ids==record["ids"] and boot==kernel_boot_id()
             and directory==self.root/"boots"/("boot-"+boot),"Wrong boot intent")
        if self.installation is not None:
            need(self.installation_checked==boot,"No current independent installation check")
            self.installation.local()
        with journal_guard(directory.parent,write=True):
            write_private(directory/"intent.json",encode(self.boot_intent(record,boot)))
            syncdir(directory)

    def check_start(self,ids,started):
        record=self.record()
        need(ids==record["ids"],"Wrong startup identities")
        if self.installation is not None:
            need(self.installation_checked==kernel_boot_id(),"No current independent installation check")
            self.installation.local()
        if self.runtime_scope is not None and self.runtime_scope.scope["schema"]>=3:
            need(self.runtime_scope.daemon_epoch()==self.start_daemons,"Daemon changed during startup")
        objects,running=self.snapshot(record)
        need({n for n,on in running.items() if on}==set(started),"Unexpected startup state")
        for n in DATA:
            if n in started:
                state=objects[n]["State"]
                value=(state["Pid"],state["StartedAt"])
                need(type(value[0]) is int and value[0]>1
                     and isinstance(value[1],str) and not value[1].startswith("0001-"),
                     "Data process not ready")
                if n in self.start_epochs:
                    need(self.start_epochs[n]==value,"Data process changed during startup")
                else:
                    self.start_epochs[n]=value

    def seal_epoch(self,directory,ids,boot,*,lock_fd=None):
        record=self.record()
        need(ids==record["ids"] and intent(directory/"intent.json")==self.boot_intent(record,boot),
             "Boot intent changed")
        objects,running=self.snapshot(record)
        need(all(running.values()),"Services not all ready")
        if self.installation is not None:
            need(self.installation_checked==boot,"No current independent installation check")
            self.installation.remote(lock_fd)
        epoch=data_epoch(ids,record["profiles"],objects,running,boot)
        need(all(self.start_epochs.get(n)==(item["pid"],item["started_at"])
                 for n,item in epoch["data"].items()),"Startup epoch changed before admission")
        scoped=self.runtime_scope is not None and self.runtime_scope.scope["schema"]>=2
        daemons=self.runtime_scope is not None and self.runtime_scope.scope["schema"]>=3
        if daemons:
            need(self.runtime_scope.daemon_epoch()==self.start_daemons,"Startup daemon epoch changed")
        with journal_guard(directory.parent,write=True):
            if daemons:
                write_private(directory/"daemon-epoch.json",encode(self.start_daemons))
            write_private(directory/"runtime-epoch.json",encode(epoch))
            syncdir(directory)
        self.check_boot_epoch(directory,ids,boot,require_all=True)
        if scoped:
            with journal_guard(directory.parent,write=True):
                write_private(directory/"admission-worker.json",encode(worker_receipt(digest(epoch))))
                syncdir(directory)

    def check_boot_epoch(self,directory,ids,boot,*,require_all=False):
        record=self.record()
        if self.installation is not None:
            self.installation.local()
        need(ids==record["ids"] and intent(directory/"intent.json")==self.boot_intent(record,boot),
             "Boot intent changed")
        epoch=intent(directory/"runtime-epoch.json")
        self.epoch_shape(epoch,record,boot)
        if self.runtime_scope is not None and self.runtime_scope.scope["schema"]>=3:
            receipt=intent(directory/"daemon-epoch.json")
            need(receipt==self.runtime_scope.daemon_epoch(),"Current daemon epoch changed")
        objects,running=self.snapshot(record)
        need(not require_all or all(running.values()),"Service stopped before admission")
        verify_epoch(epoch,ids,record["profiles"],objects,running,boot)
        return digest(epoch)

    def preflight_daily(self,ids,target,lock,root):
        need(Path(lock)==self.lock and Path(root)==self.root/"daily"
             and target==self.pinned,"Wrong daily binding namespace")
        record=self.record()
        need(ids==record["ids"],"Wrong daily IDs")
        if self.runtime_scope is not None:
            self.runtime_scope.check_history(record)
        epochs=self.history(record)
        boot=kernel_boot_id()
        need(boot in epochs,"No completed boot enrollment")
        daily=daily_inventory(root,target,ids,epochs={digest(e) for e in epochs.values()})
        need(all(status!="HOLD_RECONCILE" for _,status in daily),"Unresolved daily history")
        directory=self.root/"boots"/("boot-"+boot)
        current=self.check_boot_epoch(directory,ids,boot)
        need(current==digest(epochs[boot]),"Epoch changed during inventory")
        if self.runtime_scope is not None:
            self.runtime_scope.check_boot_storage()
        self.active=(boot,current)
        return current

    def check_daily(self,ids,epoch):
        need(self.active==(kernel_boot_id(),epoch),"No bound daily authorization")
        boot=self.active[0]
        directory=self.root/"boots"/("boot-"+boot)
        phases=read_markers(directory,"boot")
        need((phases==BOOT or (self.installation is not None and phases==ADOPT))
             and self.history(self.record()).get(boot) is not None
             and self.check_boot_epoch(directory,ids,boot)==epoch,"Daily epoch invalidated")


    def check_public_config(self):
        if self.runtime_scope is not None:
            self.runtime_scope.check_public_config()

    def check_public_https(self):
        if self.runtime_scope is not None:
            self.runtime_scope.check_public_https()

    def check_daily_writable_storage(self,ids,epoch):
        """Only before maintenance or after both barriers are proven released.
        The RW storage guard must never be called during the RO capture.
        """
        self.check_daily(ids,epoch)
        if self.runtime_scope is not None:
            return self.runtime_scope.check_boot_storage()


class RuntimeAdmission:
    """Review-only fail-closed predicate for a separate ingress supervisor.

    Uses real durable boot/daily journals, exact epoch, scoped topology and RW
    storage, plus caller-supplied independent route/health/barrier evidence.
    Does NOT acquire the maintenance lock: the reopening worker owns it.
    It never opens a socket, starts services, or reauthorizes a worker.
    Historical artifact rehash occurs in the locked preflight, not each poll.
    A future supervisor must impose a bounded check deadline and close both
    socket and activated service on denial. No live route/health adapter yet.
    """
    def __init__(self,binding,check_route_health):
        need(isinstance(binding,Binding) and binding.runtime_scope is not None
             and binding.runtime_scope.scope["schema"]>=2
             and callable(check_route_health),"Scoped runtime and independent gate required")
        self.binding=binding
        self.check_route_health=check_route_health

    def verify(self):
        b=self.binding
        record=b.record()
        boot=kernel_boot_id()
        directory=b.root/"boots"/("boot-"+boot)
        def journal():
            epochs=b.history(record,pending_boot=boot)
            need(boot in epochs,"No current boot receipt")
            epoch=digest(epochs[boot])
            need(permit(b.root/"daily",b.pinned,record["ids"],
                        {digest(e) for e in epochs.values()},epoch),
                 "Maintenance ingress held")
            return epochs,epoch
        first=journal()
        need(b.check_boot_epoch(directory,record["ids"],boot,require_all=True)==first[1],
             "Current runtime epoch changed")
        b.runtime_scope.check_boot_storage()
        b.runtime_scope.check_frontend_health(record["ids"])
        b.runtime_scope.check_public_config()
        need(self.check_route_health(record["ids"]) is True,
             "Independent route, health or barrier evidence denied")
        need(b.record()==record and b.check_boot_epoch(directory,record["ids"],boot,
              require_all=True)==first[1] and journal()==first,"Admission evidence changed")
        return True

    def allowed(self):
        try:
            return self.verify() is True
        except Exception:
            return False
