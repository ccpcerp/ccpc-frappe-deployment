import unittest
from unittest.mock import patch
from boot_identity import digest
from runtime_inspector import docker_rows,DaemonInspector,validate_daemon_scope

class InspectorTests(unittest.TestCase):
    def test_no_unreviewed_commands(self):
        with patch("runtime_inspector.command") as command:
            for kind,values in (("exec",("x",)),("container",("short",)),("network",("--help",)),
                                ("volume",("valid","valid"))):
                with self.assertRaises(RuntimeError):
                    docker_rows(kind,values)
            command.assert_not_called()

    def test_daemon_pin_and_identity(self):
        entry=dict(unit="docker.service",exe="/usr/bin/dockerd",argv_sha256="a"*64,
                   cgroup="/system.slice/docker.service")
        scope=dict(schema=1,roles={"dockerd":entry})
        pin=digest(scope)
        inspector=DaemonInspector(scope,pin,("dockerd",))
        with patch("runtime_inspector.daemon_observation",return_value=(entry,(10,20,30,40))):
            self.assertEqual(inspector(),{"dockerd":(10,20,30,40)})
        with patch("runtime_inspector.daemon_observation",return_value=(dict(entry,argv_sha256="b"*64),(10,20,30,40))):
            with self.assertRaises(RuntimeError):
                inspector()
        with self.assertRaises(RuntimeError):
            validate_daemon_scope(scope,pin,("dockerd","containerd"))
        with self.assertRaises(RuntimeError):
            DaemonInspector(scope,"0"*64,("dockerd",))
