"""Offline renewal and rollback checks with disposable keys."""
import http.server
import os
import socket
import ssl
import threading
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import home_cert_guest as guest
import home_tls as tls


class RenewalTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.state = Path(work.name)
        self.guest = self.state / "guest"
        self.guest.mkdir()
        key = self.guest / "grafana.key"
        tls.openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-out", key)
        key.chmod(0o600)
        # Stand in for SSH by returning a real CSR without exposing the key.
        self.ssh = ["sh", "-c", 'openssl req -new -key "$0" -subj /CN=grafana.lab.home.arpa', str(key)]
        self.pki = tls.issue(self.state, self.ssh)
        self.leaf = self.pki / "grafana.crt"
        for name in ("grafana.crt", "ca.crt"):
            shutil.copyfile(self.pki / name, self.guest / name)

    def test_threshold(self):
        original = self.leaf.read_bytes()
        ca = (self.pki / "ca.crt").read_bytes()
        seen = []
        def activate(path):
            seen.append(path.read_bytes())
        tls.issue(self.state, self.ssh, activate=activate)
        self.assertEqual(seen, [original])
        # Issue a valid short-lived leaf, then exercise the real 21-day threshold.
        csr = tls.openssl("req", "-new", "-key", self.guest / "grafana.key",
                          "-subj", f"/CN={tls.HOST}")
        extensions = self.state / "extensions"
        extensions.write_text(tls.EXTENSIONS)
        tls.openssl("x509", "-req", "-CA", self.pki / "ca.crt", "-extfile", extensions,
                    "-CAkey", self.pki / "ca.key", "-set_serial", "123", "-days", "10",
                    "-out", self.leaf, data=csr)
        tls.openssl("verify", "-CAfile", self.pki / "ca.crt", "-purpose", "sslserver",
                    "-verify_hostname", tls.HOST, self.leaf)
        short = self.leaf.read_bytes()
        tls.issue(self.state, self.ssh, activate=activate)
        self.assertNotEqual(seen[-1], short)
        self.assertEqual(seen[-1], self.leaf.read_bytes())
        tls.openssl("x509", "-in", self.leaf, "-noout", "-checkend", str(tls.RENEW))
        self.assertEqual((self.pki / "ca.crt").read_bytes(), ca)

    def test_rollback(self):
        old = self.leaf.read_bytes()
        with patch.object(guest, "DIR", self.guest), patch.object(guest, "reload_nginx") as reload:
            reload.side_effect = [RuntimeError("test reload failure"), None]
            with self.assertRaisesRegex(RuntimeError, "test reload failure"):
                tls.issue(self.state, self.ssh, force=True, activate=lambda path: guest.activate(
                    self.guest / "grafana.crt", self.guest / "grafana.key", path.read_bytes()))
            self.assertEqual(reload.call_count, 2)
        self.assertEqual(self.leaf.read_bytes(), old)
        self.assertEqual((self.guest / "grafana.crt").read_bytes(), old)
        self.assertFalse((self.guest / "ca.key").exists())

    def test_served_certificate(self):
        class Health(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/api/health" or self.headers["Host"] != tls.HOST:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"database":"ok"}')

            def log_message(self, *args):
                pass

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.guest / "grafana.crt", self.guest / "grafana.key")
        connect = socket.create_connection
        with http.server.HTTPServer(("127.0.0.1", 0), Health) as server:
            server.socket = context.wrap_socket(server.socket, server_side=True)
            server.timeout = 5
            worker = threading.Thread(target=server.handle_request, daemon=True)
            worker.start()
            with patch.object(guest, "DIR", self.guest), patch.object(
                    socket, "create_connection", lambda addr, timeout: connect(server.server_address, timeout)):
                guest.check_served(self.leaf.read_bytes())
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive())

    def test_clock_skew(self):
        start = tls.openssl("x509", "-in", self.leaf, "-noout", "-startdate")
        instant = ssl.cert_time_to_seconds(start.decode().strip().split("=", 1)[1])
        with patch.object(guest.time, "sleep") as sleep, patch.object(guest.time, "time") as now:
            now.return_value = instant - 1
            guest.wait_for_validity(self.leaf)
            sleep.assert_called_once_with(1.1)
            now.return_value = instant - 31
            with self.assertRaisesRegex(ValueError, "clocks"):
                guest.wait_for_validity(self.leaf)
            sleep.assert_called_once()

    def test_missing_ca(self):
        empty = self.state / "empty"
        (empty / "pki").mkdir(mode=0o700, parents=True)
        with self.assertRaises(SystemExit):
            tls.issue(empty, self.ssh, activate=lambda _: self.fail("Unexpected activation"))
        self.assertFalse((empty / "pki/ca.key").exists())


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
