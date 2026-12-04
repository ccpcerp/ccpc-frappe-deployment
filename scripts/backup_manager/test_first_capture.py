"""Synthetic/manual-gate tests; no real network, Docker, database or NAS."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
import manual_gates as mg
import first_capture as fc

class GateTests(unittest.TestCase):
    def test_single_ssh_and_no_candidate_connection(self):
        rows="ESTAB 0 0 192.168.50.186:22 192.168.50.100:12345\nLISTEN 0 10 127.0.0.1:8080 0.0.0.0:*"
        with patch.object(mg.target,"command",return_value=rows):
            mg.host_quiet({"172.22.0.7"})
        for extra in ("ESTAB 0 0 192.168.50.186:22 192.168.50.100:12346",
                      "ESTAB 0 0 172.22.0.1:12345 172.22.0.7:8080"):
            with patch.object(mg.target,"command",return_value=rows+"\n"+extra):
                with self.assertRaises(RuntimeError):
                    mg.host_quiet({"172.22.0.7"})

    def test_no_operator_connection_rejected(self):
        with patch.object(mg.target,"command",return_value=""):
            with self.assertRaises(RuntimeError):
                mg.host_quiet(set())

    def test_application_ports_and_scope(self):
        with patch.object(mg.target,"docker") as docker:
            mg.app_quiet({"backend":"a","websocket":"b","frontend":"c","db":"d"})
            self.assertEqual([call.args[1] for call in docker.call_args_list],["a","b","c"])
            self.assertEqual([call.args[-1] for call in docker.call_args_list],["8000","9000","8080"])

    def test_wrong_public_route_rejected_before_connection(self):
        with patch.object(mg.socket,"getaddrinfo",return_value=[(None,None,None,None,("127.0.0.1",443))]),patch.object(mg.http.client,"HTTPSConnection") as conn:
            with self.assertRaises(RuntimeError):
                mg.public_ping("erp.example.test")
            conn.assert_not_called()

    def test_https_ping_peer_and_response(self):
        with patch.object(mg.socket,"getaddrinfo",return_value=[(None,None,None,None,(mg.PUBLIC_IP,443))]),patch.object(mg.http.client,"HTTPSConnection") as conn:
            c=conn.return_value
            c.sock.getpeername.return_value=(mg.PUBLIC_IP,443)
            c.getresponse.return_value.status=200
            c.getresponse.return_value.read.return_value=b'{"message":"pong"}'
            mg.public_ping("erp.example.test")
            c.close.assert_called_once()
            c.sock.getpeername.return_value=("127.0.0.1",443)
            with self.assertRaises(RuntimeError):
                mg.public_ping("erp.example.test")

class SettleTests(unittest.TestCase):
    SSH="ESTAB 0 0 192.168.50.186:22 192.168.50.100:12345"
    PROXY='ESTAB 0 0 172.22.0.1:37698 172.22.0.7:8080 users:(("systemd-socket-",pid=123,fd=10))'
    ADDRESSES={"172.22.0.7","172.22.0.8"}

    def test_observed_proxy_settles_then_strict_zero(self):
        with patch.object(mg.target,"command",side_effect=[self.SSH+"\n"+self.PROXY]*2+[self.SSH]),patch.object(mg,"proxy_owner",return_value="123") as owner,patch.object(mg.time,"sleep") as sleep:
            mg.settle_proxy(self.ADDRESSES,Mock())
            self.assertEqual(owner.call_count,2)
            self.assertEqual(sleep.call_count,2)
        with patch.object(mg.target,"command",return_value=self.SSH+"\n"+self.PROXY):
            with self.assertRaises(RuntimeError):
                mg.host_quiet(self.ADDRESSES)

    def test_no_socket_no_wait(self):
        with patch.object(mg.target,"command",return_value=self.SSH),patch.object(mg.time,"sleep") as sleep:
            mg.settle_proxy(self.ADDRESSES,Mock())
            sleep.assert_not_called()

    def test_other_target_extra_connection_or_ssh_fail(self):
        for rows in (self.SSH+"\n"+self.PROXY.replace(":8080",":8000"),
                     self.SSH+"\n"+self.PROXY.replace("172.22.0.1","172.22.0.9"),
                     self.SSH+"\n"+self.PROXY+"\n"+self.PROXY,
                     self.SSH+"\n"+self.SSH+"\n"+self.PROXY):
            with self.subTest(rows=rows),patch.object(mg.target,"command",return_value=rows),patch.object(mg.time,"sleep") as sleep:
                with self.assertRaises(RuntimeError):
                    mg.settle_proxy(self.ADDRESSES,Mock())
                sleep.assert_not_called()

    def test_exact_proxy_owner_and_executable(self):
        with patch.object(mg.target,"prop",side_effect=["123","reviewed","123"]),patch.object(mg.target,"proxy_target",return_value="/usr/lib/systemd/systemd-socket-proxyd"),patch.object(mg.Path,"readlink",return_value=Path("/usr/lib/systemd/systemd-socket-proxyd")):
            self.assertEqual(mg.proxy_owner(self.PROXY.split(" ",5)[-1]),"123")
        with patch.object(mg.target,"prop",return_value="123"):
            with self.assertRaisesRegex(RuntimeError,"owner"):
                mg.proxy_owner('users:(("proxy",pid=123,fd=10),("other",pid=456,fd=11))')

    def test_wrong_owner_and_tuple_change_fail(self):
        with patch.object(mg.target,"command",return_value=self.SSH+"\n"+self.PROXY),patch.object(mg.target,"prop",return_value="456"):
            with self.assertRaisesRegex(RuntimeError,"owner"):
                mg.settle_proxy(self.ADDRESSES,Mock())
        with patch.object(mg.target,"command",side_effect=[self.SSH+"\n"+self.PROXY,self.SSH+"\n"+self.PROXY.replace("37698","37699")]),patch.object(mg,"proxy_owner",return_value="123"),patch.object(mg.time,"sleep"):
            with self.assertRaisesRegex(RuntimeError,"socket changed"):
                mg.settle_proxy(self.ADDRESSES,Mock())

    def test_timeout_and_guard_fail_closed(self):
        with patch.object(mg.time,"monotonic",side_effect=[0,31]),patch.object(mg.target,"command") as cmd:
            with self.assertRaisesRegex(RuntimeError,"within bound"):
                mg.settle_proxy(self.ADDRESSES,Mock())
            cmd.assert_not_called()
        with patch.object(mg.target,"command") as cmd:
            with self.assertRaisesRegex(RuntimeError,"expired"):
                mg.settle_proxy(self.ADDRESSES,Mock(side_effect=RuntimeError("expired")))
            cmd.assert_not_called()

    def test_admission_baseline_ping_settle_final_order(self):
        record={}
        events=[]
        with patch.object(mg,"caddy_guard",return_value=123),patch.object(mg.target,"probe",return_value=record),patch.object(mg,"quiet_snapshot",side_effect=lambda r:events.append("quiet") or self.ADDRESSES),patch.object(mg,"public_ping",side_effect=lambda h:events.append("ping")),patch.object(mg,"settle_proxy",side_effect=lambda a,c:events.append("settle")):
            mg.admission_ping(record,"erp.example.test",Mock())
        self.assertEqual(events,["quiet","ping","settle","quiet"])

    def test_busy_baseline_or_busy_final_fails(self):
        record={}
        for values,expected in (([RuntimeError("busy")],0),([self.ADDRESSES,RuntimeError("busy")],1)):
            with patch.object(mg,"caddy_guard",return_value=123),patch.object(mg.target,"probe",return_value=record),patch.object(mg,"quiet_snapshot",side_effect=values),patch.object(mg,"public_ping") as ping,patch.object(mg,"settle_proxy"):
                with self.assertRaisesRegex(RuntimeError,"busy"):
                    mg.admission_ping(record,"erp.example.test",Mock())
                self.assertEqual(ping.call_count,expected)

class CaptureTests(unittest.TestCase):
    def test_capacity_tree_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            (p/"x").write_bytes(b"abc")
            self.assertEqual(fc.tree_size(p),(3,1))
            (p/"link").symlink_to(p/"x")
            with self.assertRaises(RuntimeError):
                fc.tree_size(p)

    def test_wrong_capture_scope_no_mount(self):
        with patch.object(fc.NasMount,"preflight") as pre:
            with self.assertRaises(RuntimeError):
                fc.execute_first({},Mock(),"erp.example.test","WRONG","ref",None)
            pre.assert_not_called()

    def test_unresolved_prior_run_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            runs=root/"runs"; sets=root/"sets"
            runs.mkdir(mode=0o700);sets.mkdir(mode=0o700)
            current=runs/("a"*32);current.mkdir(mode=0o700)
            other=runs/("b"*32);other.mkdir(mode=0o700)
            with patch.object(fc,"RUNS",runs),patch.object(fc,"SETS",sets),patch.object(fc,"read_journal",return_value=("PREFLIGHT_PASS","HOLD_ATTEMPTED")):
                with self.assertRaises(RuntimeError):
                    fc.prior_runs(current)

    def test_unknown_local_partial_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            runs=root/"runs";sets=root/"sets"
            runs.mkdir(mode=0o700);sets.mkdir(mode=0o700)
            current=runs/("a"*32);current.mkdir(mode=0o700)
            (sets/(".partial-"+"b"*32)).mkdir(mode=0o700)
            with patch.object(fc,"RUNS",runs),patch.object(fc,"SETS",sets):
                with self.assertRaises(RuntimeError):
                    fc.prior_runs(current)

if __name__=="__main__":
    unittest.main()
