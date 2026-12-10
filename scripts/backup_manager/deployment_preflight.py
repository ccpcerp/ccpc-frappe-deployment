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
