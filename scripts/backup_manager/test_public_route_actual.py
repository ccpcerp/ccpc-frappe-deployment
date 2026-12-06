"""Actual isolated socket-proxyd forwarding and loaded unit drift proof.

Only disposable unit files on the hosted runner, no production access.
Private HTTP responder is synthetic; TLS is independently tested.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import tempfile
import uuid
from admission_review import admission_dependencies
from boot_identity import digest
from public_route import PublicRoute,verify_frontend_binding,unit_properties,GATE_V2,SOCKET_V2,SERVICE
from test_admission_actual import run
from test_frontend_health_actual import launch_health,stop_health

def exercise_proxy(ids,network,prefix):
    assert os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    responder,health=launch_health(ids,network,prefix)
    try:
        with tempfile.TemporaryDirectory(prefix="ccpc-proxy-ci-") as tmp:
            root=Path(tmp)
            stem="ccpc-proxy-"+uuid.uuid4().hex
            g,s,a=stem+"-gate.service",stem+".socket",stem+".service"
            dep=admission_dependencies(g,s)
            script=Path(__file__).with_name("test_admission_actual.py").resolve()
            proxy="/usr/lib/systemd/systemd-socket-proxyd"
            assert Path(proxy).is_file()
            with socket.socket() as reserve:
                reserve.bind(("127.0.0.1",0))
                port=reserve.getsockname()[1]
            listener="127.0.0.1:"+str(port)
            upstream=health["address"]+":"+str(health["port"])
            contents={
                g:"[Service]\nType=notify\nNotifyAccess=main\nRestart=no\nWatchdogSec=30s\nTimeoutStartSec=8\nExecStart=/usr/bin/python3 -B "+str(script)+" gate "+tmp+" stop\n",
                s:dep["socket"]+"[Socket]\nListenStream="+listener+"\nAccept=no\nService="+a+"\n",
                a:dep["service"]+"[Service]\nExecStart="+proxy+" "+upstream+"\nRestart=no\n",
            }
            created=[]
            try:
                for unit,content in contents.items():
                    p=Path("/run/systemd/system")/unit
                    with p.open("x") as out:
                        out.write(content)
                    created.append(p)
                run("systemctl","daemon-reload")
                props={u:unit_properties(u,k) for u,k in ((g,GATE_V2),(s,SOCKET_V2),(a,SERVICE))}
                # Dummy CA bytes only for pre-admission configuration test;
                # no TLS test or trust authorization is implied.
                ca=root/"fixture-ca.pem"
                ca.write_bytes(b"fixture-only")
                files={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in created+[ca]}
                scope=dict(schema=2,host="erp.example.test",address="127.0.0.1",port=443,
                           ca=str(ca),files=files,gate=g,socket=s,service=a,properties=props,
                           upstream=upstream,listen=listener,watchdog_seconds=30)
                route=PublicRoute(scope,digest(scope))
                assert verify_frontend_binding(scope,digest(scope),health,digest(health))
                other=dict(health,port=8081)
                try:
                    verify_frontend_binding(scope,digest(scope),other,digest(other))
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("Mismatched actual proxy destination accepted")
                assert route.configuration()==b"fixture-only"
                run("systemctl","start",s)
                c=http.client.HTTPConnection("127.0.0.1",port,timeout=4)
                try:
                    c.request("GET","/api/method/ping",headers={"Host":health["host"]})
                    r=c.getresponse()
                    assert r.status==200 and json.loads(r.read())=={"message":"pong"}
                finally:
                    c.close()
                assert route.configuration()==b"fixture-only"
                from test_caddy_route_actual import exercise
                exercise(root,scope,route,
                         lambda:run("systemctl","stop",s,a),
                         lambda:run("systemctl","start",s))
                # Actual unit content drift denied before and after reload.
                path=Path("/run/systemd/system")/a
                with path.open("a") as out:
                    out.write("\n# disposable drift\n")
                for reload in (False,True):
                    if reload:
                        run("systemctl","daemon-reload")
                    try:
                        route.configuration()
                    except RuntimeError:
                        pass
                    else:
                        raise AssertionError("Changed proxy unit accepted")
                print("PASS: Actual socket-proxyd forwards enrolled private HTTP; loaded policy, bound frontend destination and changed unit rejection",flush=True)
            except Exception:
                for u,k in ((g,GATE_V2),(s,SOCKET_V2),(a,SERVICE)):
                    if Path("/run/systemd/system")/u in created:
                        try:
                            print(u,unit_properties(u,k),flush=True)
                        except Exception as exc:
                            print(u,type(exc).__name__,str(exc),flush=True)
                # Only exact disposable fixture unit fields are reported.
                print("Gate state/watchdog:",run("systemctl","show",g,"-p","ActiveState","-p","WatchdogUSec",check=False).stdout.decode(),flush=True)
                print("Socket state/activation:",run("systemctl","show",s,"-p","Listen","-p","Accept","-p","Triggers",check=False).stdout.decode(),flush=True)
                raise
            finally:
                run("systemctl","stop",s,a,g,check=False)
                for p in created:
                    p.unlink()
                run("systemctl","daemon-reload")
    finally:
        stop_health(responder)
