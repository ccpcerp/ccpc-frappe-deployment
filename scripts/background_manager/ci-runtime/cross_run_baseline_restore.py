"""Restore a verified public synthetic seed into two disposable hosted MariaDB databases.

Artifact retrieval and producer verification must precede this entry point.
Never invoke on an existing site or a live database server.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

MAX_BYTES = 64 * 1024 * 1024
FILES = ("schema.sql", "reference.sql", "global-defaults.sql",
         "selected-singles.sql", "selected-page-report-roles.sql")
DATABASES = ("ci_ccpc_cross_run_a", "ci_ccpc_cross_run_b")


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(package):
    started = time.monotonic()
    need(os.environ.get("GITHUB_ACTIONS") == "true"
         and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
         and os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
         and os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11",
         "Hosted review only")
    cid = os.environ["CCPC_CI_DB_ID"]
    need(re.fullmatch("[0-9a-f]{64}", cid), "Invalid service ID")
    obj, = json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", cid], timeout=10))
    need(obj["Id"] == cid and obj["State"]["Running"]
         and obj["NetworkSettings"]["Ports"]["3306/tcp"] ==
         [{"HostIp": "127.0.0.1", "HostPort": "3306"}], "Wrong database service")
    need(not package.is_symlink() and package.is_dir(), "Invalid package")
    need({p.name for p in package.iterdir()} == set(FILES) | {"manifest.json", "sequences.json"}, "Package inventory")
    for p in package.iterdir():
        need(p.is_file() and not p.is_symlink() and 0 < p.stat().st_size <= MAX_BYTES, "Invalid package entry")
    manifest_bytes = (package / "manifest.json").read_bytes()
    need(hashlib.sha256(manifest_bytes).hexdigest() == os.environ["CCPC_EXPECTED_MANIFEST_SHA256"], "Manifest anchor mismatch")
    manifest = json.loads(manifest_bytes)
    need(manifest["format"] == 1 and manifest["repository"] == os.environ["GITHUB_REPOSITORY"]
         and manifest["commit"] == os.environ["CCPC_EXPECTED_PRODUCER_SHA"], "Manifest identity")
    need(set(manifest["files"]) == set(FILES), "SQL inventory")
    for name in FILES:
        payload = (package / name).read_bytes()
        need(manifest["files"][name] == {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}, "SQL digest mismatch")
    sequences = json.loads((package / "sequences.json").read_bytes())
    need(hashlib.sha256(json.dumps(sequences, sort_keys=True).encode()).hexdigest() == manifest["sequences"], "Sequence digest")
    allowed = set(manifest["tables"])
    need(len(allowed) == 73 and not allowed.intersection({"tabUser", "__Auth", "tabSessions", "tabGL Entry", "tabStock Ledger Entry", "tabSales Invoice", "tabPurchase Invoice"}), "Protected table inventory")
    env = dict(os.environ, MYSQL_PWD=os.environ["CI_DB_ROOT_PASSWORD"])
    cli = ["mariadb", "--no-defaults", "--protocol=tcp", "--host=127.0.0.1", "--port=3306", "--user=root", "--batch", "--skip-column-names", "--raw"]
    def sql(query, db=None):
        return subprocess.check_output(cli + (["--database="+db] if db else []) + ["-e", query], env=env, timeout=60, text=True).rstrip("\n")
    def quote(name):
        need(re.fullmatch(r"[A-Za-z0-9_ -]{1,128}", name), "Invalid identifier")
        return chr(96)+name+chr(96)
    need(sql("SELECT VERSION()").startswith("11.8."), "MariaDB version mismatch")
    created = []
    def snapshot(db):
        names = sql("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='"+db+"' AND TABLE_TYPE='BASE TABLE' ORDER BY BINARY TABLE_NAME").splitlines()
        need(len(names) == 737 and allowed <= set(names), "Schema inventory mismatch")
        result = {}
        for table in names:
            count = int(sql("SELECT COUNT(*) FROM "+quote(table), db))
            if table not in allowed | {"tabDefaultValue", "tabSingles", "tabHas Role"}:
                need(count == 0, "Unexpected populated table: "+table)
            if count:
                fields = sql("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+db+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION").splitlines()
                projection = "SELECT SHA2(JSON_ARRAY("+",".join(quote(f) for f in fields)+"),256) FROM "+quote(table)+" ORDER BY 1"
                result[table] = (count, hashlib.sha256(sql(projection, db).encode()).hexdigest())
        need(result["tabPatch Log"][0] == 771, "Patch count")
        return result
    try:
        for db in DATABASES:
            need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+db+"'") == "0", "Existing target")
            collation = os.environ["CCPC_EXPECTED_COLLATION"]
            need(re.fullmatch(r"utf8mb4_[a-z0-9_]+", collation), "Invalid collation")
            sql("CREATE DATABASE "+db+" CHARACTER SET utf8mb4 COLLATE "+collation)
            created.append(db)
            for name in FILES:
                with (package/name).open("rb") as stream:
                    result = subprocess.run(cli+["--database="+db], stdin=stream, env=env, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    need(result.returncode == 0, "Restore failed: "+name)
            for name, definition in sequences.items():
                reported, separator, ddl = definition.partition("\t")
                need(separator and reported == name and ddl.startswith("CREATE SEQUENCE "+quote(name)+" ") and not any(c in ddl for c in ";\n\r"), "Invalid sequence")
                sql(ddl, db)
        first, second = map(snapshot, DATABASES)
        need(first == second, "Independent row digests differ")
        for db in DATABASES:
            need(sql("SELECT COUNT(*) FROM "+quote("tabHas Role")+" WHERE parenttype='User'", db) == "0", "User roles restored")
        print("PASS: two independent cross-run MariaDB restores; exact populated table digests and protected empty tables", flush=True)
        print("Cross-run restore and comparison seconds: "+str(round(time.monotonic()-started, 2)), flush=True)
    finally:
        for db in reversed(created):
            sql("DROP DATABASE "+db)
        need(all(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+db+"'") == "0" for db in created), "Cleanup failed")


if __name__ == "__main__":
    run(Path(sys.argv[1]))
