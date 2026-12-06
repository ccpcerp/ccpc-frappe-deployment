"""Hosted private network namespace, real TCP and HTTP route proof."""
import os
import subprocess
from boot_identity import digest
from frontend_health import FrontendHealth, route
from runtime_inspector import inspect_containers
from test_admission_actual import wait
from test_boot_topology_actual import one

RESPONDER = """import http.server,sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path!="/api/method/ping" or self.headers.get("Host")!="ccpcerp.local":
            self.send_error(404);return
        raw=b'{"message":"pong"}'
        self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
    def log_message(self,*args): pass
http.server.ThreadingHTTPServer((sys.argv[1],8080),H).serve_forever()
"""
def launch_health(ids,network,prefix):
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert one("network","inspect",network)["Labels"]["ccpc.fixture"]==prefix
    frontend=inspect_containers(ids)["frontend"]
    assert frontend["Config"]["Labels"]["ccpc.fixture"]==prefix
    address=frontend["NetworkSettings"]["Networks"][prefix]["IPAddress"]
    bridge,source=route(address)
    scope=dict(schema=1,frontend=ids["frontend"],network=prefix,address=address,
               source=source,bridge=bridge,port=8080,host="ccpcerp.local")
    responder=subprocess.Popen(("/usr/bin/nsenter","--target",str(frontend["State"]["Pid"]),
                               "--net","/usr/bin/python3","-B","-c",RESPONDER,address))
    try:
        h=FrontendHealth(scope,digest(scope))
        def ready():
            try:
                return h(ids)
            except (OSError,RuntimeError):
                return False
        wait(ready)
        return responder,scope
    except BaseException:
        stop_health(responder)
        raise

def stop_health(responder):
    if responder.poll() is None:
        responder.terminate()
        responder.wait(timeout=5)

def exercise_health(ids,network,prefix):
    responder,scope=launch_health(ids,network,prefix)
    h=FrontendHealth(scope,digest(scope))
    try:
        for bad in (dict(scope,host="wrong.local"),dict(scope,bridge="wrong-bridge")):
            try:
                FrontendHealth(bad,digest(bad))(ids)
            except RuntimeError:
                pass
            else:
                raise AssertionError("Incorrect route or HTTP host accepted")
        print("PASS: Actual private frontend bridge and HTTP ping; wrong route/Host rejected",flush=True)
    finally:
        stop_health(responder)
    try:
        h(ids)
    except OSError:
        pass
    else:
        raise AssertionError("Stopped health responder accepted")
    print("PASS: Actual frontend health failure denied",flush=True)
