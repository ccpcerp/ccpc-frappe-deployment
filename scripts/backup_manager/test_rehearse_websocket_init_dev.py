import os
from pathlib import Path
import tempfile
import unittest

from unittest.mock import patch
import rehearse_websocket_init_dev as m


class InitProofTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.proc=Path(temp.name)
        self.o={"State":{"Pid":42,"StartedAt":"test"}}
        p=self.proc/"42"
        c=self.proc/"43"
        (p/"task"/"42").mkdir(parents=True)
        c.mkdir()
        (p/"exe").symlink_to("/usr/bin/docker-init")
        (c/"exe").symlink_to("/usr/bin/node")
        (p/"task"/"42"/"children").write_text("43 ")
        (c/"cmdline").write_bytes(b"node\0"+os.fsencode(m.BENCH+"/apps/frappe/socketio.js")+b"\0")
        for f in (p,c):
            (f/"stat").write_text("42 (test) "+" ".join(["0"]*19+["123"]))

    def test_init_plan(self):
        a=m.websocket_args()
        self.assertIn("--init",a)
        self.assertIn("--pull=never",a)
        self.assertNotIn("--privileged",a)
        self.assertNotIn("--publish",a)
        self.assertEqual(a[-3:],(m.APP,"node",m.BENCH+"/apps/frappe/socketio.js"))

    def test_process_identity(self):
        self.assertEqual(m.process_identity(self.o,self.proc),(42,"test",123,43,123))

    def test_multiple_children(self):
        (self.proc/"42"/"task"/"42"/"children").write_text("43 44")
        with self.assertRaises(RuntimeError):
            m.process_identity(self.o,self.proc)

    def test_wrong_node(self):
        (self.proc/"43"/"cmdline").write_bytes(b"node\0wrong.js\0")
        with self.assertRaises(RuntimeError):
            m.process_identity(self.o,self.proc)

    def test_wrong_init(self):
        p=self.proc/"42"/"exe"
        p.unlink()
        p.symlink_to("/usr/bin/node")
        with self.assertRaises(RuntimeError):
            m.process_identity(self.o,self.proc)

    def test_exit(self):
        for code in (0,143):
            m.check_exit(dict(Running=False,Paused=False,OOMKilled=False,ExitCode=code))
        for s in (dict(ExitCode=137),dict(OOMKilled=True),dict(Running=True),dict(Paused=True)):
            base=dict(Running=False,Paused=False,OOMKilled=False,ExitCode=143)
            base.update(s)
            with self.assertRaises(RuntimeError):
                m.check_exit(base)


    def test_host_pins_and_resource_limits(self):
        a=m.websocket_args()
        self.assertEqual(m.APP,"sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c")
        self.assertEqual(m.REDIS,"sha256:9d317178eceac8454a2284a9e6df2466b93c745529947f0cd42a0fa9609d7005")
        self.assertEqual(a[a.index("--memory")+1],"512m")
        self.assertEqual(a[a.index("--cpus")+1],"1")
        self.assertEqual(a[a.index("--network")+1],m.NET)
        self.assertTrue(m.P.startswith("ccpc-dev-"))
        self.assertTrue(all("src="+m.P+"-" in x for x in a if x.startswith("type=volume")))

    def test_wrong_host_rejected_before_docker(self):
        with patch.object(m.sys,"flags",type("Flags",(),{"isolated":1})()), \
             patch.object(m.sys,"dont_write_bytecode",True), \
             patch.object(m.os,"geteuid",return_value=0), \
             patch.dict(m.os.environ,{"SUDO_USER":"gani"}), \
             patch.object(m.socket,"gethostname",return_value="ccpcerp-prod"), \
             patch.object(m,"docker") as d:
            with self.assertRaisesRegex(RuntimeError,"Wrong DEVELOPMENT host"):
                m.isolated()
            d.assert_not_called()


if __name__=="__main__":
    unittest.main()
