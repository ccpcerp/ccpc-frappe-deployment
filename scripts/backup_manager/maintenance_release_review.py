"""Locked read-only review of a held daily attempt, never a recovery command.

Only a known pre-restart prefix with both acquired barriers and recorded
release attempts/results is accepted. No journal repair, start, release,
admission, publication or replay. Independent scope/phase pins are required.
A clean observation cannot prove continuous or complete writer exclusion.
Schema 3 additionally verifies independently pinned local installation custody;
no fresh remote NAS observation is claimed.
"""
from pathlib import Path
from datetime import date
from boot_identity import digest
from boot_evidence import kernel_boot_id,private,intent
from boot_history import DAILY_HEAD,pair,read_markers
from hold_resume import exclusive_lock,APPS,DATA
from deployment_preflight import build_binding,observe_caddy
from admission_review import observe_inactive_units
from barrier_release import verify_db_release
from filesystem_release import verify as verify_filesystem
from cgroup_writers import verify_group_writers
from runtime_binding import hex_digest

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def release_prefix(phases):
    # Only known exact release-pass prefixes; no attempted/failed ambiguity,
    # no start attempt and no public admission. Never infer missing markers.
    return any(phases==DAILY_HEAD+(capture,)+pair("RELEASE",("files","db"))+tail
               for capture in ("CAPTURE_VERIFIED","CAPTURE_REJECTED")
               for tail in ((),("BOTH_BARRIERS_RELEASED",)))

def review(config,config_pin,scope,pin):
    need(type(scope) is dict and set(scope)=={"schema","configuration","slot","journal",
         "phases","database","filesystem","writers"} and type(scope["schema"]) is int
         and scope["schema"]==1 and hex_digest(pin) and digest(scope)==pin
         and scope["configuration"]==config_pin and type(config.get("schema")) is int
         and config["schema"] in (2,3),
         "Held release review scope mismatch")
    need(isinstance(scope["slot"],str) and date.fromisoformat(scope["slot"]).isoformat()==scope["slot"]
         and type(scope["journal"]) is list and len(scope["journal"])==2
         and all(type(v) is int and v>0 for v in scope["journal"])
         and type(scope["phases"]) is list and release_prefix(tuple(scope["phases"])),
         "Unsupported held release phase")
    b=build_binding(config,config_pin)
    s=b.runtime_scope
    with exclusive_lock(b.lock):
        boot=kernel_boot_id()
        root_id=private(b.root)
        installation=None
        if config["schema"]==3:
            from installation_history import BootInstallation
            need(type(b.installation) is BootInstallation
                 and b.installation.pin==config["runtime"]["installation"],
                 "Installation custody provider mismatch")
            installation=b.installation.local()
        record=b.record()
        directory=b.root/"daily"/("daily-"+scope["slot"])
        epochs=b.history(record)
        need(boot in epochs,"No completed current boot receipt")
        epoch=digest(epochs[boot])
        expected_intent={"schema":2,"target":b.pinned,"slot":scope["slot"],"ids":record["ids"],
                         "mode":"recurring-review","epoch":epoch}
        db,fs,writers=(scope[k] for k in ("database","filesystem","writers"))
        need(db["container"]==record["ids"]["db"] and db["profile"]==record["profiles"]["db"]
             and db["boot_id"]==fs["boot_id"]==writers["boot_id"]==boot and
             db["pid"]==epochs[boot]["data"]["db"]["pid"] and
             db["started_at"]==epochs[boot]["data"]["db"]["started_at"],
             "Release evidence not bound to enrolled data epoch")
        need(fs["root"]==config["storage"]["sites"] and fs["protected"] in config["storage"]["protected_paths"]
             and fs["fstype"]=="ext4" and writers["filesystem"]==digest(fs),
             "Release filesystem scope mismatch")
        def held():
            need(list(private(directory))==scope["journal"] and
                 intent(directory/"intent.json")==expected_intent and
                 list(read_markers(directory,"daily"))==scope["phases"],
                 "Held journal changed")
            need(b.check_boot_epoch(b.root/"boots"/("boot-"+boot),record["ids"],boot)==epoch,
                 "Data epoch changed")
            _,running=b.snapshot(record)
            need(running=={n:n in DATA for n in APPS+DATA},"Apps not fully held")
            need(observe_inactive_units(config["public"]["socket"],config["public"]["service"],timeout=3) is True,
                 "Ingress not held")
            storage=s.check_boot_storage()
            need(storage[1][0]==boot and storage[1][1]==fs["device"],
                 "Release device differs from enrolled LV")
            daemons=s.daemon_epoch()
            views=[v["process"] for v in fs["views"]]
            members=[v for g in writers["groups"] for v in g["processes"]]
            need(all(v in views and v in members for v in daemons.values()),
                 "Enrolled daemon missing from release inventory")
            need(config["caddy_listener"]["evidence"]["process"] in members,
                 "Caddy missing from release writer inventory")
            return storage,daemons
        first=held()
        ca=observe_caddy(config,s,https=False)
        database=verify_db_release(db,digest(db),quiet=True)
        files=verify_filesystem(fs,digest(fs))
        observed=verify_group_writers(writers,digest(writers),fs,digest(fs))
        need(database["specific_session_absent"] is True and database["strict_quiet_observed"] is True
             and files["readwrite_observed"] is True and observed["enrolled_leaf_membership_verified"] is True
             and observed["writable_handles_absent_in_observations"] is True,
             "Incomplete release evidence")
        need(held()==first and observe_caddy(config,s,https=False)==ca and
             verify_db_release(db,digest(db),quiet=True)==database and
             verify_filesystem(fs,digest(fs))==files and
             kernel_boot_id()==boot and b.record()==record and b.history(record)==epochs
             and private(b.root)==root_id and digest(config)==config_pin and digest(scope)==pin,
             "Held release evidence changed")
        if config["schema"]==3:
            need(b.installation.local()==installation,"Installation custody changed")
        return {"schema":1,"status":"HELD_RELEASE_REVIEW_ONLY","configuration":config_pin,
                "installation_local_verified":config["schema"]==3,
                "installation_nas_live_verified":False,
                "scope":pin,"epoch":epoch,"journal_matches_pin":True,
                "specific_db_session_absent":True,"strict_db_quiet_observed":True,
                "filesystem_rw_observed":True,"enrolled_writer_observation_clear":True,
                "caddy_loaded_route_observed":True,"ingress_units_held_observed":True,
                "all_barriers_clear":False,"complete_writer_exclusion":False,
                "restart_authorized":False,"admission_authorized":False,
                "publication_authorized":False,"replay_authorized":False}
