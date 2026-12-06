"""Hosted fixture only: require sustained final MariaDB read readiness."""
import time

def await_fixture(call,base,cid,sql):
    end=time.monotonic()+60
    stable=0
    version=None
    while time.monotonic()<end:
        before=call(*base,"exec",cid,"sh","-c","cat /proc/1/comm",check=False)
        result=sql("SELECT VERSION()",False)
        after=call(*base,"exec",cid,"sh","-c","cat /proc/1/comm",check=False)
        if (before.returncode==after.returncode==result.returncode==0
                and before.stdout.strip()==after.stdout.strip()==b"mariadbd"
                and result.stdout.strip()):
            value=result.stdout.strip()
            stable=stable+1 if value==version else 1
            version=value
            if stable>=3:
                return version.decode()
        else:
            stable=0
            version=None
        time.sleep(1)
    raise RuntimeError("Synthetic final MariaDB readiness timeout")
