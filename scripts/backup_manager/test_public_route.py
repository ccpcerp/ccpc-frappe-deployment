import hashlib
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import HTTPServer,BaseHTTPRequestHandler
from unittest.mock import patch
from boot_identity import digest
from public_route import PublicRoute,validate,tls_ping,stable_exec,watchdog_config,watchdog_runtime,verify_frontend_binding,COMMON,GATE,SOCKET,SERVICE

class RouteTests(unittest.TestCase):
    def setUp(self):
        g,s,a="ccpc-test-gate.service","ccpc-test.socket","ccpc-test.service"
        def props(unit,keys):
            return dict({k:"" for k in keys},Id=unit,LoadState="loaded",NeedDaemonReload="no",
                        FragmentPath="/etc/systemd/system/"+unit)
        p={g:props(g,GATE),s:props(s,SOCKET),a:props(a,SERVICE)}
        p[g].update(Type="notify",NotifyAccess="main",Restart="no",WatchdogUSec="12s")
        p[s].update(BindsTo=g,After=g,Accept="no",Service=a,Listen="127.0.0.1:8080 (Stream)")
        p[a].update(BindsTo=g+" "+s,After=g+" "+s,Restart="no",PrivateNetwork="no")
        self.data=b"fixture"
        self.scope=dict(schema=1,host="erp.example.test",address="192.168.50.186",port=443,
                        ca="/etc/ccpc/ca.pem",gate=g,socket=s,service=a,properties=p,
                        files={path:hashlib.sha256(self.data).hexdigest() for path in
                               ["/etc/ccpc/ca.pem"]+[x["FragmentPath"] for x in p.values()]})
        self.pin=digest(self.scope)
    def test_policy_and_pin(self):
        self.assertEqual(validate(self.scope,self.pin),self.scope)
        self.scope["properties"][self.scope["socket"]]["BindsTo"]=""
        with self.assertRaises(RuntimeError):
            validate(self.scope,digest(self.scope))
    def upgrade_exact(self):
        proxy="/usr/lib/systemd/systemd-socket-proxyd"
        self.scope.update(schema=2,upstream="10.253.1.7:8080",listen="127.0.0.1:8080",watchdog_seconds=12)
        self.scope["properties"][self.scope["gate"]].pop("WatchdogUSec")
        p_socket=self.scope["properties"][self.scope["socket"]]
        p_socket["Triggers"]=p_socket.pop("Service")
        self.scope["properties"][self.scope["service"]]["ExecStart"]=proxy+" | "+proxy+" "+self.scope["upstream"]
        self.pin=digest(self.scope)

    def test_frontend_binding(self):
        health=dict(schema=1,frontend="a"*64,network="fixture",address="10.253.1.7",
                    source="10.253.1.1",bridge="br-fixture",port=8080,host="ccpcerp.local")
        with self.assertRaisesRegex(RuntimeError,"Exact upstream"):
            verify_frontend_binding(self.scope,self.pin,health,digest(health))
        self.upgrade_exact()
        self.assertTrue(verify_frontend_binding(self.scope,self.pin,health,digest(health)))
        for change in (dict(address="10.253.1.8"),dict(port=8081)):
            wrong=dict(health,**change)
            with self.assertRaisesRegex(RuntimeError,"Proxy upstream differs"):
                verify_frontend_binding(self.scope,self.pin,wrong,digest(wrong))

    def test_stable_loaded_exec_and_proxy_destination(self):
        p="/usr/lib/systemd/systemd-socket-proxyd"
        raw="{ path="+p+" ; argv[]="+p+" 10.253.1.7:8080 ; ignore_errors=no ; start_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }"
        expected=p+" | "+p+" 10.253.1.7:8080"
        self.assertEqual(stable_exec(raw),expected)
        self.assertEqual(stable_exec(raw.replace("pid=0","pid=123")),expected)
        for bad in (raw+raw,raw.replace("ignore_errors=no","ignore_errors=yes")):
            with self.assertRaises(RuntimeError):
                stable_exec(bad)
        self.scope.update(schema=2,upstream="10.253.1.7:8080",listen="127.0.0.1:8080",watchdog_seconds=12)
        self.scope["properties"][self.scope["gate"]].pop("WatchdogUSec")
        p_socket=self.scope["properties"][self.scope["socket"]]
        p_socket["Triggers"]=p_socket.pop("Service")
        self.scope["properties"][self.scope["service"]]["ExecStart"]=expected
        validate(self.scope,digest(self.scope))
        for bad in (dict(self.scope,upstream="10.253.1.8:8080"),dict(self.scope,listen="0.0.0.0:8080")):
            with self.assertRaises(RuntimeError):
                validate(bad,digest(bad))

    def test_watchdog_state_and_config(self):
        watchdog_config(b"[Service]\nWatchdogSec=12s\n",12)
        for raw in (b"[Service]\nWatchdogSec=0\n",b"WatchdogSec=12s\nWatchdogSec=0\n"):
            with self.assertRaises(RuntimeError):
                watchdog_config(raw,12)
        with patch("public_route.unit_properties",return_value={"ActiveState":"inactive","WatchdogUSec":"infinity"}):
            watchdog_runtime("ccpc-test-gate.service",12)
        with patch("public_route.unit_properties",return_value={"ActiveState":"active","WatchdogUSec":"12s"}):
            watchdog_runtime("ccpc-test-gate.service",12)
        with patch("public_route.unit_properties",return_value={"ActiveState":"active","WatchdogUSec":"infinity"}):
            with self.assertRaises(RuntimeError):
                watchdog_runtime("ccpc-test-gate.service",12)

    def test_configuration_and_dns(self):
        h=PublicRoute(self.scope,self.pin)
        with patch("public_route.trusted_bytes",return_value=self.data),patch(
                "public_route.unit_properties",side_effect=lambda u,k:self.scope["properties"][u]),patch(
                "public_route.socket.getaddrinfo",return_value=[(0,0,0,"",("127.0.0.1",443))]),patch(
                "public_route.tls_ping") as ping:
            self.assertEqual(h.configuration(),self.data)
            with self.assertRaises(RuntimeError):
                h.public_verified()
            ping.assert_not_called()
        with patch("public_route.trusted_bytes",return_value=b"changed"):
            with self.assertRaises(RuntimeError):
                h.configuration()

class ActualTLS(unittest.TestCase):
    def test_verified_tls_and_negative_cases(self):
        with tempfile.TemporaryDirectory(prefix="ccpc-tls-ci-") as tmp:
            root=Path(tmp)
            def cert(host,stem):
                key=root/(stem+".key"); pem=root/(stem+".pem")
                subprocess.run(("/usr/bin/openssl","req","-x509","-newkey","rsa:2048","-nodes",
                                "-days","1","-subj","/CN="+host,"-addext","subjectAltName=DNS:"+host,
                                "-keyout",str(key),"-out",str(pem)),check=True,capture_output=True,timeout=15)
                return key,pem
            key,pem=cert("erp.example.test","trusted")
            _,wrong=cert("erp.example.test","wrong")
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path!="/api/method/ping" or self.headers["Host"]!="erp.example.test":
                        self.send_error(404);return
                    raw=b'{"message":"pong"}'
                    self.send_response(200);self.send_header("Content-Type","application/json")
                    self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
                def log_message(self,*args): pass
            server=HTTPServer(("127.0.0.1",0),Handler)
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(pem,key)
            server.socket=ctx.wrap_socket(server.socket,server_side=True)
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                port=server.server_port
                self.assertTrue(tls_ping("erp.example.test","127.0.0.1",port,pem.read_bytes()))
                with self.assertRaises(ssl.SSLCertVerificationError):
                    tls_ping("wrong.example.test","127.0.0.1",port,pem.read_bytes())
                with self.assertRaises(ssl.SSLCertVerificationError):
                    tls_ping("erp.example.test","127.0.0.1",port,wrong.read_bytes())
            finally:
                server.shutdown();server.server_close();thread.join(timeout=5)
