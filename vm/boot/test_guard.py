"""No live service calls. Exercise failure paths and rollback on temporary files."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, call

import guard
import install


class BootTests(unittest.TestCase):
    def test_denied_before_creation(self):
        with patch.object(guard, "out") as command, patch.object(
                guard, "wait_ready", side_effect=RuntimeError("missing filter")):
            with self.assertRaises(RuntimeError):
                guard.main("start")
            command.assert_not_called()

    def test_existing_guest(self):
        with patch.object(guard, "wait_ready"), patch.object(
                guard, "guest", return_value="existing"), patch.object(guard, "out") as command:
            guard.main("start")
            command.assert_not_called()

    def test_start_only_system_domain(self):
        with patch.object(guard, "wait_ready"), patch.object(
                guard, "guest", side_effect=[None, "expected"]), patch.object(
                guard, "out", return_value="created") as command:
            guard.main("start")
            command.assert_called_once_with("virsh", "-c", "qemu:///system", "create",
                                            str(guard.ROOT / "domain.xml"), "--validate")

    def test_incomplete_libvirt(self):
        rules = '''chain forward { hook forward jump guest_input jump guest_output }
chain guest_input { oif "virbr-lab" counter reject }
chain guest_output { iif "virbr-lab" counter reject }'''
        guard.chains(rules, False)
        with self.assertRaises(RuntimeError):
            guard.chains(rules, True)
        for text in ("hook forward", "jump guest_input", "jump guest_output",
                     'oif "virbr-lab"', 'iif "virbr-lab"'):
            with self.assertRaises(RuntimeError):
                guard.chains(rules.replace(text, ""), False)

    def test_remove_preserves_foreign_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(install, "run") as run:
            root, system = Path(tmp) / "boot", Path(tmp) / "units"
            root.mkdir()
            for name in (*install.FILES, "managed-v1"):
                (root / name).touch()
            for path, src in install.UNITS.items():
                dest = system / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes((install.SRC / src).read_bytes())
            with patch.object(install, "ROOT", root), patch.object(install, "SYSTEM", system):
                (root / "unexpected").touch()
                with self.assertRaises(RuntimeError):
                    install.remove()
                run.assert_not_called()
                (root / "unexpected").unlink()
                install.remove()
                install.remove()
                self.assertFalse(root.exists())
                self.assertEqual(run.call_args_list, [
                    call("systemctl", "disable", install.UNIT), call("systemctl", "daemon-reload")])


if __name__ == "__main__":
    unittest.main()
