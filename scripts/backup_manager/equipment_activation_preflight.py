#!/usr/bin/env python3
"""Read-only production activation preflight. No ingress hold, image start,
metadata update, NAS operation, import or enrollment.
"""
import hashlib
import os
from pathlib import Path
import stat
import sys

ADMISSION="5106dfdf8c4009177c96c17df0dd6c726c2fb14c"
SUCCESSOR="c524acd017f294fb925aa69e2cb0d633fcf8c10c"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def pinned(path,blob):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=1024*1024,"Unsafe source file")
        data=f.read(1024*1024+1)
    need(len(data)==st.st_size and hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()==blob,"Source pin mismatch")
    env={"__name__":"preflight_library","__file__":str(path)}
    exec(compile(data,str(path),"exec"),env)
    return env

def main():
    need(len(sys.argv)==9 and sys.flags.isolated and sys.dont_write_bytecode
         and os.geteuid()==0 and os.environ.get("SUDO_USER")=="ccpcadmin","Wrong preflight scope")
    admission,successor,final,recovered,review,launcher,manifest_review,csv=sys.argv[1:]
    a=pinned(admission,ADMISSION)
    s=pinned(successor,SUCCESSOR)
    lib,old,epoch,env,m=a["prepare"](final,recovered,review,launcher)
    sc=m["service_control"];t=m["active_target"]
    with sc.exclusive_lock(sc.LOCK):
        record,backup,profiles=a["admit"](lib,old,epoch,env,m)
        before=s["before"](t,sc,record)
        print("PASS: Exact live predecessor, two verified backup sets and staged candidate",flush=True)
        print("PASS: Successor baseline and all original container profiles",flush=True)
        rows=a["manifest_review"](manifest_review,csv,record)
        need(len(rows)==111,"Wrong manifest")
        files=a["files_match"](record,backup)
        print("CONFIGURATION VS FRESH BACKUP:","MATCH" if files["configuration"] else "DIFFERENT",flush=True)
        print("PUBLIC ATTACHMENTS VS FRESH BACKUP:","MATCH" if files["public"] else "DIFFERENT",flush=True)
        print("PRIVATE ATTACHMENTS VS FRESH BACKUP:","MATCH" if files["private"] else "DIFFERENT",flush=True)
        lib["active"](m,record)
        need(s["before"](t,sc,record)==before,"Original runtime changed during review")
        print("PASS: No existing container or volume identity change",flush=True)
        print("BASELINE SHA256:",s["digest"](before),flush=True)
        need(all(files.values()),"Files or configuration differ from fresh backup")
        print("PASS: Read only production activation preflight",flush=True)
        print("HOLD: Held SQL comparison and activation not executed",flush=True)

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        print("HOLD: Read only preflight no deployment or import",flush=True)
        sys.exit(1)
