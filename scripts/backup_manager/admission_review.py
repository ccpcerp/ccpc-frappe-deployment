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
