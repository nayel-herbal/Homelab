"""Run as root inside the home guest. Keep Grafana credentials here."""
import base64
import http.client
import secrets
from http.cookies import SimpleCookie
import json
from pathlib import Path
import re
import ssl
from urllib.parse import urlsplit

HOST = "grafana.lab.home.arpa"
TLS = ssl.create_default_context(cafile="/etc/homelab-tls/ca.crt")
SESSION = {}


def request(path, status, credentials=None, extra=None):
    connection = http.client.HTTPSConnection(HOST, context=TLS, timeout=8)
    try:
        headers = {"Content-Type": "application/json", **SESSION, **(extra or {})}
        body = json.dumps(credentials) if credentials else None
        connection.request("POST" if body else "GET", path, body, headers)
        response = connection.getresponse()
        if response.status != status:
            raise SystemExit(f"Unexpected HTTP {response.status} for {path}, expected {status}")
        return response.headers, response.read()
    finally:
        connection.close()


def main():
    headers, _ = request("/", 302)
    location = urlsplit(headers["Location"])
    if location.path != "/login" or location.hostname not in (None, HOST) or location.scheme not in ("", "https"):
        raise SystemExit("Unexpected login redirect")
    request("/api/user", 401)
    request("/api/dashboards/uid/homelab-v1", 401)
    _, login = request("/login", 200)
    script = re.search(rb'<script[^>]+src="(/?public/build/[^"]+\.js)"', login)
    if not script:
        raise SystemExit("Missing Grafana login application")
    request("/" + script[1].decode().lstrip("/"), 200)
    password = Path("/etc/homelab-monitoring/grafana-admin").read_text().strip()
    headers, _ = request("/login", 200, {"user": "admin", "password": password})
    cookies = SimpleCookie()
    for header in headers.get_all("Set-Cookie", []):
        cookies.load(header)
    session = cookies.get("grafana_session")
    if not session or not session["secure"] or not session["httponly"]:
        raise SystemExit("Expected a secure, HTTP-only Grafana session")
    SESSION["Cookie"] = "grafana_session=" + session.value
    try:
        if json.loads(request("/api/user", 200)[1])["login"] != "admin":
            raise SystemExit("Wrong logged-in user")
        dashboard = json.loads(request("/api/dashboards/uid/homelab-v1", 200)[1])
        request(dashboard["meta"]["url"], 200)
        request("/api/live/ws", 101, extra={
            "Origin": f"https://{HOST}", "Connection": "Upgrade", "Upgrade": "websocket",
            "Sec-WebSocket-Key": base64.b64encode(secrets.token_bytes(16)).decode(),
            "Sec-WebSocket-Version": "13",
        })
        if not dashboard["dashboard"]["panels"]:
            raise SystemExit("Missing dashboard panels")
    finally:
        request("/logout", 302)
    print("PASS  trusted HTTPS, login assets, anonymous 401, secure session, dashboard, Grafana Live and logout")


if __name__ == "__main__":
    main()
