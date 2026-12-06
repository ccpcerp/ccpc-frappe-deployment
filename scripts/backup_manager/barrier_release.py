"""Independent read-only MariaDB lock-session release observation.

Review only: exact socket-root client inside the pinned running DB container.
No arbitrary SQL, credential handling, kill, write probe or reconnection.
A missing specific lock session is NOT proof that another session has not
taken a lock, that the application has no writers, or that all barriers clear.
An optional strict processlist quiet observation excludes every other visible
session, including event/background sessions; it is not continuous exclusion.
Production socket authentication, complete privilege/daemon custody and
writer fencing must be established separately before use.
"""
import re
import stat
from pathlib import Path
from boot_evidence import BOOT_ID,kernel_boot_id
from boot_identity import digest,profile
from runtime_inspector import docker_rows,command

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def valid(scope,pin):
    need(type(scope) is dict and set(scope)=={"schema","container","profile","boot_id",
         "pid","started_at","connection_id"} and type(scope["schema"]) is int
         and scope["schema"]==1 and isinstance(pin,str) and re.fullmatch("[0-9a-f]{64}",pin)
         and digest(scope)==pin,"DB release scope mismatch")
    for k in ("container","profile"):
        need(isinstance(scope[k],str) and re.fullmatch("[0-9a-f]{64}",scope[k]),
             "Invalid DB identity")
    need(isinstance(scope["boot_id"],str) and re.fullmatch(BOOT_ID,scope["boot_id"])
         and type(scope["pid"]) is int and scope["pid"]>1
         and isinstance(scope["started_at"],str)
         and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z",scope["started_at"])
         and not scope["started_at"].startswith("0001-")
         and type(scope["connection_id"]) is int and 0<scope["connection_id"]<2**64,
         "Invalid DB release epoch")

def socket_identity():
    s=Path("/run/docker.sock").lstat()
    need(stat.S_ISSOCK(s.st_mode) and s.st_uid==0 and not s.st_mode&0o002,
         "Untrusted Docker socket")
    return (s.st_dev,s.st_ino,s.st_uid,s.st_gid)

def db_epoch(scope):
    cid=scope["container"]
    obj=docker_rows("container",(cid,))[cid]
    s=obj["State"]
    need(kernel_boot_id()==scope["boot_id"] and profile(obj,cid,True)==scope["profile"]
         and s["Pid"]==scope["pid"] and s["StartedAt"]==scope["started_at"],
         "DB release epoch changed")
    return (s["Pid"],s["StartedAt"])

def query(cid,connection):
    # Exact integer interpolated only after validation. No business row reads.
    sql=("SELECT CURRENT_USER(),CONNECTION_ID(),"
         "(SELECT COUNT(*) FROM information_schema.USER_PRIVILEGES "
         "WHERE GRANTEE=CONCAT(CHAR(39),'root',CHAR(39),'@',CHAR(39),'localhost',CHAR(39)) "
         "AND PRIVILEGE_TYPE='PROCESS'),"
         "COALESCE(SUM(ID="+str(connection)+"),0),"
         "COALESCE(SUM(ID=CONNECTION_ID()),0),COUNT(*) "
         "FROM information_schema.PROCESSLIST")
    return command(("/usr/bin/docker","--host","unix:///run/docker.sock","exec",cid,
                    "mariadb","--no-defaults","--protocol=socket","--user=root",
                    "--skip-reconnect","--batch","--skip-column-names","--unbuffered",
                    "--execute="+sql))

def classify(raw,connection,quiet):
    need(type(raw) is bytes and len(raw)<=256,"Invalid DB release response")
    m=re.fullmatch(rb"root@localhost\t([1-9][0-9]*)\t([0-9]+)\t([0-9]+)\t([0-9]+)\t([0-9]+)\n",raw)
    need(m is not None,"Unexpected observer identity or result")
    observer,privilege,target,own,total=map(int,m.groups())
    need(observer!=connection and privilege==1 and own==1 and total>=1 and target<=total-1,
         "Observer visibility or identity unverified")
    need(target==0,"Exact DB lock session still present")
    if quiet:
        need(total==1,"Other database sessions present")

def verify_db_release(scope,pin,*,quiet=False):
    """Two independent observations bracketed by exact DB runtime checks.
    No release authority, live writer exclusion, or all-barriers clearance.
    """
    valid(scope,pin)
    need(type(quiet) is bool,"Invalid quiet observation request")
    endpoint=socket_identity()
    epoch=db_epoch(scope)
    for _ in range(2):
        classify(query(scope["container"],scope["connection_id"]),scope["connection_id"],quiet)
        need(socket_identity()==endpoint and db_epoch(scope)==epoch and digest(scope)==pin,
             "DB release observation changed")
    return {"schema":1,"scope":pin,"specific_session_absent":True,
            "strict_quiet_observed":quiet,"all_barriers_clear":False,
            "writers_independently_excluded":False,"authorized":False}
