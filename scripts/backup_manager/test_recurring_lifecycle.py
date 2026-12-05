import copy
import unittest
from unittest.mock import patch
import recurring_lifecycle as m
import active_target as t
from hold_resume import APPS, DATA

IDS = {n: ("%064x" % (i+1)) for i,n in enumerate(APPS+DATA)}


def state(running=True,code=0):
    return dict(Running=running,Paused=False,OOMKilled=False,Error="",ExitCode=code)


def fixture(cid,init):
    return dict(Id=cid,Name="/"+t.PREFIX+"-websocket",Image=m.LIVE_IMAGE,
        State=state(),Config=dict(Hostname=cid[:12],Cmd=["node",t.BENCH+"/apps/frappe/socketio.js"],
            Entrypoint=["/usr/local/bin/entrypoint.sh"],User="1000:1000",WorkingDir=t.BENCH,
            Env=["FIXTURE=only"],Labels={"ccpc.run":t.RUN.name}),
        HostConfig=dict(Init=init,Privileged=False,PortBindings={},PublishAllPorts=False,
            RestartPolicy={"Name":"no"},NetworkMode=t.NET),
        Mounts=[dict(Name=t.PREFIX+"_"+n,Destination=t.BENCH+"/"+n,RW=True,Type="volume",
            Source="/synthetic/"+n) for n in ("sites","logs")],
        NetworkSettings={"Networks":{t.NET:dict(NetworkID="network",Aliases=["phase1-websocket",cid[:12]],
            IPAMConfig=None,IPAddress="172.22.0.9")}})


class RecurringTests(unittest.TestCase):
    def test_no_forced_stop(self):
        self.assertEqual(m.stop_command(IDS,"websocket")[-3:],("kill","--signal=TERM",IDS["websocket"]))
        self.assertEqual(m.stop_command(IDS,"backend")[-3:],("kill","--signal=TERM",IDS["backend"]))
        self.assertEqual(m.stop_command(IDS,"frontend")[-3:],("nginx","-s","quit"))
        with self.assertRaises(RuntimeError): m.stop_command(IDS,"db")

    def test_exit_policy(self):
        m.acceptable_exit(state(False,143),"websocket")
        for n in APPS:
            with self.assertRaises(RuntimeError): m.acceptable_exit(state(False,137),n)
        with self.assertRaises(RuntimeError): m.acceptable_exit(state(False,143),"backend")

    def test_only_init_and_auto_identity_change(self):
        a,b=fixture(IDS["websocket"],None),fixture("f"*64,True)
        record={"services":{"websocket":t.identity(a,"websocket",a["Id"])}}
        b["Mounts"].reverse()
        self.assertFalse(m.compare_replacement(a,b,record)["authorized"])
        for fn in (lambda o:o["Config"]["Env"].append("UNEXPECTED=1"),
                   lambda o:o["HostConfig"].update(Privileged=True),
                   lambda o:o["HostConfig"].update(Init=False),
                   lambda o:o["Mounts"][0].update(Source="/other"),
                   lambda o:o["NetworkSettings"]["Networks"][t.NET]["Aliases"].append("extra")):
            x=copy.deepcopy(b);fn(x)
            with self.assertRaises(RuntimeError): m.compare_replacement(a,x,record)

    def test_recovery_release_required(self):
        s={n:state(False,143 if n=="websocket" else 0) for n in APPS}
        args=(s,tuple(reversed(APPS)),"inactive")
        self.assertEqual(m.recovery_decision(*args,False)["action"],"VERIFY_BARRIER_RELEASE")
        self.assertEqual(m.recovery_decision(*args,True)["start"],APPS)
        self.assertFalse(m.recovery_decision(*args,True)["authorized"])
        self.assertEqual(m.recovery_decision(*args,True,pending="start")["start"],())

    def test_publication_failure_never_stop_again(self):
        s={n:state() for n in APPS}
        self.assertEqual(m.recovery_decision(s,(),"active",True,local_verified=True,public_verified=True)["action"],
                         "REVIEW_PUBLICATION_ONLY")
        with self.assertRaises(RuntimeError): m.recovery_decision(s,(),"active",True,local_verified=True)


if __name__=="__main__":
    unittest.main()
