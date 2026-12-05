import os
from pathlib import Path
import tempfile
import unittest

import rehearse_websocket_init as m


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


if __name__=="__main__":
    unittest.main()
