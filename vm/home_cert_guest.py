"""Receive a public leaf over SSH. Run only on the Debian home guest."""
import base64
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time

HOST = "grafana.lab.home.arpa"
DIR = Path("/etc/homelab-tls")


def check_served(pem):
    ctx = ssl.create_default_context(cafile=str(DIR / "ca.crt"))
    with socket.create_connection(("10.77.10.10", 443), timeout=4) as raw:
        with ctx.wrap_socket(raw, server_hostname=HOST) as tls:
            if tls.getpeercert(binary_form=True) != ssl.PEM_cert_to_DER_cert(pem.decode()):
                raise ValueError("Unexpected certificate served")
            tls.sendall(f"GET /api/health HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n".encode())
            with http.client.HTTPResponse(tls) as response:
                response.begin()
                if response.status != 200 or json.load(response).get("database") != "ok":
                    raise ValueError("Grafana health check failed")


def reload_nginx():
    subprocess.run(["nginx", "-t"], check=True, timeout=10)
    subprocess.run(["systemctl", "reload", "nginx"], check=True, timeout=15)


def install(pem):
    leaf = DIR / "grafana.crt"
    key = DIR / "grafana.key"
    if key.is_symlink() or key.stat().st_uid or key.stat().st_mode & 0o077:
        raise ValueError("Unsafe server key permissions")
    if (DIR / "ca.key").exists() or leaf.is_symlink():
        raise ValueError("Unexpected PKI layout")
    activate(leaf, key, pem)


def wait_for_validity(path):
    start = subprocess.check_output(
        ["openssl", "x509", "-in", path, "-noout", "-startdate"], text=True
    ).strip().removeprefix("notBefore=")
    delay = ssl.cert_time_to_seconds(start) - time.time()
    if delay > 30:
        raise ValueError("Certificate not yet valid. Check Fedora and Debian clocks.")
    if delay > 0:
        time.sleep(delay + 0.1)


def activate(leaf, key, pem):
    old = leaf.read_bytes()
    if old == pem:
        check_served(pem)
        print("PASS HTTPS certificate unchanged, Grafana healthy")
        return
    with tempfile.TemporaryDirectory(dir=DIR) as tmp:
        new, previous = Path(tmp) / "new.crt", Path(tmp) / "previous.crt"
        new.write_bytes(pem)
        new.chmod(0o644)
        wait_for_validity(new)
        subprocess.run(["openssl", "verify", "-CAfile", DIR / "ca.crt", "-purpose",
                        "sslserver", "-verify_hostname", HOST, new], check=True)
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(new, key)
        os.link(leaf, previous)
        new.replace(leaf)
        try:
            reload_nginx()
            for attempt in range(10):
                try:
                    check_served(pem)
                    break
                except (OSError, ValueError, http.client.HTTPException):
                    if attempt == 9:
                        raise
                    time.sleep(1)
        except BaseException:
            previous.replace(leaf)
            print("Activation failed. Restored previous certificate.", file=sys.stderr)
            reload_nginx()
            raise
    print("PASS renewed certificate served, Grafana healthy")


if __name__ == "__main__":
    install(base64.b64decode(sys.argv[1], validate=True))
