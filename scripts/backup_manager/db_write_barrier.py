"""Bounded MariaDB global read-lock session for Step 8C review.

Library only, no live target selector, credentials, capture or scheduling.
A successful check proves continuity of this specific non-reconnecting
session; it is NOT a filesystem barrier or a standalone backup authorization.
Use trusted fixed mariadb client argv with --skip-reconnect --batch
--skip-column-names --unbuffered; no --force. On failure independently
verify lock/session release before resuming any real application.
"""
import os
import re
import selectors
import subprocess
import time


class BarrierError(RuntimeError):
    pass


def need(ok,msg):
    if not ok:
        raise BarrierError(msg)


class GlobalReadLock:
    def __init__(self, argv, *, command_timeout=10, hold_seconds=120):
        argv=tuple(argv)
        need(bool(argv) and all(x in argv for x in ("--skip-reconnect","--batch",
             "--skip-column-names","--unbuffered")) and "--force" not in argv,
             "Non-reconnecting fail-fast client required")
        need(0<command_timeout<=15 and 0<hold_seconds<=120,"Invalid barrier bounds")
        self.argv=argv
        self.timeout=command_timeout
        self.hold_seconds=hold_seconds
        self.proc=None
        self.connection_id=None
        self.deadline=None
        self.sequence=0
        self.held=False
        self.released=False
        self.attempted=False

    def _exchange(self, sql, pattern):
        p=self.proc
        need(p is not None and p.poll() is None,"Database lock session lost")
        deadline=time.monotonic()+self.timeout
        if self.deadline is not None:
            deadline=min(deadline,self.deadline)
        data=sql.encode("ascii")+b"\n"
        need(len(data)<4096,"Invalid barrier statement")
        with selectors.DefaultSelector() as sel:
            sel.register(p.stdin,selectors.EVENT_WRITE)
            while data:
                left=deadline-time.monotonic()
                need(left>0 and bool(sel.select(left)),"Lock session write timeout")
                try:
                    n=os.write(p.stdin.fileno(),data)
                except BlockingIOError:
                    continue
                need(n>0,"Lock session write failed")
                data=data[n:]
            sel.unregister(p.stdin)
            sel.register(p.stdout,selectors.EVENT_READ)
            answer=b""
            while b"\n" not in answer:
                left=deadline-time.monotonic()
                need(left>0 and bool(sel.select(left)),"Lock session reply timeout")
                try:
                    block=os.read(p.stdout.fileno(),4096)
                except BlockingIOError:
                    continue
                need(bool(block),"Database lock session closed")
                answer+=block
                need(len(answer)<=4096,"Unexpected lock session reply")
        need(answer.count(b"\n")==1 and answer.endswith(b"\n")
             and p.poll() is None and time.monotonic()<deadline,"Uncertain lock session reply")
        result=re.fullmatch(pattern,answer.decode("ascii").strip())
        need(result is not None,"Unexpected lock session marker or identity")
        return result

    def acquire(self):
        need(not self.attempted,"Barrier cannot be replayed")
        self.attempted=True
        try:
            self.proc=subprocess.Popen(self.argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL,bufsize=0)
            os.set_blocking(self.proc.stdin.fileno(),False)
            os.set_blocking(self.proc.stdout.fileno(),False)
            r=self._exchange("SET SESSION wait_timeout=120; SET SESSION lock_wait_timeout=5; "
                "SELECT CONCAT('CCPC_READY:',CONNECTION_ID(),':',@@session.wait_timeout,':',@@session.lock_wait_timeout);",
                r"CCPC_READY:([1-9][0-9]*):120:5")
            self.connection_id=int(r[1])
            self.deadline=time.monotonic()+self.hold_seconds
            self._exchange("FLUSH TABLES WITH READ LOCK; SELECT CONCAT('CCPC_HELD:',CONNECTION_ID());",
                           r"CCPC_HELD:"+str(self.connection_id))
            self.held=True
            return self
        except BaseException:
            self.abort()
            raise

    def check(self):
        need(self.held and not self.released,"No confirmed database barrier")
        try:
            self.sequence+=1
            marker="CCPC_CHECK_"+str(self.sequence)+":"
            self._exchange("SELECT CONCAT('"+marker+"',CONNECTION_ID());",
                           marker+str(self.connection_id))
        except BaseException:
            self.abort()
            raise

    def release(self):
        need(self.held and not self.released,"Barrier release unverified")
        try:
            self._exchange("UNLOCK TABLES; SELECT CONCAT('CCPC_RELEASED:',CONNECTION_ID());",
                           r"CCPC_RELEASED:"+str(self.connection_id))
            self.proc.stdin.close()
            need(self.proc.wait(timeout=3)==0,"Lock client did not exit cleanly")
            self.proc.stdout.close()
            self.held=False
            self.released=True
        except BaseException:
            self.abort()
            raise

    def abort(self):
        """Close/terminate only our own client; NOT proof server lock released.
        No database/container kill; independent server-side verification needed.
        """
        self.held=False
        p=self.proc
        if p is None:
            return
        for pipe in (p.stdin,p.stdout):
            if pipe and not pipe.closed:
                pipe.close()
        try:
            p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=2)

    def __enter__(self):
        return self.acquire()

    def __exit__(self,typ,value,tb):
        if self.held:
            self.release()
        elif not self.released:
            self.abort()
            if typ is None:
                raise BarrierError("Barrier continuity/release unverified")
