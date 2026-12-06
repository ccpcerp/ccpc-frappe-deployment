import copy
import hashlib
import unittest
from unittest.mock import patch
from boot_identity import digest
from caddy_route import validate,verify

def fixture(public):
    scope=dict(schema=1,public=digest(public),admin_port=29999,cert="/tmp/fixture.pem",
               key="/tmp/fixture.key",backend_host="ccpcerp.local")
    scope["config"]={"admin":{"listen":"127.0.0.1:29999","config":{"persist":False}},
        "apps":{"http":{"servers":{"ccpc":{"listen":["127.0.0.1:"+str(public["port"])],
            "automatic_https":{"disable":True},"protocols":["h1","h2"],"tls_connection_policies":[{}],
            "routes":[{"match":[{"host":[public["host"]]}],"handle":[{
                "handler":"reverse_proxy","upstreams":[{"dial":public["listen"]}],
                "headers":{"request":{"set":{"Host":["ccpcerp.local"]}}}
            }],"terminal":True}]}}},
            "tls":{"certificates":{"load_files":[{"certificate":scope["cert"],"key":scope["key"]}]}}}}
    return scope

class CaddyTests(unittest.TestCase):
    def setUp(self):
        self.public=dict(schema=2,address="127.0.0.1",port=24443,host="erp.example.test",
                         listen="127.0.0.1:28080",ca="/tmp/ca.pem",
                         files={"/tmp/ca.pem":hashlib.sha256(b"fixture").hexdigest()})
        self.scope=fixture(self.public)
        self.pin=digest(self.scope)
        p=patch("caddy_route.validate_public")
        p.start();self.addCleanup(p.stop)
    def check(self,https=False):
        return verify(self.scope,self.pin,self.public,digest(self.public),b"fixture",https=https)
    def test_config_only_no_admission(self):
        with patch("caddy_route.loaded",return_value=self.scope["config"]) as load,patch("caddy_route.tls_ping") as ping:
            r=self.check()
            self.assertTrue(r["loaded_route_verified"])
            self.assertFalse(r["authorized"])
            self.assertFalse(r["admin_custody_verified"])
            self.assertEqual(load.call_count,2)
            ping.assert_not_called()
    def test_tls_and_second_observation(self):
        with patch("caddy_route.loaded",return_value=self.scope["config"]),patch("caddy_route.tls_ping",return_value=True) as ping:
            self.assertTrue(self.check(True)["https_observed"])
            ping.assert_called_once()
        with patch("caddy_route.loaded",side_effect=[self.scope["config"],{}]),patch("caddy_route.tls_ping",return_value=True):
            with self.assertRaisesRegex(RuntimeError,"drift"): self.check(True)
    def test_alternate_route_rejected_even_with_new_pin(self):
        for change in ("upstream","route","admin","protocols"):
            s=copy.deepcopy(self.scope)
            if change=="upstream":
                s["config"]["apps"]["http"]["servers"]["ccpc"]["routes"][0]["handle"][0]["upstreams"][0]["dial"]="127.0.0.1:1"
            elif change=="route":
                s["config"]["apps"]["http"]["servers"]["ccpc"]["routes"].append({})
            elif change=="protocols":
                s["config"]["apps"]["http"]["servers"]["ccpc"]["protocols"].append("h3")
            else:
                s["config"]["admin"]["listen"]="0.0.0.0:29999"
            with self.assertRaises(RuntimeError): validate(s,digest(s),self.public,digest(self.public))
    def test_ca_pin_mismatch_denied_before_observation(self):
        with patch("caddy_route.loaded") as load,patch("caddy_route.tls_ping") as ping:
            with self.assertRaisesRegex(RuntimeError,"CA differs"):
                verify(self.scope,self.pin,self.public,digest(self.public),b"wrong",https=True)
            load.assert_not_called()
            ping.assert_not_called()
    def test_wrong_scope_pin(self):
        with self.assertRaises(RuntimeError): validate(self.scope,"0"*64,self.public,digest(self.public))

if __name__=="__main__": unittest.main()
