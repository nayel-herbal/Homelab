"""Offline profile regression tests. No running libvirt or sudo required."""
from pathlib import Path
import tempfile
import unittest
import uuid
import xml.etree.ElementTree as ET

import home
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
