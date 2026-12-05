import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import resume_websocket_init_dev as m


class ResumeTests(unittest.TestCase):
    def test_config_has_only_synthetic_endpoints(self):
        import json
        cfg=json.loads(m.synthetic_config())
        self.assertEqual(set(cfg),{"redis_queue","redis_socketio","redis_cache","socketio_port","pause_scheduler","disable_scheduler"})
        self.assertTrue(all(cfg[k]=="redis://phase1-queue:6379" for k in ("redis_queue","redis_socketio","redis_cache")))
        self.assertEqual(cfg["disable_scheduler"],1)

    def test_wrong_host_fails_before_docker(self):
        with patch.object(m.sys,"flags",type("Flags",(),{"isolated":1})()), patch.object(m.sys,"dont_write_bytecode",True), patch.object(m.os,"geteuid",return_value=0), patch.dict(m.os.environ,{"SUDO_USER":"gani"}), patch.object(m.socket,"gethostname",return_value="ccpcerp-prod"), patch.object(m,"docker") as d:
            with self.assertRaisesRegex(RuntimeError,"Wrong DEVELOPMENT host"):
                m.isolated()
            d.assert_not_called()

    def test_receipt_refuses_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"config.json"
            p.symlink_to("/etc/passwd")
            with self.assertRaises(OSError):
                m.config_receipt(p)

    def test_replacement_preserves_bytes_and_checks_guard(self):
        if os.geteuid()!=0:
            self.skipTest("root-owned disposable fixture required")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            work=root/"work"
            site=root/"site"
            work.mkdir(mode=0o700)
            site.mkdir(mode=0o700)
            p=site/"common_site_config.json"
            p.write_bytes(b'{"inherited":true}\n')
            p.chmod(0o644)
            os.chown(p,1000,1000)
            with patch.object(m,"WORK",work):
                calls=[]
                m.replace_config(site,lambda:calls.append(True))
                self.assertEqual(calls,[True])
                self.assertEqual((work/"inherited-config.json").read_bytes(),b'{"inherited":true}\n')
                self.assertEqual(p.read_bytes(),m.synthetic_config())
                self.assertEqual(p.stat().st_uid,1000)
                with self.assertRaises(FileExistsError):
                    m.replace_config(site,lambda:None)


if __name__=="__main__":
    unittest.main()
