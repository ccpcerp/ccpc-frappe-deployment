"""Review-only systemd admission dependency contract.

No installation, live proxy configuration, credentials or production commands.
The gate must be a long-lived Type=notify service which sends READY=1 only
after verified startup, never automatically restarts, and rejects replay.
The socket and its activated service both bind to the gate. Dependency
shutdown is asynchronous; it is not a zero-time packet-level guarantee.
"""
import re

def admission_dependencies(gate,socket):
    for name,suffix in ((gate,"service"),(socket,"socket")):
        if not isinstance(name,str) or not re.fullmatch(
                r"ccpc-[a-z0-9-]+\."+suffix,name):
            raise ValueError("Invalid reviewed unit name")
    return {
        "socket":"[Unit]\nBindsTo="+gate+"\nAfter="+gate+"\n",
        "service":"[Unit]\nBindsTo="+gate+" "+socket+
                  "\nAfter="+gate+" "+socket+"\n",
    }


def bounded_check(command,timeout):
    """A reviewed fixed checker command; no shell, output or arbitrary CLI."""
    import subprocess
    try:
        return subprocess.run(command,timeout=timeout,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode==0
    except (OSError,subprocess.TimeoutExpired):
        return False

def _validate_pair(socket_unit,service_unit):
    if (not isinstance(socket_unit,str) or not re.fullmatch(r"ccpc-[a-z0-9-]+\.socket",socket_unit)
            or service_unit!=socket_unit.removesuffix(".socket")+".service"):
        raise ValueError("Wrong reviewed socket/service pair")


def stop_and_observe(socket_unit,service_unit,*,timeout):
    """One bounded stop, then independently inspect the exact two units.

    A successful stop job alone does not prove inactive units. Reject
    missing/mismatched properties, active units or pending jobs. This is
    a point-in-time acknowledgement, not continuous exclusion, proof of
    closed alternate routes, or permission to reopen. No retry or start.
    """
    return _observe_units(socket_unit,service_unit,timeout=timeout,stop=True)


def observe_inactive_units(socket_unit,service_unit,*,timeout):
    """Read-only exact loaded unit observations. Never stop or start."""
    return _observe_units(socket_unit,service_unit,timeout=timeout,stop=False)


def _observe_units(socket_unit,service_unit,*,timeout,stop):
    import subprocess
    import time
    _validate_pair(socket_unit,service_unit)
    if not (0<timeout<=15):
        raise ValueError("Invalid stop observation deadline")
    deadline=time.monotonic()+timeout
    def run(args):
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise RuntimeError("Ingress stop observation deadline")
        try:
            p=subprocess.run(args,timeout=remaining,capture_output=True)
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Ingress stop observation unavailable") from exc
        if time.monotonic()>=deadline or p.returncode:
            raise RuntimeError("Ingress stop or observation failed")
        return p.stdout
    # Without --no-block, systemctl waits for both stop jobs. Do not
    # resubmit a failed or ambiguous stop, reset unit state, or reopen.
    if stop:
        run(("/usr/bin/systemctl","stop",socket_unit,service_unit))
    keys=("Id","LoadState","ActiveState","SubState","Job")
    for unit in (socket_unit,service_unit):
        raw=run(("/usr/bin/systemctl","show","--all","--no-pager",unit,
                 *("--property="+key for key in keys)))
        props={}
        for line in raw.decode().splitlines():
            key,sep,value=line.partition("=")
            if not sep or key not in keys or key in props:
                raise RuntimeError("Invalid ingress unit observation")
            props[key]=value
        if props!={"Id":unit,"LoadState":"loaded","ActiveState":"inactive",
                   "SubState":"dead","Job":""}:
            raise RuntimeError("Ingress stop not independently observed")
    return True


def supervisor_cycle(command,socket_unit,service_unit,*,transition_root,check_timeout,stop_timeout):
    """Never let a denied observation escape into a later reopen generation.

    Keep the distinct transition guard until the stop is acknowledged.
    A cooperating worker cannot commit its new reopen marker until that
    decision is finished. Failure exits the gate; no stale permit reuse.
    """
    if not (0<check_timeout<=120 and 0<stop_timeout<=15):
        raise ValueError("Invalid supervisor timing")
    return _decision_cycle(lambda:bounded_check(command,check_timeout),
                           socket_unit,service_unit,transition_root,stop_timeout)


def _decision_cycle(check,socket_unit,service_unit,transition_root,stop_timeout):
    from hold_resume import transition_guard
    _validate_pair(socket_unit,service_unit)
    with transition_guard(transition_root,timeout=.5):
        if check() is True:
            return True
        if stop_and_observe(socket_unit,service_unit,timeout=stop_timeout) is not True:
            raise RuntimeError("Ingress stop not acknowledged")
        return False


def supervise(command,socket_unit,service_unit,*,transition_root,check_timeout,stop_timeout,interval):
    """Long-lived review supervisor, called only with independently reviewed
    exact unit names/checker. Systemd BindsTo and WatchdogSec are required;
    this does not install units, open ingress or authorize replay.
    """
    import os
    import socket
    import time
    _validate_pair(socket_unit,service_unit)
    if not (0<check_timeout<=120 and 0<stop_timeout<=15 and 0<interval<=10):
        raise ValueError("Invalid supervisor timing")
    return _supervise(lambda:bounded_check(command,check_timeout),
                      socket_unit,service_unit,transition_root,stop_timeout,interval)


def _supervise(check,socket_unit,service_unit,transition_root,stop_timeout,interval):
    import os
    import socket
    import time
    from hold_resume import transition_guard
    with transition_guard(transition_root,timeout=.5):
        if check() is not True:
            raise RuntimeError("Initial admission denied")
    addr=os.environ["NOTIFY_SOCKET"]
    if addr.startswith("@"):
        addr="\0"+addr[1:]
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
        sock.settimeout(stop_timeout)
        sock.connect(addr)
        sock.sendall(b"READY=1")
        acknowledged=False
        while True:
            if not _decision_cycle(check,socket_unit,service_unit,transition_root,stop_timeout):
                if not acknowledged:
                    print("INGRESS STOP: exact units inactive; no pending jobs observed",flush=True)
                acknowledged=True
            else:
                acknowledged=False
            sock.sendall(b"WATCHDOG=1")
            time.sleep(interval)


class HandoffGate:
    """One gate process, irreversible migration-to-runtime checker selection.

    Both checker commands and the exact unit pair are independently reviewed;
    caller must authenticate their executable/package contents and deployment.
    Runtime checker must deny a dead pending adoption worker and incomplete
    adoption, not just ping. Migration checker must independently deny unsafe
    migration state/controller loss. No fallback after request, no gate/socket
    restart. Systemd BindsTo/WatchdogSec remain required, not zero-time fencing.
    """
    def __init__(self,scope,pin):
        import os
        from pathlib import Path
        from boot_identity import digest
        from boot_evidence import private,kernel_boot_id
        if (type(scope) is not dict or set(scope)!=
            {"schema","root","boot","gate","socket","service","migration","runtime"}
            or type(scope["schema"]) is not int or scope["schema"]!=1
            or digest(scope)!=pin or scope["boot"]!=kernel_boot_id()
            or not re.fullmatch(r"ccpc-[a-z0-9-]+\.service",scope["gate"])
            or scope["gate"]==scope["service"]):
            raise RuntimeError("Handoff scope mismatch")
        _validate_pair(scope["socket"],scope["service"])
        for name in ("migration","runtime"):
            argv=scope[name]
            if (type(argv) is not list or not 1<=len(argv)<=32
                or not all(type(v) is str and 0<len(v)<=4096 and "\0" not in v for v in argv)
                or not Path(argv[0]).is_absolute()
                or Path(argv[0]).resolve()!=Path(argv[0])):
                raise RuntimeError("Invalid pinned checker command")
        if scope["migration"]==scope["runtime"]:
            raise RuntimeError("Distinct migration/runtime checkers required")
        self.root=Path(scope["root"])
        self.root_id=private(self.root)
        self.scope,self.pin=scope,pin
        self.directory=self.root/"supervisor-handoff"
        self.switched=False
        self.started=None

    def _check(self):
        from boot_identity import digest
        from boot_evidence import private,kernel_boot_id
        if (digest(self.scope)!=self.pin or kernel_boot_id()!=self.scope["boot"]
            or private(self.root)!=self.root_id):
            raise RuntimeError("Handoff scope changed")

    def _read(self,name):
        from boot_evidence import intent
        self._check()
        from boot_evidence import private
        private(self.directory)
        return intent(self.directory/name)

    def _write(self,name,value):
        from recurring_capture import write_private
        from capture_local import encode,syncdir
        write_private(self.directory/name,encode(value))
        syncdir(self.directory)

    def _start_receipt(self):
        from maintenance_admission import check_worker,worker_alive
        value=self._read("started.json")
        check_worker(value,self.pin)
        if not worker_alive(value):
            raise RuntimeError("Handoff gate process exited")
        return value

    def _request(self):
        from maintenance_admission import check_worker
        value=self._read("requested.json")
        if type(value) is not dict or set(value)!={"scope","gate","worker"} or value["scope"]!=self.pin:
            raise RuntimeError("Handoff request mismatch")
        if value["gate"]!=self._start_receipt():
            raise RuntimeError("Handoff gate changed")
        check_worker(value["worker"],self.pin)
        if value["worker"]["boot_id"]!=self.scope["boot"]:
            raise RuntimeError("Handoff worker boot mismatch")
        return value

    def _ack(self,request):
        from boot_identity import digest
        return dict(scope=self.pin,request=digest(request),gate=request["gate"])

    def _unit(self):
        from public_route import unit_properties
        started=self._start_receipt()
        s=unit_properties(self.scope["gate"],("Id","ActiveState","MainPID","LoadState","NeedDaemonReload"))
        if s!={"Id":self.scope["gate"],"ActiveState":"active","MainPID":str(started["pid"]),
               "LoadState":"loaded","NeedDaemonReload":"no"}:
            raise RuntimeError("Handoff systemd gate identity mismatch")
        return started

    def _checker(self,timeout):
        import os
        from maintenance_admission import worker_alive
        from boot_evidence import private
        self._check()
        if self._start_receipt()!=self.started or private(self.directory)!=self.directory_id:
            raise RuntimeError("Handoff supervisor custody changed")
        requested=os.path.lexists(self.directory/"requested.json")
        names=sorted(os.listdir(self.directory))
        if not requested:
            if self.switched or names!=["started.json"]:
                raise RuntimeError("Handoff receipt lost; no fallback")
            return bounded_check(tuple(self.scope["migration"]),timeout)
        self.switched=True
        request=self._request()
        acknowledged=os.path.lexists(self.directory/"accepted.json")
        expected=["requested.json","started.json"]+(["accepted.json"] if acknowledged else [])
        if names!=sorted(expected):
            raise RuntimeError("Unexpected handoff receipt inventory")
        if acknowledged and self._read("accepted.json")!=self._ack(request):
            raise RuntimeError("Handoff acknowledgment changed")
        if not acknowledged and not worker_alive(request["worker"]):
            return False
        if not bounded_check(tuple(self.scope["runtime"]),timeout):
            return False
        if not acknowledged:
            if not worker_alive(request["worker"]):
                return False
            self._write("accepted.json",self._ack(request))
        return True

    def serve(self,*,check_timeout,stop_timeout,interval):
        from hold_resume import transition_guard
        from boot_evidence import private
        from capture_local import syncdir
        from maintenance_admission import worker_receipt
        import os
        if not (0<check_timeout<=120 and 0<stop_timeout<=15 and 0<interval<=10):
            raise ValueError("Invalid supervisor timing")
        with transition_guard(self.root):
            self._check()
            if os.path.lexists(self.directory):
                raise RuntimeError("Handoff supervisor already consumed")
            self.directory.mkdir(mode=0o700)
            syncdir(self.root)
            self.directory_id=private(self.directory)
            self.started=worker_receipt(self.pin)
            self._write("started.json",self.started)
        return _supervise(lambda:self._checker(check_timeout),self.scope["socket"],
                          self.scope["service"],self.root,stop_timeout,interval)

    def request(self,*,timeout=15):
        """Controller callback: persist switch request, wait for same gate ACK.

        Never hold transition guard while waiting. No new systemctl start/stop.
        Caller must already have durable pending adoption and keep hold-on-
        failure responsibility. Unknown timeout remains consumed, no retry.
        """
        import os
        import time
        from maintenance_admission import worker_receipt
        from hold_resume import transition_guard
        if not (0<timeout<=30):
            raise ValueError("Invalid handoff deadline")
        deadline=time.monotonic()+timeout
        with transition_guard(self.root):
            self._check()
            started=self._unit()
            if sorted(os.listdir(self.directory))!=["started.json"]:
                raise RuntimeError("Prior handoff attempt; no replay")
            request=dict(scope=self.pin,gate=started,worker=worker_receipt(self.pin))
            self._write("requested.json",request)
        while time.monotonic()<deadline:
            with transition_guard(self.root,timeout=min(1,max(.01,deadline-time.monotonic()))):
                if os.path.lexists(self.directory/"accepted.json"):
                    self.verify_accepted(request)
                    return
            time.sleep(.05)
        raise RuntimeError("Handoff acknowledgment timeout; HOLD")

    def verify_accepted(self,expected=None):
        import os
        self._check()
        request=self._request()
        if (expected is not None and expected!=request) or self._unit()!=request["gate"]:
            raise RuntimeError("Handoff identity changed")
        if (sorted(os.listdir(self.directory))!=["accepted.json","requested.json","started.json"]
            or self._read("accepted.json")!=self._ack(request)):
            raise RuntimeError("Handoff acknowledgment unavailable")
