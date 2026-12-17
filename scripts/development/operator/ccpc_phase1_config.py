"""Pure candidate configuration preparation; no filesystem, Docker or DB I/O.
Do not invoke on live site files. Real secrets must never be printed or committed.
"""
from copy import deepcopy
import re

DB_HOST = "phase1-db"
REDIS = {
    "redis_cache": "redis://phase1-cache:6379",
    "redis_queue": "redis://phase1-queue:6379",
    "redis_socketio": "redis://phase1-queue:6379",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def prepare(common, site, new_password, environ):
    """Return new dictionaries only; caller must prove candidate-only target."""
    require(not any(k.startswith(("FRAPPE_DB_", "FRAPPE_REDIS_")) for k in environ),
            "Unexpected connection environment override")
    for c in (common, site):
        require(not c.get("extra_config") and not c.get("db_socket"), "Unsupported config hook/socket")
        require(c.get("db_host") == "db" and c.get("db_port") == 3306, "Original DB endpoint changed")
        require(c.get("db_type") in (None, "mariadb"), "Unexpected database type")
        require(c.get("maintenance_mode") == 0 and c.get("pause_scheduler") == 1, "Original flags changed")
    require(not any(common.get(k) for k in ("db_name", "db_user", "db_password", "encryption_key")),
            "Unexpected common credentials")
    for k, host in (("redis_cache", "redis-cache"), ("redis_queue", "redis-queue"), ("redis_socketio", "redis-queue")):
        require(common.get(k) == f"redis://{host}:6379" and not site.get(k), "Original Redis configuration changed")
    name = site.get("db_name")
    require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", name), "Unsupported DB name")
    require(site.get("db_user") in (None, name), "Unexpected DB user")
    require(isinstance(site.get("db_password"), str) and bool(site["db_password"]), "Missing original password")
    require(isinstance(site.get("encryption_key"), str) and bool(site["encryption_key"]), "Missing encryption key")
    require(isinstance(new_password, str) and re.fullmatch(r"[0-9a-f]{64}", new_password)
            and new_password != site["db_password"], "Invalid fresh credential")
    c, s = deepcopy(common), deepcopy(site)
    for config in (c, s):
        config.update(db_host=DB_HOST, db_port=3306, db_type="mariadb", maintenance_mode=1, pause_scheduler=1)
    c.update(REDIS)
    for k in REDIS:
        s.pop(k, None)
    s.update(db_name=name, db_user=name, db_password=new_password)
    return c, s


def self_test():
    common = dict(db_host="db", db_port=3306, maintenance_mode=0, pause_scheduler=1,
                  redis_cache="redis://redis-cache:6379", redis_queue="redis://redis-queue:6379",
                  redis_socketio="redis://redis-queue:6379")
    site = dict(db_host="db", db_port=3306, maintenance_mode=0, pause_scheduler=1,
                db_name="synthetic_db", db_password="synthetic-old", encryption_key="synthetic-key")
    originals = deepcopy((common, site))
    c, s = prepare(common, site, "a" * 64, {})
    assert (common, site) == originals
    assert all(x["db_host"] == DB_HOST and x["maintenance_mode"] == x["pause_scheduler"] == 1 for x in (c, s))
    assert all(c[k] == v and k not in s for k, v in REDIS.items())
    assert s["db_password"] == "a" * 64 and s["encryption_key"] == site["encryption_key"]
    assert s["db_name"] == s["db_user"] == site["db_name"]
    cases = [(common, site, "a" * 64, {"FRAPPE_DB_HOST": "db"}),
             (common, dict(site, extra_config="hook"), "a" * 64, {}),
             (common, dict(site, db_socket="socket"), "a" * 64, {}),
             (common, dict(site, db_host="other"), "a" * 64, {}),
             (dict(common, redis_queue="redis://other:6379"), site, "a" * 64, {}),
             (common, dict(site, db_password="a" * 64), "a" * 64, {}),
             (common, dict(site, encryption_key=""), "a" * 64, {}),
             (common, dict(site, db_user="root"), "a" * 64, {})]
    for args in cases:
        try:
            prepare(*args)
        except ValueError:
            continue
        raise AssertionError("Unsafe input accepted")
    print("PASS: candidate config transformation and 8 rejection cases (synthetic only)")


if __name__ == "__main__":
    self_test()
