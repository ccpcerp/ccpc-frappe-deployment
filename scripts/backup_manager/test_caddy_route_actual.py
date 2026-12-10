"""Actual Caddy + socket-proxyd + private synthetic frontend fixture.
Called only by the hosted disposable proxy test. No production endpoints.
"""
import copy
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import shutil
import subprocess
import time
from boot_identity import digest
from caddy_route import loaded
from caddy_listener import observe,verify
from boot_evidence import kernel_boot_id
from public_route import tls_ping,PublicRoute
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

def exercise(root,public,stop_proxy,start_proxy):
    assert os.geteuid()==0 and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    binary=Path(os.environ["CCPC_CADDY_BIN"])
    assert binary.is_absolute() and binary.is_file()
    root=root/"caddy";root.mkdir(mode=0o700)
    # Root-owned exact copy only inside fresh disposable fixture.
    local=root/"caddy-bin"
    shutil.copyfile(binary,local)
    local.chmod(0o755)
    binary=local
    public=dict(public,port=free_port())
    key,pem=cert(root,"trusted",public["host"])
    _,wrong=cert(root,"wrong",public["host"])
    public=dict(public,ca=str(pem),files={**public["files"],str(pem):hashlib.sha256(pem.read_bytes()).hexdigest()})
    public_pin=digest(public)
    route=PublicRoute(public,public_pin)
    scope=fixture(public)
    admin=free_port()
    assert admin!=public["port"]
    scope.update(admin_port=admin,cert=str(pem),key=str(key))
    config=scope["config"]
    config["admin"]["listen"]="127.0.0.1:"+str(admin)
    config["apps"]["tls"]["certificates"]["load_files"]=[{"certificate":str(pem),"key":str(key)}]
    pin=digest(scope)
    ca=route.configuration()
    assert ca==pem.read_bytes()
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
            evidence=observe(child.pid,sorted((admin,public["port"])),str(binary),str(pem),str(key))
            custody=dict(schema=1,boot=kernel_boot_id(),route=pin,evidence=evidence)
            custody_pin=digest(custody)
            def check(https=True,cert_bytes=ca):
                assert route.configuration()==ca
                return verify(custody,custody_pin,scope,pin,public,public_pin,cert_bytes,https=https)
            assert check()["https_observed"]
            checked=check(False)
            assert not checked["authorized"] and checked["enrolled_process_listeners_observed"]
            # Wrong pinned socket inode and wrong key hash must be rejected.
            for k,v in (("listeners",[[evidence["listeners"][0][0],evidence["listeners"][0][1]+1],evidence["listeners"][1]]),("key","0"*64)):
                bad=dict(custody,evidence=dict(evidence,**{k:v}))
                try:
                    verify(bad,digest(bad),scope,pin,public,public_pin,ca)
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("Wrong custody evidence accepted")
            print("PASS: Actual exact Caddy process, binary, TCP listeners and TLS file pins; wrong socket and key pin denied",flush=True)
            # Unknown SNI can be rejected by Caddy before any certificate is
            # sent. Accept only a cert verification failure or the observed
            # server TLS alert; unrelated socket/timeouts must fail the test.
            try:
                tls_ping("wrong.example.test","127.0.0.1",public["port"],ca)
            except ssl.SSLCertVerificationError:
                pass
            except ssl.SSLError as e:
                assert e.reason in ("TLSV1_ALERT_INTERNAL_ERROR","TLSV1_UNRECOGNIZED_NAME"),str(e)
            else:
                raise AssertionError("Unknown TLS hostname accepted")
            # Correct SNI with wrong trust MUST reach certificate verification.
            try:
                tls_ping(public["host"],"127.0.0.1",public["port"],wrong.read_bytes())
            except ssl.SSLCertVerificationError:
                pass
            else:
                raise AssertionError("Wrong CA accepted")
            try:
                check(True,wrong.read_bytes())
            except RuntimeError as e:
                assert str(e)=="Caddy CA differs from reviewed public trust pin"
            else:
                raise AssertionError("Unpinned CA accepted")
            assert check()["https_observed"]
            stop_proxy()
            try:
                check()
            except RuntimeError as e:
                assert str(e)=="Public ping status rejected",str(e)
            else:
                raise AssertionError("Held proxy still admitted through Caddy")
            assert check(False)["loaded_route_verified"]
            # Actual one-shot public restoration over the held fixture route.
            import installation_history as hist
            from sites_storage_review import review_digest,INSTALL_PHASES
            work=root/"public-custody"; work.mkdir(mode=0o700)
            remote=root/"fixture-public-anchors"; remote.mkdir(mode=0o700)
            lock=work/"lock"; lock.touch(mode=0o600)
            hs=dict(schema=1,journal=str(work/"journal"),lock=str(lock),
                    plan="a"*64,attempt="b"*64)
            hp=review_digest(hs)
            latest=hist.initialize(hs,hp)
            from capture_local import syncdir
            def ack(value):
                with (remote/hist.name(value["seq"])).open("xb") as f:
                    f.write(hist.encode(value)); f.flush(); os.fsync(f.fileno())
                syncdir(remote)
                return dict(value)
            def read():
                return json.loads(sorted(remote.iterdir())[-1].read_bytes())
            ack(latest)
            for phase in INSTALL_PHASES[1:5]:
                latest=hist.advance(hs,hp,latest,phase); ack(latest)
            from public_route import MigrationPublicRoute
            combined=dict(schema=1,public=public,caddy=scope,listener=custody)
            def runtime():
                # Synthetic fixture-only runtime evidence; no ERPNext or
                # actual continuous writer-exclusion proof.
                assert child.poll() is None
            provider=MigrationPublicRoute(combined,digest(combined),verify_runtime=runtime)
            auth=dict(schema=2,history=hp,latest=latest,attempt="c"*64,route=provider.pinned)
            def invoke(auth=auth):
                return hist.restore_public(hs,hp,auth,review_digest(auth),
                    read_anchor=read,acknowledge=ack,route=provider)
            try:
                invoke(dict(auth,route="0"*64))
            except RuntimeError as e:
                assert "Public route binding mismatch" in str(e)
            else:
                raise AssertionError("Wrong public provider accepted")
            assert not hist.public_path(work/"journal").exists()
            result=invoke()
            assert result["anchor"]["seq"]==6 and read()==result["anchor"]
            assert hist.verify_public_history(hs,hp,read())==read()
            try:
                invoke()
            except RuntimeError as e:
                assert "Prior public attempt" in str(e)
            else:
                raise AssertionError("Public restoration replay accepted")
            assert check()["https_observed"]
            print("PASS: Actual Caddy TLS public restoration through bound phase6 provider and exact systemd socket start",flush=True)
            # Drift the actual loaded config while retaining functional ping.
            changed=copy.deepcopy(config)
            changed["apps"]["http"]["servers"]["ccpc"]["routes"].insert(0,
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
                assert str(e) in ("Loaded Caddy configuration drift","Caddy process, listener or TLS file changed"),str(e)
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
