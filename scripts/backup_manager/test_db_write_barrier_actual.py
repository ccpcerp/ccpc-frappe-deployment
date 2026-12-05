"""Hosted CI only: actual synthetic MariaDB writer exclusion.
No server connection beyond a new network-none container, no real data.
"""
import os
import re
import subprocess
import time
from db_write_barrier import GlobalReadLock, BarrierError


def call(*a,timeout=20,check=True):
    return subprocess.run(a,capture_output=True,timeout=timeout,check=check)


def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.environ["GITHUB_RUN_ID"].isdigit()
    name="ccpc-lock-ci-"+os.environ["GITHUB_RUN_ID"]
    base=("docker","--host","unix:///var/run/docker.sock")
    cid=call(*base,"run","-d","--network","none","--name",name,"--label","ccpc.fixture=db-write-barrier",
             "--tmpfs","/var/lib/mysql","-e","MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1","mariadb:11.8",
             timeout=120).stdout.decode().strip()
    assert re.fullmatch("[0-9a-f]{64}",cid)
    import json
    o=json.loads(call(*base,"inspect",cid).stdout)[0]
    assert o["Id"]==cid and o["Name"]=="/"+name and o["Config"]["Labels"]["ccpc.fixture"]=="db-write-barrier"
    assert o["HostConfig"]["NetworkMode"]=="none" and not o["HostConfig"].get("PortBindings")
    assert all(m["Type"]=="tmpfs" for m in o["Mounts"])
    client=base+("exec","-i",cid,"mariadb","--protocol=socket","-uroot","--skip-reconnect",
                 "--batch","--skip-column-names","--unbuffered")
    def sql(statement,check=True):
        return call(*client,"-e",statement,check=check,timeout=15)
    end=time.monotonic()+60
    while True:
        r=sql("SELECT 1",False)
        if r.returncode==0 and r.stdout.strip()==b"1":
            # Ensure final server, not the entrypoint's transient init server.
            p=call(*base,"exec",cid,"sh","-c","cat /proc/1/comm").stdout.strip()
            if p==b"mariadbd":
                break
        if time.monotonic()>=end:
            raise RuntimeError("Synthetic server readiness timeout")
        time.sleep(1)
    print("Synthetic MariaDB image:",o["Image"],"version:",sql("SELECT VERSION()").stdout.decode().strip(),flush=True)
    sql("CREATE DATABASE ccpc_fixture; CREATE TABLE ccpc_fixture.proof (id INT PRIMARY KEY); INSERT INTO ccpc_fixture.proof VALUES(1)")
    with GlobalReadLock(client) as lock:
        lock.check()
        for write in ("INSERT INTO ccpc_fixture.proof VALUES(2)",
                      "CREATE TABLE ccpc_fixture.blocked (id INT)"):
            r=sql("SET SESSION lock_wait_timeout=1; "+write,False)
            assert r.returncode!=0 and b"ERROR 1205" in r.stderr, "Writer was not blocked by expected lock timeout"
        assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"1"
        dump=call(*base,"exec",cid,"mariadb-dump","--protocol=socket","-uroot","--skip-lock-tables",
                  "--quick","--routines","--events","--triggers","--databases","ccpc_fixture",timeout=15)
        assert b"INSERT INTO" in dump.stdout
        lock.check()
        print("PASS: Held global read lock blocked actual DML/DDL; native read dump succeeded",flush=True)
    assert lock.released
    sql("INSERT INTO ccpc_fixture.proof VALUES(2)")
    assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"2"
    print("PASS: Explicit same-session release restored writing",flush=True)
    lost=GlobalReadLock(client).acquire()
    try:
        sql("KILL CONNECTION "+str(lost.connection_id))
        try:
            lost.check()
        except (BarrierError,OSError):
            pass
        else:
            raise AssertionError("Lost session was accepted")
        assert not lost.held and not lost.released
    finally:
        lost.abort()
    sql("INSERT INTO ccpc_fixture.proof VALUES(3)")
    assert sql("SELECT COUNT(*) FROM ccpc_fixture.proof").stdout.strip()==b"3"
    print("PASS: Killed synthetic lock session rejected, writer restored; no reconnect",flush=True)
    # Explicit TERM only to this exact disposable fixture; hosted VM is ephemeral.
    call(*base,"kill","--signal=TERM",cid)
    end=time.monotonic()+30
    while time.monotonic()<end:
        s=json.loads(call(*base,"inspect",cid).stdout)[0]["State"]
        if not s["Running"]:
            assert not s["OOMKilled"] and s["ExitCode"] in (0,143)
            print("PASS: Synthetic database stopped",flush=True)
            return
        time.sleep(1)
    raise RuntimeError("Synthetic database exit timeout")


if __name__=="__main__":
    main()
