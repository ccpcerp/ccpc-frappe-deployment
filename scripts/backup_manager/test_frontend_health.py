import unittest
from unittest.mock import patch
from boot_identity import digest
from frontend_health import FrontendHealth,validate
from test_recurring_capture import IDS

class HealthTests(unittest.TestCase):
    def setUp(self):
        self.scope=dict(schema=1,frontend=IDS["frontend"],network="fixture",
                        address="10.253.1.7",source="10.253.1.1",bridge="br-fixture",
                        port=8080,host="ccpcerp.local")
        self.pin=digest(self.scope)
    def test_scope_rejects_bad_values(self):
        for change in (dict(host="evil\\r\\nHost: x"),dict(address="127.0.0.1"),
                       dict(port=True),dict(bridge="--help")):
            s=dict(self.scope,**change)
            with self.assertRaises(RuntimeError):
                validate(s,digest(s))
        with self.assertRaises(RuntimeError):
            validate(self.scope,"0"*64)
    def test_health_checks_route_and_identity(self):
        obj=dict(Id=IDS["frontend"],State=dict(Running=True,Paused=False,Pid=99,
                 StartedAt="fixture"),NetworkSettings={"Networks":{"fixture":{
                 "IPAddress":self.scope["address"],"IPAMConfig":{"IPv4Address":self.scope["address"]},
                 "EndpointID":"a"*64}}})
        h=FrontendHealth(self.scope,self.pin)
        with patch("frontend_health.inspect_containers",return_value={"frontend":obj}),patch(
                "frontend_health.route",return_value=("br-fixture","10.253.1.1")),patch(
                "frontend_health.ping",return_value=True) as p:
            self.assertTrue(h(IDS))
            p.assert_called_once()
        with patch("frontend_health.inspect_containers",return_value={"frontend":obj}),patch(
                "frontend_health.route",return_value=("wrong","10.253.1.1")),patch(
                "frontend_health.ping") as p:
            with self.assertRaises(RuntimeError):
                h(IDS)
            p.assert_not_called()
