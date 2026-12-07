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
    from hold_resume import transition_guard
    _validate_pair(socket_unit,service_unit)
    if not (0<check_timeout<=120 and 0<stop_timeout<=15):
        raise ValueError("Invalid supervisor timing")
    with transition_guard(transition_root,timeout=.5):
        if bounded_check(command,check_timeout):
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
    from hold_resume import transition_guard
    with transition_guard(transition_root,timeout=.5):
        if not bounded_check(command,check_timeout):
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
            if not supervisor_cycle(command,socket_unit,service_unit,transition_root=transition_root,
                                    check_timeout=check_timeout,stop_timeout=stop_timeout):
                if not acknowledged:
                    print("INGRESS STOP: exact units inactive; no pending jobs observed",flush=True)
                acknowledged=True
            else:
                acknowledged=False
            sock.sendall(b"WATCHDOG=1")
            time.sleep(interval)
