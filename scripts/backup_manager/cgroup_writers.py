"""Read-only exact cgroup-v2 leaf membership, review only.
An independent reviewer authenticates all relevant leaf roles and identities.
No automatic enrollment, migration, freezer, signal or cgroup writes.
Leaf membership is not host-wide writer exclusion.
"""
import re
import stat
from pathlib import Path
from boot_evidence import BOOT_ID,kernel_boot_id
from boot_identity import digest
from attachment_write_barrier import parse_mountinfo
from storage_identity import process_identity
from writer_observation import verify as verify_writers

ROOT=Path("/sys/fs/cgroup")

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def positive(x):
    return type(x) is int and x>0

def group_path(value):
    need(isinstance(value,str) and re.fullmatch(r"/[A-Za-z0-9_.@:-]+(?:/[A-Za-z0-9_.@:-]+){0,15}",value)
         and all(x not in (".","..") for x in value.split("/")),
         "Invalid enrolled cgroup path")
    return ROOT/value[1:]

def ids(raw):
    lines=raw.splitlines()
    need(len(lines)<=128 and all(re.fullmatch(r"[1-9][0-9]*",x) for x in lines),
         "Invalid cgroup process inventory")
    out=sorted(int(x) for x in lines)
    need(len(out)==len(set(out)),"Duplicate cgroup process")
    return out

def node_identity(path):
    st=path.lstat()
    need(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022
         and path.resolve(strict=True)==path,"Unsafe cgroup directory")
    return [st.st_dev,st.st_ino]

def hierarchy():
    rows=parse_mountinfo(Path("/proc/self/mountinfo").read_text())
    found=[x for x in rows if x.point==ROOT]
    need(len(found)==1 and found[0].root==Path("/") and found[0].fstype=="cgroup2",
         "Expected host cgroup-v2 hierarchy")
    need((ROOT/"cgroup.controllers").is_file(),"Cgroup-v2 controller evidence unavailable")
    return node_identity(ROOT)

def observe_leaf(group):
    path=group_path(group)
    identity=node_identity(path)
    def inventory():
        need(not any(stat.S_ISDIR(x.lstat().st_mode) or x.is_symlink()
                     for x in path.iterdir()),"Nested or aliased cgroup not supported")
        need((path/"cgroup.type").read_text().strip()=="domain","Non-domain cgroup")
        return ids((path/"cgroup.procs").read_text())
    members=inventory()
    need(bool(members),"Enrolled cgroup empty")
    evidence=[]
    for pid in members:
        ident=list(process_identity(pid))
        need((Path("/proc")/str(pid)/"cgroup").read_text().splitlines()==["0::"+group],
             "Process cgroup changed")
        need(list(process_identity(pid))==ident,"Process identity changed")
        evidence.append(ident)
    need(inventory()==members and node_identity(path)==identity,
         "Cgroup membership changed during observation")
    return {"path":group,"identity":identity,"processes":evidence}

def validate(scope,pin):
    need(type(scope) is dict and set(scope)=={"schema","boot_id","hierarchy","filesystem","groups"}
         and type(scope["schema"]) is int and scope["schema"]==1
         and isinstance(pin,str) and re.fullmatch("[0-9a-f]{64}",pin) and digest(scope)==pin,
         "Cgroup scope pin mismatch")
    need(isinstance(scope["boot_id"],str) and re.fullmatch(BOOT_ID,scope["boot_id"])
         and isinstance(scope["filesystem"],str) and re.fullmatch("[0-9a-f]{64}",scope["filesystem"])
         and type(scope["hierarchy"]) is list and len(scope["hierarchy"])==2
         and all(positive(x) for x in scope["hierarchy"]),"Invalid hierarchy scope")
    groups=scope["groups"]
    need(type(groups) is list and 0<len(groups)<=32,"Incomplete cgroup inventory")
    paths=[]
    processes=[]
    for g in groups:
        need(type(g) is dict and set(g)=={"path","identity","processes"},"Invalid cgroup receipt")
        paths.append(group_path(g["path"]))
        need(type(g["identity"]) is list and len(g["identity"])==2 and
             all(positive(x) for x in g["identity"]),"Invalid cgroup identity")
        ps=g["processes"]
        need(type(ps) is list and 0<len(ps)<=128 and all(type(x) is list and len(x)==4
             and all(positive(v) for v in x) for x in ps) and ps==sorted(ps),
             "Invalid enrolled cgroup process list")
        processes.extend(ps)
    need(paths==sorted(set(paths)) and
         not any(a in b.parents for a in paths for b in paths if a!=b),
         "Overlapping or unordered cgroup inventory")
    need(len(processes)<=32 and len({x[0] for x in processes})==len(processes),
         "Duplicate or oversized process inventory")
    return sorted(processes)

def verify(scope,pin):
    processes=validate(scope,pin)
    for _ in range(2):
        need(kernel_boot_id()==scope["boot_id"] and hierarchy()==scope["hierarchy"],
             "Cgroup boot or hierarchy changed")
        actual=[observe_leaf(g["path"]) for g in scope["groups"]]
        need(actual==scope["groups"] and digest(scope)==pin,
             "Enrolled cgroup membership or identity changed")
    return {"schema":1,"scope":pin,"groups_observed":len(scope["groups"]),
            "processes_observed":len(processes),"enrolled_leaf_membership_verified":True,
            "complete_writer_inventory_verified":False,"authorized":False}

def verify_group_writers(scope,pin,filesystem,filesystem_pin,*,synthetic=False):
    """Require the exact independently pinned leaf inventory around writer scans."""
    processes=validate(scope,pin)
    need(scope["filesystem"]==filesystem_pin,"Wrong filesystem scope")
    verify(scope,pin)
    writer_scope={"schema":1,"filesystem":filesystem_pin,"processes":processes}
    result=verify_writers(writer_scope,digest(writer_scope),filesystem,filesystem_pin,
                          synthetic=synthetic)
    verify(scope,pin)
    result["enrolled_leaf_membership_verified"]=True
    result["cgroup_scope"]=pin
    return result
