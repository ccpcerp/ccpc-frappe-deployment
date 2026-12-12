"""Pure review contract for expanding six-service production enrollment.

No Docker, DB, Redis, filesystem or systemd calls. This is not a live adapter.
Trusted callers must authenticate observations and durable approval/receipt pins,
hold the existing maintenance lock, and implement atomic admission and barriers.
"""
import hashlib
import json
import re

BASE = ("backend", "websocket", "frontend", "db", "redis-cache", "redis-queue")
WORKERS = ("queue-short", "queue-long")
SCHEDULER = "scheduler"
BACKGROUND = WORKERS + (SCHEDULER,)
ALL = BASE + BACKGROUND
PREFIX = "ccpc_phase1_20261203"
NETWORK = PREFIX + "_data"
BENCH = "/home/frappe/frappe-bench"
COMMANDS = {
    "queue-short": ["bench", "worker", "--queue", "short,default"],
    "queue-long": ["bench", "worker", "--queue", "long,default,short"],
    "scheduler": ["bench", "schedule"],
}


def need(condition, message):
    if not condition:
        raise ValueError(message)


def hex64(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def digest(value):
    raw = (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()
    return hashlib.sha256(raw).hexdigest()


def ids_valid(ids, roles):
    need(type(ids) is dict and set(ids) == set(roles)
         and all(hex64(v) for v in ids.values())
         and len(set(ids.values())) == len(roles), "Invalid exact service IDs")


def profile(obj):
    """Hash stable inspect fields, never expose environment/secret values."""
    return digest({
        "id": obj["Id"], "name": obj["Name"], "image": obj["Image"],
        "config": obj["Config"], "host": obj["HostConfig"],
        "mounts": sorted(obj["Mounts"], key=lambda x: json.dumps(x, sort_keys=True)),
        "network_names": sorted(obj["NetworkSettings"]["Networks"]),
    })


def background_policy(obj, role, image, network_id, volume_sources):
    """Minimum semantic restrictions; full profile also requires exact pin."""
    c, h = obj["Config"], obj["HostConfig"]
    n = obj["NetworkSettings"]["Networks"]
    need(role in BACKGROUND and obj["Name"] == "/" + PREFIX + "-" + role
         and obj["Image"] == image and c["User"] == "1000:1000"
         and c["WorkingDir"] == BENCH and c["Cmd"] == COMMANDS[role],
         "Unexpected background service identity/command")
    need(h["RestartPolicy"]["Name"] == "no" and h["Privileged"] is False
         and not h.get("PortBindings") and not h.get("PublishAllPorts")
         and h.get("NetworkMode") == NETWORK and not h.get("Devices")
         and not h.get("DeviceRequests") and not h.get("CapAdd")
         and h.get("PidMode") in ("", None) and h.get("IpcMode") in ("", "private")
         and not h.get("VolumesFrom"), "Unsafe background privileges or lifecycle")
    need(set(n) == {NETWORK} and n[NETWORK]["NetworkID"] == network_id
         and not any(e.startswith(("FRAPPE_DB_", "FRAPPE_REDIS_", "CI="))
                     for e in c["Env"]), "Unexpected background network/environment")
    need(len(obj["Mounts"]) == 2 and
         {(m["Type"], m.get("Name"), m["Destination"], m["Source"], m["RW"])
          for m in obj["Mounts"]} ==
         {("volume", PREFIX + "_" + key, BENCH + "/" + key, volume_sources[key], True)
          for key in ("sites", "logs")}, "Unexpected background mounts")


def enrollment(parent, parent_pin, ids, profiles, held_config, enabled_config,
               approval):
    """Construct a candidate only; old immutable six-service record retained."""
    need(approval == "REVIEW-EXPANDED-BACKGROUND-IDENTITY", "Wrong review scope")
    need(hex64(parent_pin) and digest(parent) == parent_pin
         and parent["schema"] == 1, "Wrong parent enrollment")
    original = {k: v["id"] for k, v in parent["services"].items()}
    ids_valid(original, BASE)
    ids_valid(ids, ALL)
    need(all(ids[k] == original[k] for k in BASE), "Original service replaced")
    need(type(profiles) is dict and set(profiles) == set(ALL)
         and all(hex64(v) for v in profiles.values()), "Incomplete profile pins")
    need(held_config == parent["config_sha256"] and hex64(held_config)
         and hex64(enabled_config) and enabled_config != held_config,
         "Configuration epochs not pinned")
    need(hex64(parent["network_id"]), "Invalid network identity")
    image = parent["services"]["backend"]["image"]
    need(isinstance(image, str) and image.startswith("sha256:") and hex64(image[7:]),
         "Invalid backend image")
    volumes = {k: parent["volumes"][k] for k in ("sites", "logs")}
    need(all(isinstance(v,str) and v.startswith("/") for v in volumes.values())
         and len(set(volumes.values())) == 2, "Invalid volume source pins")
    return {"schema": 2, "parent": parent_pin, "ids": dict(ids),
            "profiles": dict(profiles), "network_id": parent["network_id"],
            "image": image, "volumes": volumes, "held_config": held_config,
            "enabled_config": enabled_config}


def verify(record, pin, parent, objects, running, endpoints, config, scheduler_enabled):
    """Point-in-time observation only; no implied authority to change state."""
    need(hex64(pin) and digest(record) == pin and record["schema"] == 2,
         "Expanded enrollment pin mismatch")
    need(record == enrollment(parent, record["parent"], record["ids"],
         record["profiles"], record["held_config"], record["enabled_config"],
         "REVIEW-EXPANDED-BACKGROUND-IDENTITY"), "Expanded enrollment inconsistent")
    return _verify_observation(record, parent, objects, running, endpoints, config,
                               scheduler_enabled, background_policy)


def _verify_observation(record, parent, objects, running, endpoints, config,
                        scheduler_enabled, policy):
    """Internal shared observation checks; caller must validate record schema/pin."""
    ids = record["ids"]
    need(type(running) is set and set(BASE[3:]) <= running <= set(ALL),
         "Invalid running roles")
    need(type(scheduler_enabled) is bool and
         config == record["enabled_config" if scheduler_enabled else "held_config"],
         "Wrong scheduler configuration epoch")
    need(SCHEDULER not in running or (scheduler_enabled and set(WORKERS) <= running),
         "Scheduler started before workers or authorization")
    need(type(objects) is dict and set(objects) == set(ALL), "Missing or extra services")
    need(type(endpoints) is set and endpoints == {ids[k] for k in running},
         "Unexpected network endpoints")
    for role in ALL:
        obj = objects[role]
        need(obj["Id"] == ids[role] and obj["State"]["Running"] is (role in running)
             and obj["State"]["Paused"] is False and obj["State"]["Restarting"] is False
             and profile(obj) == record["profiles"][role], "Service profile/state drift: " + role)
        if role in BASE:
            prior = parent["services"][role]
            need(obj["Name"] == "/" + PREFIX + "-" + role
                 and obj["Image"] == prior["image"]
                 and sorted(obj["Mounts"], key=lambda x: json.dumps(x, sort_keys=True))
                     == prior["mounts"]
                 and set(obj["NetworkSettings"]["Networks"]) == {NETWORK}
                 and obj["NetworkSettings"]["Networks"][NETWORK]["NetworkID"] == record["network_id"],
                 "Original service identity/mount/network drift")
            if role in BASE[3:]:
                need(obj["State"]["StartedAt"] == prior["started_at"], "Original data epoch changed")
        else:
            policy(obj, role, record["image"], record["network_id"], record["volumes"])
    return True


def hold_order(scheduler_was_running):
    need(type(scheduler_was_running) is bool, "Unknown scheduler state")
    return (("stop-scheduler",) if scheduler_was_running else ()) + (
        "close-ingress", "drain-admitted-requests", "graceful-stop-workers",
        "stop-frontend", "stop-websocket", "stop-backend",
        "verify-no-background-writers", "verify-queue-recovery",
        "establish-db-and-file-barriers", "capture")


def resume_order(scheduler_was_running):
    need(type(scheduler_was_running) is bool, "Unknown scheduler state")
    return ("release-barriers", "verify-data-health", "start-backend",
            "start-websocket", "start-frontend", "start-workers",
            "verify-worker-readiness") + (
            ("start-scheduler", "verify-scheduler-singleton")
            if scheduler_was_running else ()) + ("verify-public-route", "admit-ingress")


def capture_gate(running, ingress_closed, writer_exclusion, barriers, queue_counts):
    """First conservative scope: DB/files backup excludes Redis job payloads.

    No runnable/deferred/scheduled/started jobs may be silently lost.
    Failed and unknown state require separately reviewed recovery policy.
    This function cannot prove observations or establish a barrier.
    """
    need(type(running) is set and running == set(BASE[3:]), "Application writer still running")
    need(ingress_closed is True and writer_exclusion is True and barriers is True,
         "Missing independent capture barriers")
    keys = {"queued", "started", "deferred", "scheduled", "failed", "unknown"}
    need(type(queue_counts) is dict and set(queue_counts) == keys
         and all(type(v) is int and v == 0 for v in queue_counts.values()),
         "Unresolved queue recovery; preserve jobs, do not clear")
    return True
