"""Actual Caddy + socket-proxyd + private synthetic frontend fixture.
Called only by the hosted disposable proxy test. No production endpoints.
"""
import copy
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import time
from boot_identity import digest
from caddy_route import verify,loaded
from public_route import tls_ping
from test_caddy_route import fixture

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]

def cert(root,stem,host):
    key=root/(stem+".key")
    pem=root/(stem+".pem")
    subprocess.run(("/usr/bin/openssl","req","-x509","-newkey","rsa:2048","-nodes",
        "-days","1","-subj","/CN="+host,"-addext","subjectAltName=DNS:"+host,
        "-keyout",str(key),"-out",str(pem)),check=True,capture_output=True,timeout=15)
    return key,pem

def exercise(root,public,route,stop_proxy,start_proxy):
    assert os.geteuid()==0 and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    binary=Path(os.environ["CCPC_CADDY_BIN"])
    assert binary.is_absolute() and binary.is_file()
    root=root/"caddy";root.mkdir(mode=0o700)
    public=dict(public,port=free_port())
    key,pem=cert(root,"trusted",public["host"])
    _,wrong=cert(root,"wrong",public["host"])
    scope=fixture(public)
    admin=free_port()
    assert admin!=public["port"]
    scope.update(admin_port=admin,cert=str(pem),key=str(key))
    config=scope["config"]
    config["admin"]["listen"]="127.0.0.1:"+str(admin)
    config["apps"]["tls"]["certificates"]["load_files"]=[{"certificate":str(pem),"key":str(key)}]
    pin=digest(scope)
    ca=pem.read_bytes()
    cfg=root/"config.json"
    cfg.write_text(json.dumps(config))
    env={"PATH":"/usr/bin:/bin","HOME":str(root),"XDG_DATA_HOME":str(root/"data"),
         "XDG_CONFIG_HOME":str(root/"config")}
    with (root/"caddy.log").open("wb") as log:
        child=subprocess.Popen((str(binary),"run","--config",str(cfg)),env=env,stdout=log,stderr=log)
        try:
            end=time.monotonic()+10
            while True:
                assert child.poll() is None,"Caddy exited before readiness"
                try:
                    if digest(loaded(admin))==digest(config):
                        break
                except (OSError,RuntimeError):
                    pass
                assert time.monotonic()<end,"Caddy readiness timeout"
                time.sleep(.1)
            def check(https=True,cert_bytes=ca):
                return verify(scope,pin,public,digest(public),cert_bytes,https=https)
            assert check()["https_observed"]
            assert not check(False)["authorized"]
            for host,trust in (("wrong.example.test",ca),(public["host"],wrong.read_bytes())):
                try:
                    tls_ping(host,"127.0.0.1",public["port"],trust)
                except ssl.SSLCertVerificationError:
                    pass
                else:
                    raise AssertionError("Invalid TLS trust accepted")
            stop_proxy()
            try:
                check()
            except (OSError,RuntimeError):
                pass
            else:
                raise AssertionError("Held proxy still admitted through Caddy")
            assert check(False)["loaded_route_verified"]
            start_proxy()
            assert check()["https_observed"]
            # Drift the actual loaded config while retaining functional ping.
            changed=copy.deepcopy(config)
            changed["apps"]["http"]["servers"]["ccpc"]["routes"].append(
                {"match":[{"path":["/fixture-extra"]}],"handle":[{"handler":"static_response","body":"fixture"}]})
            c=http.client.HTTPConnection("127.0.0.1",admin,timeout=4)
            try:
                c.request("POST","/load",json.dumps(changed),{"Content-Type":"application/json"})
                resp=c.getresponse()
                assert resp.status==200, "Fixture reload rejected"
                resp.read()
            finally:
                c.close()
            assert tls_ping(public["host"],"127.0.0.1",public["port"],ca)
            try:
                check(False)
            except RuntimeError as e:
                assert str(e)=="Loaded Caddy configuration drift",str(e)
            else:
                raise AssertionError("Drifted loaded config accepted")
            print("PASS: Actual Caddy TLS through guarded socket-proxyd, wrong CA/host denied, hold/resume and healthy-ping config drift denied",flush=True)
        except BaseException:
            log.flush()
            print("CADDY DISPOSABLE FIXTURE LOG:",(root/"caddy.log").read_text()[-6000:],flush=True)
            raise
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)
