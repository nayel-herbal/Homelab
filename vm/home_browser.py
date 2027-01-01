"""Open the exact private URL in a dedicated Firefox profile via SSH."""
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import select
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading
import time

from home_tls import HOST, URL


class GrafanaConnect(socketserver.StreamRequestHandler):
    """Accept only CONNECT for the one HTTPS origin. Never terminate TLS here."""
    timeout = 10
    rbufsize = 0

    def handle(self):
        target = self.rfile.readline(512).split()
        if target[:2] != [b"CONNECT", f"{HOST}:443".encode()]:
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            return
        for _ in range(64):
            if self.rfile.readline(4096) == b"\r\n":
                break
        else:
            return
        with socket.socket(socket.AF_UNIX) as upstream:
            upstream.connect(str(self.server.forward))
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            peers = {self.connection: upstream, upstream: self.connection}
            try:
                while ready := select.select(list(peers), [], [], 3600)[0]:
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        peers[source].sendall(data)
            except (ConnectionError, TimeoutError):
                return


@contextmanager
def tunnel(ssh, work):
    forward = work / "grafana.sock"
    command = ssh[:-1] + ["-N", "-o", "ExitOnForwardFailure=yes",
                          "-L", f"{forward}:{HOST}:443", ssh[-1]]
    with subprocess.Popen(command) as proc:
        try:
            for _ in range(150):
                if proc.poll() is not None:
                    raise SystemExit("SSH forwarding stopped")
                if forward.is_socket():
                    break
                time.sleep(0.1)
            else:
                raise SystemExit("SSH forwarding timed out")
            with socketserver.ThreadingTCPServer(("127.77.10.10", 0), GrafanaConnect) as server:
                server.daemon_threads = True
                server.forward = forward
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    yield server.server_address
                finally:
                    server.shutdown()
                    worker.join()
        finally:
            proc.terminate()


def profile(state, directory, proxy):
    tool = shutil.which("certutil") or str(state / "bin/certutil")
    db = f"sql:{directory}"
    subprocess.run([tool, "-N", "-d", db, "--empty-password"], check=True)
    subprocess.run([tool, "-A", "-d", db, "-n", "Homelab Private CA", "-t", "C,,",
                    "-i", state / "pki/ca.crt"], check=True)
    prefs = {
        "network.proxy.type": 1,
        "network.proxy.ssl": proxy[0],
        "network.proxy.ssl_port": proxy[1],
        "network.proxy.failover_direct": False,
        "network.trr.mode": 5,
        "network.dns.disablePrefetch": True,
        "browser.shell.checkDefaultBrowser": False,
        "browser.startup.homepage_override.mstone": "ignore",
        "browser.aboutwelcome.enabled": False,
        "signon.rememberSignons": False,
    }
    (directory / "user.js").write_text("".join(
        f'user_pref("{key}", {json.dumps(value)});\n' for key, value in prefs.items()))


def check_proxy(state, proxy):
    curl = ["curl", "-q", "--proxy", f"http://{proxy[0]}:{proxy[1]}", "--noproxy", "",
            "--max-time", "15", "--cacert", state / "pki/ca.crt", "-fsS"]
    health = subprocess.check_output(curl + [URL + "api/health"])
    if json.loads(health).get("database") != "ok":
        raise SystemExit("Grafana database unavailable")
    print("PASS  Fedora verified the CA, hostname and health through the tunnel")


def open_grafana(state, ssh, browser_mode="interactive"):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        with tunnel(ssh, work) as proxy:
            check_proxy(state, proxy)
            if browser_mode == "check":
                return
            browser = work / "profile"
            browser.mkdir(mode=0o700)
            profile(state, browser, proxy)
            command = ["firefox", "--no-remote", "--profile", browser]
            headless = browser_mode == "headless"
            url = URL
            if headless:
                tag = secrets.token_hex(12)
                url += "login?check=" + tag
                command.extend(["--headless", "--screenshot", work / "login.png"])
            print(f"Opening {URL} through the private tunnel", flush=True)
            subprocess.run(command + [url], check=True, timeout=60 if headless else None)
            if headless:
                # A browser can successfully screenshot a certificate error page.
                # Require the matching request in Nginx's access log as well.
                verify = ("sudo tail -n 500 /var/log/nginx/access.log | "
                          f"grep -F 'GET /login?check={tag} HTTP/' | "
                          "grep -q ' 200 .*Firefox/'")
                subprocess.run(ssh + [verify], check=True)
                print("PASS  Firefox reached the login page with TLS verification enabled")
