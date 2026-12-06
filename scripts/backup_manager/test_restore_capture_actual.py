"""Restore a known synthetic capture into a NEW network-none MariaDB container.

Hosted fixture only; no production restore command, no unknown SQL input,
no existing database, no live site, and no archive extraction of links.
"""
import gzip
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path
from backup_set import verify
from restore_input import archive_inventory
from fixture_db_ready import await_fixture

def exercise(call,base,source_id,image,backup,receipt,root):
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("GITHUB_RUN_ID","").isdigit()
    assert re.fullmatch(r"sha256:[0-9a-f]{64}",image)
    assert re.fullmatch(r"[0-9a-f]{64}",source_id)
    assert verify(backup,receipt["target"],receipt["manifest"])==receipt
    assert not root.exists()
    root.mkdir(mode=0o700)
    for folder in ("public","private"):
        dest=root/folder;dest.mkdir(mode=0o700)
        archive=backup/(folder+"-files.tar")
        inv=archive_inventory(archive)
        assert set(inv["inventory"])=={"files","files/proof.txt"}
        assert inv["files"]==1
        # Exact known fixture inventory; never general-purpose extractall.
        with tarfile.open(archive,"r:") as t:
            assert t.getmember("files/proof.txt").isfile()
            with t.extractfile("files/proof.txt") as stream:
                data=stream.read(1024)
                assert stream.read(1)==b""
            assert data==("synthetic "+folder).encode()
            with (dest/"proof.txt").open("xb") as f:
                f.write(data)
            assert (dest/"proof.txt").read_bytes()==data
    cfg=json.loads((backup/"site-config.json").read_bytes())
    assert cfg=={"common":{},"site":{"encryption_key":"fixture-only"}}
    rec=json.loads((backup/"recovery.json").read_bytes())
    assert rec=={"target":receipt["target"],"fixture":True}
    with gzip.open(backup/"database.sql.gz","rb") as f:
        raw=f.read(2*1024*1024+1)
    assert 0<len(raw)<=2*1024*1024
    assert b"INSERT INTO" in raw
    label="restore-"+os.environ["GITHUB_RUN_ID"]
    name="ccpc-"+label
    cid=call(*base,"run","-d","--restart=no","--network","none","--name",name,
             "--label","ccpc.fixture="+label,"--tmpfs","/var/lib/mysql",
             "-e","MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1",image,timeout=120).stdout.decode().strip()
    assert re.fullmatch("[0-9a-f]{64}",cid) and cid!=source_id
    def inspect():
        o=json.loads(call(*base,"inspect",cid).stdout)[0]
        assert o["Id"]==cid and o["Name"]=="/"+name and o["Image"]==image
        assert o["Config"]["Labels"]["ccpc.fixture"]==label
        assert o["HostConfig"]["NetworkMode"]=="none" and not o["HostConfig"].get("PortBindings")
        assert all(m["Type"]=="tmpfs" for m in o["Mounts"])
        return o
    try:
        inspect()
        client=base+("exec","-i",cid,"mariadb","--no-defaults","--protocol=socket","-uroot",
                     "--skip-reconnect","--batch","--skip-column-names","--unbuffered")
        def sql(statement,check=True):
            return call(*client,"-e",statement,check=check,timeout=15)
        await_fixture(call,base,cid,sql)
        assert sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='ccpc_fixture'").stdout.strip()==b"0"
        inspect()
        imported=subprocess.run(client,input=raw,capture_output=True,timeout=30)
        assert imported.returncode==0,"Synthetic SQL import failed"
        assert sql("SELECT id FROM ccpc_fixture.proof ORDER BY id").stdout.strip()==b"1"
        assert sql("SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS WHERE TABLE_SCHEMA='ccpc_fixture' AND TABLE_NAME='proof' AND CONSTRAINT_TYPE='PRIMARY KEY'").stdout.strip()==b"1"
        duplicate=sql("INSERT INTO ccpc_fixture.proof VALUES(1)",False)
        assert duplicate.returncode!=0 and b"ERROR 1062" in duplicate.stderr
        assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"1"
        inspect()
        assert verify(backup,receipt["target"],receipt["manifest"])==receipt
        print("PASS: Actual fresh isolated MariaDB restore from verified native backup copy, primary key and duplicate protection, both attachment bytes and config preserved",flush=True)
    finally:
        inspect()
        call(*base,"rm","-f","-v",cid)
