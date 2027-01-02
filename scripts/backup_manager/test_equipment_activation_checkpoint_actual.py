"""Hosted-only successor checkpoint artifact integration using synthetic data.

Actual MariaDB and local independent directories; no live ERPNext, NAS mount,
production host, physical writer barrier or live recovery orchestration.
"""
import gzip
import os
import re
import json
import socket
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import backup_set
import hashlib
import equipment_activation_execute as activation
import capture_local
import equipment_activation_admission as admission
import equipment_activation_successor_review as review
from fixture_db_ready import await_fixture

BASE=("docker","--host","unix:///var/run/docker.sock")
OLD="1"*64
NEW="2"*64


def call(*args,timeout=30,check=True):
    return subprocess.run(args,capture_output=True,timeout=timeout,check=check)


def reject(action):
    try:
        action()
    except (RuntimeError,ValueError):
        return
    raise AssertionError("Unacceptable checkpoint admitted")


def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert socket.gethostname().split(".")[0] not in ("ccpcerp-prod","ccpcerpserver","ccpc-recovery")
    name="ci-successor-checkpoint-"+uuid.uuid4().hex[:12]
    cid=call(*BASE,"run","-d","--restart=no","--network","none","--name",name,
             "--label","ccpc.fixture="+name,"--tmpfs","/var/lib/mysql",
             "-e","MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1","mariadb:11.8",timeout=120).stdout.decode().strip()
    assert re.fullmatch("[0-9a-f]{64}",cid)
    def guard():
        obj=json.loads(call(*BASE,"inspect",cid).stdout)[0]
        assert obj["Id"]==cid and obj["Name"]=="/"+name
        assert obj["Config"]["Labels"]["ccpc.fixture"]==name
        assert obj["HostConfig"]["NetworkMode"]=="none" and not obj["HostConfig"].get("PortBindings")
        assert all(m["Type"]=="tmpfs" for m in obj["Mounts"])
        assert obj["State"]["Running"]
    client=BASE+("exec","-i",cid,"mariadb","--protocol=socket","-uroot","--skip-reconnect",
                 "--batch","--skip-column-names","--unbuffered")
    def sql(statement,check=True):
        return call(*client,"-e",statement,check=check)
    try:
        guard()
        await_fixture(call,BASE,cid,sql)
        # Synthetic empty root password only, to exercise the same dump command.
        call(*BASE,"exec",cid,"sh","-c","mkdir -p /run/secrets; : > /run/secrets/mariadb-root-password")
        sql("CREATE DATABASE ccpc_fixture; CREATE TABLE ccpc_fixture.proof (id INT PRIMARY KEY); INSERT INTO ccpc_fixture.proof VALUES(1)")
        with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as folder:
            root=Path(folder)
            site=root/"ccpcerp.local"
            for kind in ("public","private"):
                dest=site/kind/"files";dest.mkdir(parents=True)
                (dest/"proof.txt").write_text("fixture "+kind)
            (site/"site_config.json").write_text('{"encryption_key":"fixture-only"}')
            (root/"common_site_config.json").write_text("{}")
            sets=root/"sets";sets.mkdir(mode=0o700)
            copies=root/"copies";copies.mkdir(mode=0o700)
            def capture(target,backup_class):
                return capture_local.produce(sets,site,target,backup_class,
                    {"target":target,"fixture":True},guard,
                    lambda path: capture_local.native_dump(cid,"ccpc_fixture",path,root/(target+".log")),
                    backup_set.verify)
            old_path,old=capture(OLD,"daily")
            sql("INSERT INTO ccpc_fixture.proof VALUES(2)")
            held_since=datetime.now(timezone.utc).isoformat()
            path,new=capture(NEW,"pre-upgrade")
            remote=copies/path.name;shutil.copytree(path,remote)
            live=call(*capture_local.dump_command(cid,"ccpc_fixture")).stdout
            assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"2"
            args=dict(a=vars(admission),bs=backup_set,successor_id=NEW,cutover=old,
                      local_path=path,nas_path=remote,site=site,live_sql=live,
                      held_since=held_since,observed_at=datetime.now(timezone.utc).isoformat(),
                      assert_held=guard)
            verify=review.verify_checkpoint_artifacts
            assert verify(**args)=={"checkpoint_evidence":"MATCH","import_authorized":False}
            print("PASS: Actual successor-targeted MariaDB dump and verified independent filesystem copies, configuration and attachments",flush=True)
            # The held post-metadata review must verify the actual retained
            # predecessor artifact and files, without claiming current SQL
            # equals its historical content after legitimate scoped writes.
            with gzip.open(old_path/"database.sql.gz","rb") as f:
                normalized=admission.normalized(f.read(admission.MAX_SQL+1))
            cutover={"receipt":old,"normalized_sql":hashlib.sha256(normalized).hexdigest()}
            cutover_args=dict(a=vars(admission),bs=backup_set,record={"volumes":{"sites":str(root)}},
                              target=OLD,backup=old_path,cutover=cutover)
            check_cutover=activation.verify_held_cutover_files
            assert check_cutover(**cutover_args)=={"retained_checkpoint":"MATCH","current_files":"MATCH","recovery_authorized":False}
            reject(lambda:check_cutover(**dict(cutover_args,target=NEW)))
            reject(lambda:check_cutover(**dict(cutover_args,backup=path)))
            reject(lambda:check_cutover(**dict(cutover_args,cutover=dict(cutover,normalized_sql="0"*64))))
            for file in (site/"public/files/proof.txt",site/"private/files/proof.txt",site/"site_config.json"):
                saved=file.read_bytes()
                file.write_bytes(b'{"changed":true}' if file.suffix==".json" else b"changed")
                reject(lambda:check_cutover(**cutover_args))
                file.write_bytes(saved)
            assert check_cutover(**cutover_args)["recovery_authorized"] is False
            saved=(old_path/"database.sql.gz").read_bytes()
            with (old_path/"database.sql.gz").open("ab") as out:
                out.write(b"corrupt")
            reject(lambda:check_cutover(**cutover_args))
            (old_path/"database.sql.gz").write_bytes(saved)
            assert check_cutover(**cutover_args)["retained_checkpoint"]=="MATCH"
            print("PASS: Actual retained cutover backup, current config/attachments and SQL fingerprint binding; drift and corruption rejected",flush=True)
            reject(lambda:verify(**dict(args,local_path=path,nas_path=path)))
            reject(lambda:verify(**dict(args,successor_id=OLD)))
            for file in (site/"public/files/proof.txt",site/"private/files/proof.txt",site/"site_config.json"):
                before=file.read_bytes()
                file.write_bytes(b'{"changed":true}' if file.suffix==".json" else b"changed")
                reject(lambda:verify(**args))
                file.write_bytes(before)
            sql("INSERT INTO ccpc_fixture.proof VALUES(3)")
            drift=call(*capture_local.dump_command(cid,"ccpc_fixture")).stdout
            reject(lambda:verify(**dict(args,live_sql=drift)))
            with (remote/"database.sql.gz").open("ab") as out:
                out.write(b"corrupt")
            reject(lambda:verify(**args))
            print("PASS: Actual SQL, configuration, public/private attachment drift, wrong target, same-directory and corrupt-copy rejection",flush=True)

            # A separate synthetic metadata interruption boundary in the
            # same disposable DB. Exact native dump options, no Frappe or
            # production data. DDL changes in excluded tables must be caught.
            for table in activation.CHANGED:
                sql("CREATE TABLE ccpc_fixture.`"+table+"` (id INT PRIMARY KEY, flag INT NOT NULL); INSERT INTO ccpc_fixture.`"+table+"` VALUES(1,0)")
            def evidence(**kwargs):
                guard()
                raw=call(*activation.comparison_dump_command(capture_local,cid,"ccpc_fixture",**kwargs)).stdout
                guard()
                return raw
            def digest(raw):
                return hashlib.sha256(admission.normalized(raw)).hexdigest()
            expected={"expected_protected":digest(evidence(exclude=activation.CHANGED)),
                      "expected_schema":digest(evidence(schema_only=True))}
            def check_metadata():
                return activation.compare_recovery_sql(a=vars(admission),
                    protected=evidence(exclude=activation.CHANGED),schema=evidence(schema_only=True),**expected)
            for table in activation.CHANGED[:3]:
                sql("UPDATE ccpc_fixture.`"+table+"` SET flag=1 WHERE id=1")
            sql("INSERT INTO ccpc_fixture.`tabPatch Log` VALUES(2,1)")
            assert check_metadata()=={"protected_sql":"MATCH","schema":"MATCH","recovery_authorized":False}
            sql("INSERT INTO ccpc_fixture.proof VALUES(4)")
            reject(check_metadata)
            sql("DELETE FROM ccpc_fixture.proof WHERE id=4")
            assert check_metadata()["schema"]=="MATCH"
            sql("ALTER TABLE ccpc_fixture.`tabDocType` ADD COLUMN unexpected INT")
            assert digest(evidence(exclude=activation.CHANGED))==expected["expected_protected"]
            reject(check_metadata)
            print("PASS: Actual metadata-only changes preserve protected SQL and schema; unrelated rows and excluded-table DDL rejected",flush=True)
    finally:
        guard()
        call(*BASE,"rm","-f","-v",cid,timeout=60)


if __name__=="__main__":
    main()
