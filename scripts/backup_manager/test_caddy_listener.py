import unittest
from unittest.mock import patch
from boot_identity import digest
from caddy_listener import listener_rows,verify

HEADER=" sl local_address rem_address st tx_queue tr retrnsmt uid timeout inode\n"
def row(address="0100007F",port=443,state="0A",inode=42):
    return f" 0: {address}:{port:04X} 00000000:0000 {state} 0:0 0:0 0 0 0 {inode}\n"

class ListenerTests(unittest.TestCase):
    def setUp(self):
        self.tables={"tcp":HEADER+row()+row(port=2019,inode=43),"tcp6":HEADER,
                     "udp":HEADER,"udp6":HEADER}
        self.ports=[443,2019]
    def test_exact_listeners(self):
        self.assertEqual(listener_rows(self.tables,{42,43},self.ports),[[443,42],[2019,43]])
    def test_unowned_missing_or_extra_listener(self):
        with self.assertRaises(RuntimeError): listener_rows(self.tables,{42},self.ports)
        for extra in (row(port=8080,inode=44),row(address="00000000",inode=44)):
            tables=dict(self.tables,tcp=self.tables["tcp"]+extra)
            with self.assertRaises(RuntimeError): listener_rows(tables,{42,43,44},self.ports)
    def test_udp_and_ipv6_rejected(self):
        for k,extra in (("udp",row(state="07")),("tcp6",row(address="0"*32,inode=44))):
            tables=dict(self.tables);tables[k]+=extra
            with self.assertRaises(RuntimeError): listener_rows(tables,{42,43,44},self.ports)
    def test_route_bracket_and_drift(self):
        e={"process":[101,1,2,3],"exe":"/usr/bin/caddy"}
        scope={"boot":"fixture"}
        with patch("caddy_listener.validate",return_value=(e,self.ports)),patch(
                "caddy_listener.kernel_boot_id",return_value="fixture"),patch(
                "caddy_listener.observe",return_value=e) as observe,patch(
                "caddy_listener.verify_route",return_value={"authorized":False}) as route:
            r=verify(scope,digest(scope),{"cert":"/cert","key":"/key"},"pin",{},"pin",b"ca")
            self.assertTrue(r["enrolled_process_listeners_observed"])
            self.assertFalse(r["authorized"])
            self.assertEqual(observe.call_count,2)
            route.assert_called_once()
            observe.side_effect=[e,{}]
            with self.assertRaisesRegex(RuntimeError,"changed"):
                verify(scope,digest(scope),{"cert":"/cert","key":"/key"},"pin",{},"pin",b"ca")

if __name__=="__main__": unittest.main()
