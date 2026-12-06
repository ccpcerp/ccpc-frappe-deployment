"""Bounded read-only observation of enrolled process file writers.

Inspect every visible thread's fd table and maps for the exact enrolled
filesystem device, including unlinked files and raw block device handles.
No writer termination, permission changes or automatic process enrollment.
A clean observation is NOT a complete inventory, continuous fencing, proof
against async/kernel/remote writers, or authority to admit traffic.
"""
import os
import re
import stat
import time
from pathlib import Path
from boot_identity import digest
from filesystem_release import verify as verify_filesystem
from storage_identity import process_identity

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def device_pair(s):
    return (os.major(s),os.minor(s))

def flags(text):
    rows=[x.split() for x in text.splitlines() if x.startswith("flags:")]
    need(len(rows)==1 and len(rows[0])==2 and re.fullmatch("[0-7]+",rows[0][1]),
         "Unverified fd flags")
    return int(rows[0][1],8)

def writable(s,flag,target):
    if flag&os.O_ACCMODE==os.O_RDONLY or flag&os.O_PATH:
        return False
    return device_pair(s.st_dev)==target or (
        stat.S_ISBLK(s.st_mode) and device_pair(s.st_rdev)==target)

def shared_maps(text,target):
    count=0
    for line in text.splitlines():
        fields=line.split(None,5)
        need(len(fields)>=5 and re.fullmatch("[0-9a-f]+-[0-9a-f]+",fields[0]) and
             re.fullmatch("[r-][w-][x-][sp]",fields[1]) and
             re.fullmatch("[0-9a-f]+:[0-9a-f]+",fields[3]) and fields[4].isdigit(),
             "Unverified process maps")
        pair=tuple(int(x,16) for x in fields[3].split(":"))
        if pair==target and fields[1][1]=="w" and fields[1][3]=="s":
            count+=1
    return count

def entries(path,limit):
    names=os.listdir(path)
    need(len(names)<=limit and all(x.isascii() and x.isdigit() for x in names),
         "Process inventory exceeds reviewed bound")
    return sorted(names,key=int)

def fd_identity(s):
    return (s.st_dev,s.st_ino,s.st_mode,s.st_rdev)

def check_thread(task,target,deadline):
    def bound():
        need(time.monotonic()<deadline,"Writer observation deadline exceeded")
    tid=int(task.name)
    identity=process_identity(tid)
    names=entries(task/"fd",4096)
    writers=0
    for name in names:
        bound()
        fd=task/"fd"/name
        info=task/"fdinfo"/name
        before=fd.stat()
        flag=flags(info.read_text())
        need(fd_identity(fd.stat())==fd_identity(before) and
             flags(info.read_text())==flag,"Descriptor changed during observation")
        writers+=int(writable(before,flag,target))
    bound()
    with (task/"maps").open() as f:
        text=f.read(4*1024*1024+1)
    need(len(text)<=4*1024*1024,"Process maps exceed reviewed bound")
    mapped=shared_maps(text,target)
    need(entries(task/"fd",4096)==names and process_identity(tid)==identity,
         "Thread descriptor inventory changed")
    return (identity,writers,mapped)

def observe(identities,target,deadline):
    result=[]
    for ident in identities:
        need(time.monotonic()<deadline,"Writer observation deadline exceeded")
        pid=ident[0]
        need(pid!=os.getpid() and list(process_identity(pid))==ident,
             "Observer or changed process in writer inventory")
        task=Path("/proc")/str(pid)/"task"
        threads=entries(task,128)
        need(bool(threads),"Missing thread inventory")
        observed=tuple(check_thread(task/t,target,deadline) for t in threads)
        need(entries(task,128)==threads and list(process_identity(pid))==ident,
             "Process thread inventory changed")
        result.append((tuple(ident),observed))
    return tuple(result)

def verify(scope,pin,filesystem,filesystem_pin,*,synthetic=False):
    """Check exact caller-enrolled processes in two stable observations.
    Caller independently authenticates both pins and complete process roles.
    Any inaccessible/transient procfs entry or detected writer is a HOLD.
    """
    need(type(scope) is dict and set(scope)=={"schema","filesystem","processes"} and
         type(scope["schema"]) is int and scope["schema"]==1 and
         isinstance(pin,str) and re.fullmatch("[0-9a-f]{64}",pin) and digest(scope)==pin and
         scope["filesystem"]==filesystem_pin,"Writer scope pin mismatch")
    identities=scope["processes"]
    need(type(identities) is list and 0<len(identities)<=32 and
         all(type(x) is list and len(x)==4 and
             all(type(v) is int and v>0 for v in x) for x in identities) and
         identities==sorted(identities) and len({x[0] for x in identities})==len(identities),
         "Incomplete or duplicate writer inventory")
    verify_filesystem(filesystem,filesystem_pin,synthetic=synthetic)
    target=tuple(int(x) for x in filesystem["device"].split(":"))
    deadline=time.monotonic()+10
    first=observe(identities,target,deadline)
    second=observe(identities,target,deadline)
    need(first==second and time.monotonic()<deadline,"Writer observations changed")
    need(all(not fd and not maps for _,threads in first for _,fd,maps in threads),
         "Writable descriptor or shared writable mapping present")
    verify_filesystem(filesystem,filesystem_pin,synthetic=synthetic)
    need(digest(scope)==pin,"Writer scope changed")
    return {"schema":1,"scope":pin,"enrolled_processes_observed":len(first),
            "writable_handles_absent_in_observations":True,
            "complete_writer_inventory_verified":False,
            "writers_independently_excluded":False,"all_barriers_clear":False,
            "authorized":False}
