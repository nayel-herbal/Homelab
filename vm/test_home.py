"""Offline profile regression tests. No running libvirt or sudo required."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import uuid
import xml.etree.ElementTree as ET

import home
import home_policy
import home_tls
import subprocess
import sys
import lab


class Profiles(unittest.TestCase):
    def test_domains(self):
        instance = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as tmp:
            session = lab.write_domain(Path(tmp), lab.NAME, instance).read_text()
            self.assertIn("hostfwd=tcp:127.0.0.1:2223-:22", session)
            self.assertIn("hostfwd=tcp:127.0.0.1:8081-:80", session)
            self.assertEqual(lab.VIRSH[-1], "qemu:///session")
            self.assertEqual(lab.ssh_command()[-1], "lab@127.0.0.1")
        candidate = ET.fromstring(home.domain(instance))
        self.assertEqual(home.VIRSH[-1], "qemu:///system")
        self.assertNotEqual(candidate.findtext("name"), lab.NAME)
        self.assertEqual(candidate.find("devices/interface/source").get("network"), home.NET)
        for disk in candidate.findall("devices/disk/source"):
            self.assertEqual(Path(disk.get("file")).parent, home.IMAGES / instance)

    def test_reject_forwarding_or_unrelated_network(self):
        home.check_network(home.NETWORK)
        for fragment in ("<forward mode='nat'/>", "<forward mode='route'/>"):
            root = ET.parse(home.NETWORK_XML).getroot()
            root.append(ET.fromstring(fragment))
            with self.assertRaises(SystemExit):
                home.check_network(root)
        root = ET.parse(home.NETWORK_XML).getroot()
        root.find("uuid").text = str(uuid.uuid4())
        with self.assertRaises(SystemExit):
            home.check_network(root)

    def test_network_modes(self):
        for filtered in (True, False):
            root = ET.fromstring(home_policy.network_xml(filtered))
            home.check_network(root, filtered)
            with self.assertRaises(SystemExit):
                home.check_network(root, not filtered)

    def test_private_dns_scope(self):
        for filtered in (False, True):
            root = ET.fromstring(home_policy.network_xml(filtered, dns=True))
            self.assertEqual(home.has_dns(root), filtered)
        root.find("domain").set("register", "yes")
        with self.assertRaises(SystemExit):
            home.has_dns(root)
        root.find("domain").set("register", "no")
        root.find("dns/host").set("ip", "192.168.1.1")
        with self.assertRaises(SystemExit):
            home.has_dns(root)

    def test_dns_guard(self):
        rules = list(home_policy.guard_rules())
        self.assertEqual({r[r.index("-p") + 1] for r in rules}, {"tcp", "udp"})
        for rule in rules:
            self.assertEqual(rule[4:9], ("!", "-i", "virbr-lab", "-d", "10.77.10.1"))
            self.assertEqual(rule[-4:], ("--dport", "53", "-j", "DROP"))

    def test_guard_drift(self):
        full = "\n".join(home.shlex.join(rule) for rule in home_policy.guard_rules())
        partial = full.splitlines()[0]
        for active, permanent in [(full, partial), (partial, full)]:
            with mock.patch.object(lab, "output", side_effect=[active, permanent]):
                with self.assertRaisesRegex(SystemExit, "DNS protection"):
                    home.check_dns_guards()

    def test_dns_repeat_only_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "instance-id").write_text(str(uuid.uuid4()))
            with (mock.patch.object(home, "STATE", Path(tmp)),
                  mock.patch.object(lab, "output", return_value=home_policy.network_xml(True, True)),
                  mock.patch.object(home, "run") as run,
                  mock.patch.object(home, "manage") as manage):
                home.change_policy("dns")
                run.assert_not_called()
                manage.assert_called_once_with("check")

    def test_lab_policies(self):
        pairs = set()
        for path, data in home_policy.files().items():
            root = ET.fromstring(data)
            self.assertEqual(root.get("target"), "DROP")
            if root.tag == "policy":
                pair = tuple(root.find(tag).get("name") for tag in ("ingress-zone", "egress-zone"))
                self.assertIn("hlab", pair)
                pairs.add(pair)
                if pair == ("ANY", "hlab"):
                    self.assertIsNone(root.find(".//accept"))
                if pair == ("hlab", "FedoraWorkstation"):
                    self.assertEqual(root.find(".//port").get("port"), "443")
                    self.assertIn("192.168.0.0/16", home_policy.EXCLUDE)
        self.assertEqual(len(pairs), 4)

    def test_failed_checks_restore_isolation(self):
        original = home_policy.network_xml(False)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "instance-id").write_text(str(uuid.uuid4()))
            with (mock.patch.object(home, "STATE", Path(tmp)),
                  mock.patch.object(lab, "output", return_value=original),
                  mock.patch.object(home, "run") as run,
                  mock.patch.object(home, "manage", side_effect=[None, SystemExit(1), None])):
                with self.assertRaises(SystemExit):
                    home.change_policy("filter")
                self.assertEqual([call.args[-2] for call in run.call_args_list], ["filter", "isolate"])

    def test_isolated_guest_cannot_deploy(self):
        with mock.patch.object(home, "network", return_value=False), mock.patch.object(lab, "deploy") as deploy:
            with self.assertRaisesRegex(SystemExit, "home-filter"):
                home.manage("deploy")
            deploy.assert_not_called()

    def test_home_deploy_uses_only_candidate_ssh(self):
        ssh = lab.ssh_command(str(home.GUEST.ip), 22, home.STATE)
        instance = str(uuid.uuid4())
        with (mock.patch.object(lab, "wait_for_ssh") as wait,
              mock.patch.object(lab, "ssh_command", side_effect=AssertionError("session SSH")),
              mock.patch.object(lab.subprocess, "check_output", return_value=b"archive"),
              mock.patch.object(lab.subprocess, "run") as run):
            lab.deploy(ssh, instance)
            wait.assert_called_once_with(ssh, instance)
            self.assertEqual(run.call_args.args[0][:-1], ssh)

    def test_certificate_reuse_and_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            home_tls.openssl("req", "-new", "-nodes", "-newkey", "ec",
                             "-pkeyopt", "ec_paramgen_curve:prime256v1",
                             "-keyout", state / "test.key", "-out", state / "test.csr",
                             "-subj", "/CN=ignored")
            fake_ssh = [sys.executable, "-c", "import sys; print(open(sys.argv[1]).read())",
                        str(state / "test.csr")]
            pki = home_tls.issue(state, fake_ssh)
            cert = (pki / "grafana.crt").read_bytes()
            home_tls.issue(state, fake_ssh)
            self.assertEqual(cert, (pki / "grafana.crt").read_bytes())
            self.assertEqual((pki / "ca.key").stat().st_mode & 0o777, 0o600)
            result = subprocess.run(["openssl", "verify", "-CAfile", pki / "ca.crt",
                                     "-verify_hostname", "wrong.lab.home.arpa",
                                     pki / "grafana.crt"], capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_tls_archive_only_includes_public_certificates(self):
        with (mock.patch.object(lab, "wait_for_ssh"),
              mock.patch.object(lab.subprocess, "check_output", return_value=b"archive") as archive,
              mock.patch.object(lab.subprocess, "run")):
            lab.deploy(["ssh", "test"], "instance", Path("/test/pki"))
            self.assertEqual(archive.call_args.args[0][-3:],
                             [Path("/test/pki"), "ca.crt", "grafana.crt"])

    def test_cloud_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            instances = set()
            for name, config in [(lab.NAME, None), (home.NAME, home.CONFIG)]:
                state = Path(tmp) / name
                state.mkdir()
                instance = lab.prepare_seed(state, name, config)
                self.assertEqual(instance, lab.prepare_seed(state, name, config))
                instances.add(instance)
                iso = ["isoinfo", "-R", "-i", state / "seed.iso"]
                user = lab.output(iso + ["-x", "/user-data"])
                self.assertIn(f"hostname: {name}", user)
                self.assertIn(instance, user)
                self.assertEqual("/network-config" in lab.output(iso + ["-f"]), bool(config))
                if config:
                    network = lab.output(iso + ["-x", "/network-config"])
                    self.assertIn(str(home.GUEST), network)
                    self.assertIn(home.MAC, network)
            self.assertEqual(len(instances), 2)


if __name__ == "__main__":
    unittest.main()
