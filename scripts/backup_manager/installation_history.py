"""Durable initial installation history, REVIEW ONLY.

The trusted controller must independently retain the latest anchor outside
this journal, before any corresponding irreversible action. A crash between
append and external anchor acknowledgment is a HOLD, never an automatic
retry. Hashes are integrity checks, not protection against a privileged
actor who can replace BOTH the journal and external anchor. No live installer,
external anchor storage, phase evidence provider or deployment authority.
"""
import json
import os
import re
import stat
from pathlib import Path
from capture_local import syncdir
from hold_resume import exclusive_lock
from sites_storage_review import INSTALL_PHASES,installation_review,review_digest

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def canonical(p):
    need(isinstance(p,str) and Path(p).is_absolute() and str(Path(p))==p
         and Path(p).resolve()==Path(p) and p!="/","Unsafe installation custody path")
    return Path(p)

def hex64(v):
    return isinstance(v,str) and re.fullmatch("[0-9a-f]{64}",v) is not None

def scope_paths(scope,pin):
    need(type(scope) is dict and set(scope)=={"schema","journal","lock","plan","attempt"}
         and type(scope["schema"]) is int and scope["schema"]==1
         and hex64(scope["plan"]) and hex64(scope["attempt"]) and hex64(pin)
         and review_digest(scope)==pin,"Installation custody scope mismatch")
    journal,lock=canonical(scope["journal"]),canonical(scope["lock"])
    reserved=(journal,*reversal_paths(journal),public_path(journal))
    need(not any(p==lock or p in lock.parents or lock in p.parents for p in reserved),
         "Overlapping installation custody paths")
    return journal,lock

def ident(s):
    return (s.st_dev,s.st_ino)

def private(s):
    need(stat.S_ISDIR(s.st_mode) and s.st_uid==os.geteuid()
         and stat.S_IMODE(s.st_mode)==0o700,"Nonprivate installation journal")
    return ident(s)

def reversal_paths(journal):
    """Fixed, discoverable siblings; never trust caller-selected marker paths."""
    return (journal.with_name(journal.name + ".reversal"),
            journal.with_name(journal.name + ".placeholder"))


def require_no_reversal(journal):
    """Fail on ANY entry, including a partial directory or dangling symlink.

    Caller holds the existing maintenance lock. Missing evidence is not
    proof of continuous writer exclusion or independent anchor custody.
    """
    private(journal.parent.lstat())
    for path in reversal_paths(journal):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise RuntimeError("Prior reversal attempt or occupied placeholder; HOLD")


def require_no_public(journal):
    private(journal.parent.lstat())
    need(not os.path.lexists(public_path(journal)),"Prior public attempt; HOLD no replay")


def encode(v):
    return (json.dumps(v,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()

def name(seq):
    return "%03d.json"%seq

def record(pin,seq,prev):
    return {"schema":1,"scope":pin,"seq":seq,"phase":INSTALL_PHASES[seq-1],"previous":prev}

def anchor(pin,identity,seq,head):
    return {"schema":1,"scope":pin,"device":identity[0],"inode":identity[1],"seq":seq,"head":head}

def read_at(fd,entry):
    with os.fdopen(os.open(entry,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd),"rb") as f:
        def check():
            s=os.fstat(f.fileno())
            need(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
                 and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1
                 and 0<s.st_size<=4096,"Unsafe installation marker")
            return (ident(s),s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        before=check()
        data=f.read(4097)
        need(len(data)==before[1] and check()==before,"Installation marker changed")
        return data

def scan(journal,pin):
    fd=os.open(journal,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        identity=private(os.fstat(fd))
        entries=sorted(os.listdir(fd))
        count=len(entries)
        need(1<=count<=len(INSTALL_PHASES) and entries==[name(i) for i in range(1,count+1)],
             "Incomplete or unexpected installation history")
        prev="0"*64
        data=[]
        for i,entry in enumerate(entries,1):
            raw=read_at(fd,entry)
            expected=record(pin,i,prev)
            need(raw==encode(expected),"Installation marker chain mismatch")
            prev=review_digest(expected)
            data.append(raw)
        need(sorted(os.listdir(fd))==entries and
             all(read_at(fd,n)==raw for n,raw in zip(entries,data)) and
             private(journal.lstat())==identity and journal.resolve()==journal,
             "Installation journal changed")
        return anchor(pin,identity,count,prev)
    finally:
        os.close(fd)

def matched(journal,pin,expected):
    observed=scan(journal,pin)
    need(type(expected) is dict and encode(expected)==encode(observed),
         "Installation anchor mismatch; HOLD reconcile, no replay")
    return observed

def write_marker(journal,pin,seq,previous,identity):
    fd=os.open(journal,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        need(private(os.fstat(fd))==identity and private(journal.lstat())==identity
             and sorted(os.listdir(fd))==[name(i) for i in range(1,seq)],
             "Installation journal replaced or advanced")
        raw=encode(record(pin,seq,previous))
        with os.fdopen(os.open(name(seq),os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,
                               0o600,dir_fd=fd),"wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)
    expected=anchor(pin,identity,seq,review_digest(record(pin,seq,previous)))
    return matched(journal,pin,expected)

def initialize(scope,pin):
    """Create only a NEW private review journal. Caller proves baseline."""
    journal,lock=scope_paths(scope,pin)
    with exclusive_lock(lock):
        private(journal.parent.lstat())
        require_no_reversal(journal)
        require_no_public(journal)
        journal.mkdir(mode=0o700)
        syncdir(journal.parent)
        return write_marker(journal,pin,1,"0"*64,private(journal.lstat()))

def advance(scope,pin,expected,phase):
    """Record exact next phase, no action. Caller independently proves phase
    evidence and acknowledges returned anchor BEFORE the associated action.
    An uncertain append/ack must not be retried or truncated.
    """
    journal,lock=scope_paths(scope,pin)
    with exclusive_lock(lock):
        require_no_reversal(journal)
        require_no_public(journal)
        current=matched(journal,pin,expected)
        require_no_reversal(journal)
        require_no_public(journal)
        seq=current["seq"]+1
        need(seq<=len(INSTALL_PHASES) and phase==INSTALL_PHASES[seq-1],
             "Invalid or duplicate installation transition")
        return write_marker(journal,pin,seq,current["head"],(current["device"],current["inode"]))

def inspect(scope,pin,expected):
    journal,lock=scope_paths(scope,pin)
    with exclusive_lock(lock):
        return matched(journal,pin,expected)

class NasAnchors:
    """Independent CIFS history anchors, library only, no production CLI.

    Uses only the separately provisioned installation-anchors share root.
    Caller holds the operational lock, runs NAS transport in a private
    mount namespace and independently authenticates scope and remote ACL/
    sole-writer custody. For host-namespace migration a separately reviewed
    synchronous worker/IPC boundary is still required. Never auto-create
    the class root, overwrite, delete, repair, or retry a consumed append.
    This stores installation phase anchors, not reversal receipts.
    """
    def __init__(self,scope,pin):
        from nas_mount import InstallationNasMount
        self.journal,self.lock=scope_paths(scope,pin)
        self.scope=scope
        self.pin=pin
        self.transport=InstallationNasMount()

    def _root(self,root,mode):
        need(scope_paths(self.scope,self.pin)==(self.journal,self.lock),
             "Anchor scope changed")
        identity=self.transport.assert_mount(root,mode)
        need(identity is not None and root.stat().st_dev!=self.journal.stat().st_dev,
             "Independent NAS device not established")
        return identity

    def _directory(self,root):
        return root/("install-"+self.pin)

    def _scan(self,directory):
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            s=os.fstat(fd)
            need(stat.S_ISDIR(s.st_mode) and s.st_dev==directory.parent.stat().st_dev
                 and stat.S_IMODE(s.st_mode)==0o700 and s.st_uid==os.geteuid(),
                 "Unsafe remote anchor directory")
            entries=sorted(os.listdir(fd))
            need(1<=len(entries)<=len(INSTALL_PHASES)
                 and entries==[name(i) for i in range(1,len(entries)+1)],
                 "Incomplete or unexpected remote anchor history")
            previous="0"*64
            identity=None
            last=None
            raws=[]
            for i,entry in enumerate(entries,1):
                raw=read_at(fd,entry)
                observed=json.loads(raw)
                need(type(observed) is dict and type(observed.get("device")) is int
                     and observed["device"]>=0 and type(observed.get("inode")) is int
                     and observed["inode"]>0,"Invalid remote anchor identity")
                if identity is None:
                    identity=(observed["device"],observed["inode"])
                previous=review_digest(record(self.pin,i,previous))
                last=anchor(self.pin,identity,i,previous)
                need(raw==encode(last),"Remote anchor chain mismatch")
                raws.append(raw)
            need(sorted(os.listdir(fd))==entries
                 and all(read_at(fd,n)==raw for n,raw in zip(entries,raws))
                 and ident(directory.lstat())==ident(s)
                 and directory.resolve()==directory,"Remote anchor directory changed")
            return last
        finally:
            os.close(fd)

    def read_latest(self):
        with self.transport.mount("ro") as root:
            identity=self._root(root,"ro")
            result=self._scan(self._directory(root))
            need(self._root(root,"ro")==identity,"Remote anchor mount changed")
        return result

    def acknowledge(self,value):
        # The journal lock belongs to the caller; do not recursively acquire.
        current=matched(self.journal,self.pin,value)
        seq=current["seq"]
        raw=encode(current)
        with self.transport.mount("rw") as root:
            identity=self._root(root,"rw")
            directory=self._directory(root)
            if seq==1:
                need(not os.path.lexists(directory),"Remote anchor attempt already present; HOLD")
                directory.mkdir(mode=0o700)
                syncdir(root)
            else:
                previous=self._scan(directory)
                expected=anchor(self.pin,(current["device"],current["inode"]),seq-1,
                                review_digest(record(self.pin,seq-1,
                                    self._previous_head(seq-2))))
                need(encode(previous)==encode(expected),"Remote anchor predecessor mismatch; HOLD")
            need(self._root(root,"rw")==identity,"Remote anchor mount changed")
            matched(self.journal,self.pin,current)
            fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                need(sorted(os.listdir(fd))==[name(i) for i in range(1,seq)],
                     "Remote anchor already present or incomplete; HOLD")
                with os.fdopen(os.open(name(seq),os.O_WRONLY|os.O_CREAT|os.O_EXCL|
                                       os.O_NOFOLLOW,0o600,dir_fd=fd),"wb") as out:
                    out.write(raw)
                    out.flush()
                    os.fsync(out.fileno())
                os.fsync(fd)
            finally:
                os.close(fd)
            need(encode(self._scan(directory))==raw
                 and self._root(root,"rw")==identity,"Remote anchor write mismatch")
        result=self.read_latest()
        need(encode(result)==raw,"Independent remote anchor readback mismatch")
        matched(self.journal,self.pin,current)
        return result

    def _public_directory(self,root):
        return root/("install-"+self.pin+".public")

    def _read_public(self,root,stage,expected):
        current=scan(self.journal,self.pin)
        need(self._scan(self._directory(root))==current,
             "Remote phase anchor differs from public custody")
        need(local_public_receipts(self.journal,self.pin,stage)==expected,
             "Local public custody changed")
        directory=self._public_directory(root)
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            s=os.fstat(fd)
            need(private(s)==private(directory.lstat())
                 and s.st_dev==root.stat().st_dev and directory.resolve()==directory,
                 "Unsafe remote public custody directory")
            entries=list(expected["receipts"])
            need(sorted(os.listdir(fd))==sorted(entries),"Incomplete remote public custody")
            need(all(read_at(fd,n)==encode(expected["receipts"][n]) for n in entries)
                 and sorted(os.listdir(fd))==sorted(entries)
                 and private(directory.lstat())==ident(s),
                 "Remote public receipt mismatch")
        finally:
            os.close(fd)
        need(local_public_receipts(self.journal,self.pin,stage)==expected,
             "Local public custody changed")
        return expected

    def read_public(self,stage):
        expected=local_public_receipts(self.journal,self.pin,stage)
        with self.transport.mount("ro") as root:
            identity=self._root(root,"ro")
            result=self._read_public(root,stage,expected)
            need(self._root(root,"ro")==identity,"Remote public mount changed")
        return result

    def acknowledge_public(self,stage):
        expected=local_public_receipts(self.journal,self.pin,stage)
        with self.transport.mount("rw") as root:
            identity=self._root(root,"rw")
            need(self._scan(self._directory(root))==scan(self.journal,self.pin),
                 "Remote phase anchor differs from public custody")
            directory=self._public_directory(root)
            if stage=="attempt":
                need(not os.path.lexists(directory),"Remote public attempt already present; HOLD")
                directory.mkdir(mode=0o700)
                syncdir(root)
                entry="001-attempted.json"
            else:
                entry="002-verified.json"
                fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                try:
                    s=os.fstat(fd)
                    need(private(s)==private(directory.lstat()) and s.st_dev==root.stat().st_dev
                         and directory.resolve()==directory
                         and sorted(os.listdir(fd))==["001-attempted.json"]
                         and read_at(fd,"001-attempted.json")==encode(expected["receipts"]["001-attempted.json"]),
                         "Remote public predecessor mismatch; HOLD")
                finally:
                    os.close(fd)
            need(self._root(root,"rw")==identity and
                 local_public_receipts(self.journal,self.pin,stage)==expected,
                 "Public custody changed before publication")
            public_marker(directory,entry,expected["receipts"][entry])
            need(self._read_public(root,stage,expected)==expected
                 and self._root(root,"rw")==identity,"Remote public custody write mismatch")
        need(self.read_public(stage)==expected,"Independent public receipt readback mismatch")
        return expected

    def _previous_head(self,count):
        previous="0"*64
        for seq in range(1,count+1):
            previous=review_digest(record(self.pin,seq,previous))
        return previous


def assert_inherited_lock(lock,fd):
    """Verify actual inherited exclusive flock and exact existing lock inode."""
    import fcntl
    need(type(fd) is int and fd>=0,"Missing inherited lock descriptor")
    s=os.fstat(fd)
    need(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
         and not s.st_mode&0o077 and s.st_nlink==1
         and ident(s)==ident(lock.lstat()),"Inherited lock identity mismatch")
    contender=os.open(lock,os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        need(ident(os.fstat(contender))==ident(s),"Maintenance lock replaced")
        try:
            fcntl.flock(contender,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise RuntimeError("Maintenance lock not held")
        # A different owner's lock cannot satisfy this descriptor check.
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    finally:
        os.close(contender)


class NasAnchorWorker:
    """Synchronous forked private-mount NAS adapter, review only.

    The caller owns the existing exclusive lock descriptor, has authenticated
    the exact loaded source package and operates a single-threaded controller.
    Child inherits that same open-file-description flock; no unlock or reacquire
    gap. Parent does not change its mount namespace. No daemon, retries, CLI
    or production permission. Timeout/child error is uncertain custody: HOLD.
    """
    def __init__(self,scope,pin,lock_fd,*,timeout=240):
        self.journal,self.lock=scope_paths(scope,pin)
        need(type(timeout) is int and 1<=timeout<=360,"Invalid NAS worker timeout")
        assert_inherited_lock(self.lock,lock_fd)
        self.scope,self.pin,self.fd,self.timeout=scope,pin,lock_fd,timeout
        self.failed=False

    def _invoke(self,op,value=None):
        import ctypes
        import select
        import signal
        import time
        from nas_mount import records
        need(not self.failed,"Prior uncertain NAS worker; HOLD")
        need(op in ("read","ack","public-attempt","public-complete","public-read") and os.geteuid()==0
             and len(os.listdir("/proc/self/task"))==1,
             "NAS worker requires root single-threaded controller")
        need(scope_paths(self.scope,self.pin)==(self.journal,self.lock),
             "NAS worker scope changed")
        assert_inherited_lock(self.lock,self.fd)
        if op=="ack":
            value=matched(self.journal,self.pin,value)
        if op.startswith("public-"):
            stage="attempt" if op=="public-attempt" else "complete"
            value=local_public_receipts(self.journal,self.pin,stage)
        parent=os.getpid()
        ns=os.readlink("/proc/self/ns/mnt")
        r,w=os.pipe2(os.O_CLOEXEC)
        pid=None
        reaped=False
        try:
            pid=os.fork()
            if pid==0:
                os.close(r)
                try:
                    os.setsid()
                    libc=ctypes.CDLL(None,use_errno=True)
                    # Die if the controller disappears; verify race at setup.
                    need(libc.prctl(1,signal.SIGKILL,0,0,0)==0
                         and os.getppid()==parent,"NAS worker parent lost")
                    need(libc.unshare(0x00020000)==0,"Private namespace creation failed")
                    # MS_REC | MS_PRIVATE; no host propagation.
                    libc.mount.argtypes=[ctypes.c_char_p,ctypes.c_char_p,ctypes.c_char_p,
                                         ctypes.c_ulong,ctypes.c_void_p]
                    need(libc.mount(None,b"/",None,16384|262144,None)==0,
                         "Private namespace propagation failed")
                    need(os.readlink("/proc/self/ns/mnt")!=ns and not any(
                        any(x.startswith(("shared:","master:","propagate_from:"))
                            for x in m["propagation"]) for m in records()),
                         "NAS worker namespace not private")
                    assert_inherited_lock(self.lock,self.fd)
                    custody=NasAnchors(self.scope,self.pin)
                    if op=="read":
                        result=custody.read_latest()
                    elif op=="ack":
                        result=custody.acknowledge(value)
                    elif op=="public-read":
                        result=custody.read_public(stage)
                    else:
                        result=custody.acknowledge_public(stage)
                    assert_inherited_lock(self.lock,self.fd)
                    need(os.getppid()==parent,"NAS worker parent lost")
                    raw=encode(result)
                    need(0<len(raw)<=4096,"Invalid NAS worker result")
                    need(os.write(w,raw)==len(raw),"NAS worker receipt truncated")
                    os.close(w)
                    os._exit(0)
                except BaseException:
                    # No secret-bearing tracebacks/child data on error.
                    os._exit(1)
            os.close(w)
            w=None
            end=time.monotonic()+self.timeout
            raw=b""
            while True:
                remaining=end-time.monotonic()
                need(remaining>0,"NAS worker timeout; HOLD")
                ready,_,_=select.select([r],[],[],remaining)
                need(bool(ready),"NAS worker timeout; HOLD")
                part=os.read(r,4097-len(raw))
                if not part:
                    break
                raw+=part
                need(len(raw)<=4096,"Oversized NAS worker receipt")
            while True:
                got,status=os.waitpid(pid,os.WNOHANG)
                if got:
                    reaped=True
                    break
                need(time.monotonic()<end,"NAS worker exit timeout; HOLD")
                time.sleep(.02)
            need(os.WIFEXITED(status) and os.WEXITSTATUS(status)==0,
                 "NAS worker failed; HOLD reconcile remote custody")
            result=json.loads(raw)
            need(type(result) is dict and encode(result)==raw and result.get("scope")==self.pin,
                 "Invalid NAS worker receipt")
            if op=="ack":
                need(encode(result)==encode(value),"NAS worker acknowledgment mismatch")
                matched(self.journal,self.pin,value)
            elif op.startswith("public-"):
                need(encode(result)==encode(value) and
                     local_public_receipts(self.journal,self.pin,stage)==value,
                     "NAS public custody acknowledgment mismatch")
            assert_inherited_lock(self.lock,self.fd)
            need(os.readlink("/proc/self/ns/mnt")==ns,"Controller mount namespace changed")
            return result
        except BaseException:
            self.failed=True
            if pid and not reaped:
                # Only the exact child/process group created by this invocation.
                try:
                    os.killpg(pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    os.kill(pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
                # Do not block indefinitely on uninterruptible CIFS I/O.
                # Child retains inherited flock until exit. No replay.
                until=time.monotonic()+2
                while time.monotonic()<until:
                    got,_=os.waitpid(pid,os.WNOHANG)
                    if got:
                        break
                    time.sleep(.02)
            raise
        finally:
            os.close(r)
            if w is not None:
                os.close(w)

    def read_latest(self):
        return self._invoke("read")

    def acknowledge(self,value):
        return self._invoke("ack",value)

    def acknowledge_public_attempt(self):
        return self._invoke("public-attempt")

    def acknowledge_public_complete(self):
        return self._invoke("public-complete")

    def read_public_complete(self):
        return self._invoke("public-read")


def first_write(scope,pin,authorization,authorization_pin,*,read_anchor=None,
                acknowledge=None,verify_pre_start=None,start_apps=None,verify_started=None,
                hold_on_failure,nas_custody=False,startup=None,plan=None):
    """One-shot first-write coordination, NOT a live startup adapter.

    The separately authorized scope binds exact history and latest phase4.
    Trusted callbacks must independently authenticate current remote anchor
    custody, all-app hold, block/mount/daemon views and continuous exclusion
    of other writers; start_apps must guard each app start and verify its
    actual mount, health and held ingress. All callbacks execute under the
    existing lock and must not acquire it again. No public ingress opening.
    After phase5 exists, never retry this function or restore stale original.
    Schema2 additionally pins the exact MigrationAppStartup scope and plan,
    and rechecks independent phase5 custody before each app start. Schema1
    remains a callback-only review fixture contract.
    A process kill after starting requires external hold/reconciliation.
    """
    journal,lock=scope_paths(scope,pin)
    need(type(authorization) is dict and type(authorization.get("schema")) is int
         and authorization["schema"] in (1,2)
         and set(authorization)==({"schema","history","latest","attempt"}
             | ({"startup"} if authorization["schema"]==2 else set()))
         and authorization["history"]==pin and hex64(authorization["attempt"])
         and hex64(authorization_pin) and review_digest(authorization)==authorization_pin
         and type(authorization["latest"]) is dict
         and type(authorization["latest"].get("seq")) is int
         and authorization["latest"]["seq"]==4,
         "First-write authorization scope mismatch")
    if authorization["schema"]==2:
        from runtime_binding import MigrationAppStartup
        need(type(startup) is MigrationAppStartup
             and hex64(authorization["startup"])
             and startup.pin==authorization["startup"]
             and review_digest(startup.scope)==startup.pin
             and type(plan) is dict and review_digest(plan)==scope["plan"]
             and all(startup.scope[k]==plan[k] for k in ("sites","device","protected"))
             and all(f is None for f in (verify_pre_start,start_apps,verify_started)),
             "First-write startup binding mismatch")
        verify_pre_start=startup.pre_start
        verify_started=startup.verify_started
    else:
        need(startup is None and plan is None,"Unexpected unbound startup provider")
    need(all(callable(f) for f in (verify_pre_start,verify_started,hold_on_failure))
         and (authorization["schema"]==2 or callable(start_apps))
         and type(nas_custody) is bool
         and ((nas_custody and read_anchor is None and acknowledge is None)
              or (not nas_custody and callable(read_anchor) and callable(acknowledge))),
         "Missing or conflicting first-write adapter")
    expected=json.loads(encode(authorization["latest"]))
    with exclusive_lock(lock) as lock_fd:
        if nas_custody:
            worker=NasAnchorWorker(scope,pin,lock_fd)
            read_anchor,acknowledge=worker.read_latest,worker.acknowledge
        lock_id=ident(lock.lstat())
        parent_id=private(journal.parent.lstat())
        current=expected
        def guard():
            need(review_digest(scope)==pin and review_digest(authorization)==authorization_pin
                 and (startup is None or
                      (startup.pin==authorization["startup"] and
                       review_digest(startup.scope)==startup.pin and
                       review_digest(plan)==scope["plan"]))
                 and ident(lock.lstat())==lock_id
                 and private(journal.parent.lstat())==parent_id
                 and journal.parent.resolve()==journal.parent,
                 "First-write custody changed")
            require_no_reversal(journal)
            require_no_public(journal)
            matched(journal,pin,current)
            observed=read_anchor()
            need(type(observed) is dict and encode(observed)==encode(current),
                 "Independent latest anchor mismatch; HOLD")
            require_no_reversal(journal)
            matched(journal,pin,current)
        guard()
        need(verify_pre_start() is None,"Invalid pre-start evidence")
        guard()
        current=write_marker(journal,pin,5,current["head"],(current["device"],current["inode"]))
        raw=encode(current)
        receipt=acknowledge(json.loads(raw))
        need(type(receipt) is dict and encode(receipt)==raw,
             "First-write anchor not acknowledged; HOLD")
        guard()
        need(verify_pre_start() is None,"Invalid pre-start evidence")
        guard()
        try:
            if startup is not None:
                need(startup.start_apps(checkpoint=guard) is None,"Invalid bound startup result")
            else:
                need(start_apps() is None,"Invalid startup callback")
            guard()
            need(verify_started() is None,"Invalid started evidence")
            guard()
        except BaseException:
            # No reversal even when start failed or appears not to have run.
            # Preserve phase5 and current data. Callback must verify hold.
            need(hold_on_failure() is None,"Startup failure hold unverified")
            raise
        return {"status":"FIRST_WRITE_ATTEMPTED_APPS_VERIFIED_HELD_INGRESS",
                "anchor":dict(current),"public_authorized":False,
                "reversal_authorized":False,"deployment_authorized":False}


def public_path(journal):
    return journal.with_name(journal.name+".public")


def public_marker(directory,entry,value):
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        need(private(os.fstat(fd))==private(directory.lstat()),
             "Public custody directory changed")
        with os.fdopen(os.open(entry,os.O_WRONLY|os.O_CREAT|os.O_EXCL|
                               os.O_NOFOLLOW,0o600,dir_fd=fd),"wb") as out:
            out.write(encode(value))
            out.flush()
            os.fsync(out.fileno())
        os.fsync(fd)
        need(read_at(fd,entry)==encode(value),"Public custody marker changed")
    finally:
        os.close(fd)


def public_complete(journal,pin,current):
    directory=public_path(journal)
    need(directory.is_dir() and directory.resolve()==directory,
         "Missing public completion evidence; HOLD")
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        identity=private(os.fstat(fd))
        entries=["001-attempted.json","002-verified.json"]
        need(sorted(os.listdir(fd))==entries,"Incomplete public attempt; HOLD")
        first=read_at(fd,entries[0])
        final=read_at(fd,entries[1])
        attempt=json.loads(first)
        previous=anchor(pin,(current["device"],current["inode"]),5,
                        review_digest(record(pin,5,_chain_head(pin,4))))
        need(type(attempt) is dict and set(attempt)=={"schema","history","latest","authorization"}
             and type(attempt["schema"]) is int and attempt["schema"]==1
             and attempt["history"]==pin and attempt["latest"]==previous
             and hex64(attempt["authorization"]) and first==encode(attempt),
             "Public attempt receipt mismatch")
        expected=dict(schema=1,attempt=review_digest(attempt),latest=current)
        need(final==encode(expected) and sorted(os.listdir(fd))==entries
             and read_at(fd,entries[0])==first and read_at(fd,entries[1])==final
             and private(directory.lstat())==identity,
             "Public completion receipt mismatch")
        return expected
    finally:
        os.close(fd)


def local_public_receipts(journal,pin,stage):
    need(stage in ("attempt","complete"),"Invalid public custody stage")
    current=scan(journal,pin)
    need(current["seq"]==(5 if stage=="attempt" else 6),"Wrong public custody phase")
    directory=public_path(journal)
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        identity=private(os.fstat(fd))
        entries=["001-attempted.json"]+([] if stage=="attempt" else ["002-verified.json"])
        need(directory.resolve()==directory and private(directory.lstat())==identity
             and sorted(os.listdir(fd))==entries,"Incomplete public attempt; HOLD")
        raw=read_at(fd,entries[0])
        attempt=json.loads(raw)
        previous=anchor(pin,(current["device"],current["inode"]),5,_chain_head(pin,5))
        need(type(attempt) is dict and set(attempt)=={"schema","history","latest","authorization"}
             and type(attempt["schema"]) is int and attempt["schema"]==1
             and attempt["history"]==pin and attempt["latest"]==previous
             and hex64(attempt["authorization"]) and raw==encode(attempt),
             "Public attempt receipt mismatch")
        receipts={entries[0]:attempt}
        if stage=="complete":
            receipts[entries[1]]=public_complete(journal,pin,current)
        need(sorted(os.listdir(fd))==entries and
             all(read_at(fd,n)==encode(receipts[n]) for n in entries)
             and private(directory.lstat())==identity and scan(journal,pin)==current,
             "Local public receipt changed")
        return dict(scope=pin,receipts=receipts)
    finally:
        os.close(fd)


def _chain_head(pin,count):
    head="0"*64
    for i in range(1,count+1):
        head=review_digest(record(pin,i,head))
    return head


def restore_public(scope,pin,authorization,authorization_pin,*,read_anchor=None,
                   acknowledge=None,verify_held=None,open_ingress=None,verify_public=None,
                   hold_on_failure=None,nas_custody=False,route=None):
    """One-shot public restoration after phase5, review-only callbacks.

    Record a fixed durable attempt BEFORE opening ingress. Phase6 PUBLIC
    describes verified public observation, not authorization to open.
    A partial attempt, failed independent acknowledgment, or uncertain
    controller exit requires held reconciliation, never automatic replay.
    External supervisor must independently enforce hold on process death.
    """
    journal,lock=scope_paths(scope,pin)
    directory=public_path(journal)
    need(directory!=lock and directory not in lock.parents and lock not in directory.parents,
         "Overlapping public custody path")
    need(type(authorization) is dict and set(authorization)==
         {"schema","history","latest","attempt","route"}
         and type(authorization["schema"]) is int and authorization["schema"] in (1,2)
         and authorization["history"]==pin and hex64(authorization["attempt"])
         and hex64(authorization["route"]) and hex64(authorization_pin)
         and review_digest(authorization)==authorization_pin
         and type(authorization["latest"]) is dict
         and type(authorization["latest"].get("seq")) is int
         and authorization["latest"]["seq"]==5,"Public authorization scope mismatch")
    if authorization["schema"]==2:
        from public_route import MigrationPublicRoute
        need(type(route) is MigrationPublicRoute and route.pinned==authorization["route"]
             and review_digest(route.scope)==route.pinned
             and all(f is None for f in (verify_held,open_ingress,verify_public,hold_on_failure)),
             "Public route binding mismatch")
        verify_held,open_ingress,verify_public,hold_on_failure=(
            route.verify_held,route.open_ingress,route.verify_public,route.hold_on_failure)
    else:
        need(route is None,"Unexpected unbound public route provider")
    need(all(callable(f) for f in (verify_held,open_ingress,verify_public,hold_on_failure))
         and type(nas_custody) is bool
         and ((nas_custody and read_anchor is None and acknowledge is None)
              or (not nas_custody and callable(read_anchor) and callable(acknowledge))),
         "Missing or conflicting public adapter")
    current=json.loads(encode(authorization["latest"]))
    with exclusive_lock(lock) as fd:
        if nas_custody:
            worker=NasAnchorWorker(scope,pin,fd)
            read_anchor,acknowledge=worker.read_latest,worker.acknowledge
        parent=private(journal.parent.lstat())
        lock_id=ident(lock.lstat())
        attempt_id=None
        attempt=dict(schema=1,history=pin,latest=current,authorization=authorization_pin)
        def guard():
            need(review_digest(scope)==pin and review_digest(authorization)==authorization_pin
                 and (route is None or (route.pinned==authorization["route"]
                       and review_digest(route.scope)==route.pinned))
                 and private(journal.parent.lstat())==parent
                 and ident(lock.lstat())==lock_id,"Public custody changed")
            require_no_reversal(journal)
            matched(journal,pin,current)
            if attempt_id is not None:
                afd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                try:
                    need(directory.resolve()==directory and private(directory.lstat())==attempt_id
                         and private(os.fstat(afd))==attempt_id
                         and sorted(os.listdir(afd))==["001-attempted.json"]
                         and read_at(afd,"001-attempted.json")==encode(attempt),
                         "Public attempt changed")
                finally:
                    os.close(afd)
            remote=read_anchor()
            need(type(remote) is dict and encode(remote)==encode(current),
                 "Independent latest anchor mismatch; HOLD")
            require_no_reversal(journal)
            matched(journal,pin,current)
        need(not os.path.lexists(directory),"Prior public attempt; HOLD no replay")
        guard()
        need(verify_held() is None,"Invalid held public evidence")
        guard()
        directory.mkdir(mode=0o700)
        syncdir(directory.parent)
        attempt_id=private(directory.lstat())
        public_marker(directory,"001-attempted.json",attempt)
        try:
            guard()
            if nas_custody:
                need(worker.acknowledge_public_attempt()==local_public_receipts(journal,pin,"attempt"),
                     "Independent public attempt not acknowledged; HOLD")
            need(verify_held() is None,"Invalid held public evidence")
            guard()
            need(open_ingress() is None,"Invalid public opening result")
            need(verify_public() is None,"Public route verification denied")
            guard()
            current=write_marker(journal,pin,6,current["head"],
                                 (current["device"],current["inode"]))
            raw=encode(current)
            receipt=acknowledge(json.loads(raw))
            need(type(receipt) is dict and encode(receipt)==raw,
                 "Public anchor not acknowledged; HOLD")
            guard()
            need(verify_public() is None,"Public route verification denied")
            guard()
            public_marker(directory,"002-verified.json",
                          dict(schema=1,attempt=review_digest(attempt),latest=current))
            public_complete(journal,pin,current)
            if nas_custody:
                need(worker.acknowledge_public_complete()==local_public_receipts(journal,pin,"complete"),
                     "Independent public completion not acknowledged; HOLD")
                need(worker.read_public_complete()==local_public_receipts(journal,pin,"complete"),
                     "Independent public completion readback mismatch; HOLD")
                need(verify_public() is None,"Public route verification denied")
                public_complete(journal,pin,current)
                require_no_reversal(journal)
                matched(journal,pin,current)
        except BaseException:
            # If completion write/verification itself failed, persist a
            # separate failure marker where possible. Any extra entry denies
            # future admission; external supervision covers uncertain writes.
            try:
                public_marker(directory,"003-failure.json",dict(schema=1,history=pin))
            finally:
                need(hold_on_failure() is None,"Public failure hold unverified")
            raise
        return dict(status="PUBLIC_VERIFIED",anchor=dict(current),deployment_authorized=False)


def verify_public_history(scope,pin,expected,*,nas_custody=False):
    """Read-only prerequisite for subsequent boot/admission, not a permit.

    Requires independently retained final PUBLIC anchor, not just phase 4.
    The initial transition must record phase 5 BEFORE any possible new
    application writes, not merely before public ingress. No live caller
    is installed here; mount, runtime, and independent custody checks remain.
    """
    journal,lock=scope_paths(scope,pin)
    need(type(nas_custody) is bool,"Invalid public custody mode")
    with exclusive_lock(lock) as fd:
        require_no_reversal(journal)
        current=matched(journal,pin,expected)
        need(current["seq"]==len(INSTALL_PHASES),"Installation not PUBLIC; HOLD")
        public_complete(journal,pin,current)
        if nas_custody:
            worker=NasAnchorWorker(scope,pin,fd)
            need(worker.read_public_complete()==local_public_receipts(journal,pin,"complete"),
                 "Independent public completion readback mismatch; HOLD")
        require_no_reversal(journal)
        public_complete(journal,pin,current)
        matched(journal,pin,current)
        return current


def review(scope,pin,expected,plan,*,all_apps_held,new_writes_excluded):
    """Bind reversal classifier to on-disk history and independent anchor.
    Neither the external anchor custody nor writer hold is established here.
    """
    journal,lock=scope_paths(scope,pin)
    with exclusive_lock(lock):
        current=matched(journal,pin,expected)
        phases=list(INSTALL_PHASES[:current["seq"]])
        result=installation_review(plan,scope["plan"],phases,
            review_digest({"plan":scope["plan"],"phases":phases}),
            all_apps_held=all_apps_held,new_writes_excluded=new_writes_excluded)
        need(matched(journal,pin,expected)==current and review_digest(scope)==pin,
             "Installation history changed")
        result["journal_matches_anchor"]=True
        return result


class BootInstallation:
    """Independently pinned completed installation prerequisite for later boots.

    A fresh remote check requires the existing controller lock descriptor.
    Supervisor polls use only exact pinned local evidence and the boot intent;
    no competing flock or network operation in the watchdog path. This is
    NOT continuous remote integrity monitoring or a live startup authority.
    """
    def __init__(self,scope,pin,storage,storage_pin):
        need(type(scope) is dict and set(scope)==
             {"schema","history","history_pin","plan","storage","anchor","completion"}
             and type(scope["schema"]) is int and scope["schema"]==1
             and hex64(pin) and review_digest(scope)==pin
             and hex64(storage_pin) and review_digest(storage)==storage_pin
             and scope["storage"]==storage_pin and hex64(scope["completion"]),
             "Boot installation scope mismatch")
        self.journal,self.lock=scope_paths(scope["history"],scope["history_pin"])
        need(review_digest(scope["plan"])==scope["history"]["plan"]
             and scope["plan"]["sites"]==storage["sites"]
             and type(scope["anchor"]) is dict and scope["anchor"].get("seq")==6
             and scope["anchor"].get("scope")==scope["history_pin"],
             "Boot installation plan or anchor mismatch")
        self.scope,self.pin,self.storage,self.storage_pin=scope,pin,storage,storage_pin

    def local(self):
        s=self.scope
        need(review_digest(s)==self.pin and review_digest(self.storage)==self.storage_pin
             and scope_paths(s["history"],s["history_pin"])==(self.journal,self.lock),
             "Boot installation custody changed")
        require_no_reversal(self.journal)
        current=matched(self.journal,s["history_pin"],s["anchor"])
        result=local_public_receipts(self.journal,s["history_pin"],"complete")
        need(review_digest(result)==s["completion"],"Pinned installation completion mismatch")
        require_no_reversal(self.journal)
        matched(self.journal,s["history_pin"],current)
        return result

    def remote(self,fd):
        expected=self.local()
        assert_inherited_lock(self.lock,fd)
        s=self.scope
        worker=NasAnchorWorker(s["history"],s["history_pin"],fd)
        need(worker.read_public_complete()==expected and self.local()==expected,
             "Boot independent installation custody mismatch")
        assert_inherited_lock(self.lock,fd)
        return expected
