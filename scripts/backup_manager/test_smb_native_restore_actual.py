"""Hosted-only native SQL generation and restore from isolated encrypted SMB.

No live source, credentials or production database. Docker access is solely to
the disposable hosted runner's fixed local socket; both DBs have no network.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
from backup_set import FILES,verify
from capture_local import produce,syncdir
from publish_nas import copy_file
from fixture_db_ready import await_fixture
from db_write_barrier import GlobalReadLock
from test_restore_capture_actual import exercise

BASE=("docker","--host","unix:///var/run/docker.sock")

def call(*args,timeout=30,check=True):
    return subprocess.run(args,capture_output=True,timeout=timeout,check=check)

@contextmanager
def capture(root,site,target):
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert Path("/proc/self/ns/net").readlink()!=Path("/proc/1/ns/net").readlink()
    run=os.environ["GITHUB_RUN_ID"]
    assert run.isdigit()
    image=call(*BASE,"image","inspect","--format","{{.Id}}","mariadb:11.8").stdout.decode().strip()
    assert re.fullmatch("sha256:[0-9a-f]{64}",image)
    label="smb-source-"+run
    name="ccpc-"+label
    cid=call(*BASE,"run","--pull=never","-d","--restart=no","--network","none","--name",name,
             "--label","ccpc.fixture="+label,"--tmpfs","/var/lib/mysql",
             "-e","MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1",image,timeout=120).stdout.decode().strip()
    assert re.fullmatch("[0-9a-f]{64}",cid)
    def inspect():
        o=json.loads(call(*BASE,"inspect",cid).stdout)[0]
        assert o["Id"]==cid and o["Name"]=="/"+name and o["Image"]==image
        assert o["Config"]["Labels"]["ccpc.fixture"]==label
        assert o["HostConfig"]["NetworkMode"]=="none" and not o["HostConfig"].get("PortBindings")
        assert all(m["Type"]=="tmpfs" for m in o["Mounts"])
    try:
        inspect()
        client=BASE+("exec","-i",cid,"mariadb","--no-defaults","--protocol=socket","-uroot",
                     "--skip-reconnect","--batch","--skip-column-names","--unbuffered")
        def sql(statement,check=True):
            return call(*client,"-e",statement,check=check,timeout=15)
        await_fixture(call,BASE,cid,sql)
        sql("CREATE DATABASE ccpc_fixture; CREATE TABLE ccpc_fixture.proof (id INT PRIMARY KEY); INSERT INTO ccpc_fixture.proof VALUES(1)")
        def dump(path):
            data=call(*BASE,"exec",cid,"mariadb-dump","--no-defaults","--protocol=socket","-uroot",
                      "--skip-lock-tables","--quick","--routines","--events","--triggers",
                      "--databases","ccpc_fixture",timeout=20).stdout
            assert b"INSERT INTO" in data
            path.write_bytes(data)
        with GlobalReadLock(client) as lock:
            # Same actual DB lock as integrated capture; attachments are
            # exclusively owned synthetic files, not a live filesystem barrier.
            local,receipt=produce(root,site,target,"daily",{"target":target,"fixture":True},
                                  lock.check,dump,verify)
        yield cid,image,local,receipt
        assert sql("SELECT id FROM ccpc_fixture.proof").stdout.strip()==b"1"
        assert verify(local,target)==receipt
    finally:
        inspect()
        call(*BASE,"rm","-f","-v",cid)

def retrieve(mount,guard,receipt,destination):
    """Copy only exact verified set from fresh RO lifetime; verify after unmount."""
    assert not destination.exists()
    destination.mkdir(mode=0o700)
    with mount("ro") as remote:
        identity=guard(remote,"ro")
        source=remote/receipt["run_id"]
        assert verify(source,receipt["target"],receipt["manifest"])==receipt
        for name in sorted(FILES|{"manifest.json","COMPLETE"}):
            assert guard(remote,"ro")==identity
            copy_file(source/name,destination/name)
        assert guard(remote,"ro")==identity
        assert verify(source,receipt["target"],receipt["manifest"])==receipt
        syncdir(destination)
    assert verify(destination,receipt["target"],receipt["manifest"])==receipt

def restore(cid,image,copy,receipt,destination):
    exercise(call,BASE,cid,image,copy,receipt,destination)
