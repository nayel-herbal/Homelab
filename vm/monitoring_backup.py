"""Private monitoring backup, isolated restore and end-to-end verification."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlencode

BASE = Path.home() / ".local/share/HomelabV1-Backups"
HOME = Path.home() / ".local/share/HomelabV1-Home"
PROJECT = Path("/opt/homelab-monitoring")
SERVICES = ("grafana", "prometheus")
METRICS = ("up", "node_cpu_seconds_total", "node_memory_MemAvailable_bytes",
           "node_filesystem_avail_bytes", "node_network_receive_bytes_total")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def inspect_services():
    states = {}
    for service in SERVICES:
        name = f"homelab-monitoring-{service}-1"
        obj = json.loads(docker("inspect", name))[0]
        require(obj["State"]["Running"], f"{service} is stopped")
        volume = f"homelab-monitoring_{service}-data"
        mount, = [m for m in obj["Mounts"] if m.get("Name") == volume]
        states[service] = dict(id=obj["Id"], image=obj["Image"], pid=obj["State"]["Pid"],
                               volume=mount["Source"], ref=obj["Config"]["Image"])
    return states


def runtime():
    states = inspect_services()
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for name, paths in (("grafana", ["usr/share/grafana/" + f for f in
                                         ("bin/grafana", "public", "conf")]),
                            ("prometheus", ["bin/prometheus"])):
            root = Path(f"/proc/{states[name]['pid']}/root")
            for path in paths:
                tar.add(root / path, arcname=path)
    require(inspect_services() == states, "Source containers changed")


def source(action, target):
    import lab
    instance = (HOME / "instance-id").read_text().strip()
    ssh = lab.ssh_command("10.77.10.10", 22, HOME)
    ssh[ssh.index("StrictHostKeyChecking=accept-new")] = "StrictHostKeyChecking=yes"
    lab.wait_for_ssh(ssh, instance)
    with target.open("xb") as out:
        flag = " --allow-prometheus-stop" if action == "capture" else ""
        subprocess.run(ssh + ["sudo python3 -I - " + action + flag],
                       input=Path(__file__).read_bytes(), stdout=out, check=True)


def api(port, path, headers=None, body=None, host="127.0.0.1"):
    conn = http.client.HTTPConnection(host, port, timeout=30)
    try:
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body), headers or {})
        response = conn.getresponse()
        require(response.status == 200, f"HTTP {response.status} for {path.split('?')[0]}")
        return json.load(response)
    finally:
        conn.close()


def history(at, host="127.0.0.1"):
    results = {}
    for metric in METRICS:
        query = urlencode({"query": metric + '{job="node-exporter"}[7d]', "time": at})
        data = api(9090, "/api/v1/query?" + query, host=host)
        require(data["status"] == "success" and not data.get("warnings"), "Prometheus query error")
        rows = data["data"]["result"]
        rows.sort(key=lambda r: json.dumps(r["metric"], sort_keys=True))
        times = [point[0] for row in rows for point in row["values"]]
        require(len(times) > 1 and max(times) > min(times), f"No history for {metric}")
        results[metric] = [len(rows), len(times), min(times), max(times),
                           hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()]
    return results


def sqlite_check(db):
    require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "Bad SQLite backup")
    dashboards = db.execute("SELECT name FROM resource WHERE resource='dashboards' ORDER BY name").fetchall()
    require(dashboards, "Missing dashboard resources")
    return [r[0] for r in dashboards]


def capture():
    import signal
    states = inspect_services()
    prom = states["prometheus"]
    root = Path(prom["volume"])
    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="hl-backup-") as tmp:
        folder = Path(tmp)
        for service in SERVICES:
            shutil.copytree(PROJECT / service, folder / service)
        for filename in ("compose.yaml", "compose.override.yaml"):
            shutil.copyfile(PROJECT / filename, folder / filename)
        db = Path(states["grafana"]["volume"]) / "grafana.db"
        require(not any((db.parent / "plugins").iterdir()), "External plugins need a separate backup")
        source_db = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        copy = sqlite3.connect(folder / "grafana.db")
        try:
            source_db.backup(copy)
            dashboards = sqlite_check(copy)
        finally:
            copy.close()
            source_db.close()
        at = int(time.time()) - 45
        with open("/proc/self/ns/net", "rb") as orig, open(f"/proc/{prom['pid']}/ns/net", "rb") as ns:
            os.setns(ns.fileno(), os.CLONE_NEWNET)
            try:
                reference = history(at, "10.77.30.3")
            finally:
                os.setns(orig.fileno(), os.CLONE_NEWNET)
        sizes = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
        require(shutil.disk_usage(tmp).free > sizes * 2 + 100_000_000, "Insufficient staging space")
        require(inspect_services() == states, "Containers changed before snapshot")
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        start = time.monotonic()
        try:
            docker("stop", "--time", "30", prom["id"])
            status = json.loads(docker("inspect", "-f", "{{json .State}}", prom["id"]))
            require(not status["Running"] and status["ExitCode"] == 0, "Prometheus did not stop cleanly")
            shutil.copytree(root, folder / "tsdb", ignore=shutil.ignore_patterns(
                "lock", "queries.active", "snapshots"))
        finally:
            docker("start", prom["id"])
        elapsed = time.monotonic() - start
        after = inspect_services()
        for name in SERVICES:
            for field in ("id", "volume", "image"):
                require(states[name][field] == after[name][field], f"{name} {field} changed")
        require(states["grafana"]["pid"] == after["grafana"]["pid"], "Grafana restarted")
        files = {str(f.relative_to(folder)): digest(f) for f in folder.rglob("*") if f.is_file()}
        metadata = dict(at=at, history=reference, dashboards=dashboards, files=files,
                        images={k: v["image"] for k, v in states.items()}, stop_start=round(elapsed, 2))
        (folder / "metadata.json").write_text(json.dumps(metadata))
        with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz") as archive:
            for path in folder.iterdir():
                archive.add(path, arcname=path.name)


def backup():
    import fcntl
    BASE.mkdir(mode=0o700, exist_ok=True)
    require(BASE.stat().st_mode & 0o077 == 0 and not BASE.is_symlink(), "Unsafe backup directory")
    with (HOME / "home.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        folder = Path(tempfile.mkdtemp(prefix=".prepare-", dir=BASE))
        source("runtime", folder / "runtime.tar")
        source("capture", folder / "data.tar.gz")
        with tarfile.open(folder / "data.tar.gz") as tar:
            metadata = json.load(tar.extractfile("metadata.json"))
            for name, expected in metadata["files"].items():
                actual = hashlib.file_digest(tar.extractfile(name), "sha256").hexdigest()
                require(actual == expected, f"Corrupted file {name}")
        hashes = {name: digest(folder / name) for name in ("runtime.tar", "data.tar.gz")}
        (folder / "checksums.json").write_text(json.dumps(hashes))
        destination = BASE / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        folder.rename(destination)
        print(f"PASS {destination} stop/start={metadata['stop_start']}s")
        # Do this after publishing the archive so a health failure cannot lose it.
        import lab
        ssh = lab.ssh_command("10.77.10.10", 22, HOME)
        ssh[ssh.index("StrictHostKeyChecking=accept-new")] = "StrictHostKeyChecking=yes"
        subprocess.run(ssh + ["cd /opt/homelab-monitoring && "
            "for i in 1 2 3 4 5 6; do "
            "sudo python3 check_prometheus.py --segmented && "
            "sudo python3 check_grafana.py --segmented && exit 0; sleep 15; done; exit 1"],
            check=True, timeout=180)
        return destination


def ready(process, port, path):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        require(process.poll() is None, f"Service exited on {port}")
        try:
            return api(port, path)
        except (OSError, RuntimeError, http.client.HTTPException):
            time.sleep(1)
    raise RuntimeError(f"Service on {port} timed out")


def grafana_verify(meta, password):
    import base64
    import math
    token = base64.b64encode(b"admin:" + password).decode()
    headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
    ds = api(3000, "/api/datasources/uid/homelab-prom", headers)
    require(ds["url"] == "http://prometheus:9090" and ds["type"] == "prometheus"
            and ds["isDefault"] and ds["access"] == "proxy", "Data source mismatch")
    expected = json.loads(Path("grafana/panels/homelab.json").read_text())
    require(expected["uid"] in meta["dashboards"], "Missing dashboard before provisioning")
    for uid in meta["dashboards"]:
        doc = api(3000, "/api/dashboards/uid/" + uid, headers)["dashboard"]
        require(doc["uid"] == uid, "Wrong dashboard")
        if uid == expected["uid"]:
            actual = doc
    def targets(doc):
        return [(p["id"], p["title"], t["refId"], t["datasource"]["uid"], t["expr"])
                for p in doc["panels"] for t in p["targets"]]
    require(actual["title"] == expected["title"] and targets(actual) == targets(expected)
            and targets(expected), "Dashboard mismatch")
    qs = [dict(refId=f"Q{i}", expr=expr, instant=True, range=False,
               datasource=dict(type="prometheus", uid=uid))
          for i, (_, _, _, uid, expr) in enumerate(targets(actual))]
    end = meta["at"] * 1000
    results = api(3000, "/api/ds/query", headers, {
        "from": str(end - 300000), "to": str(end), "queries": qs})["results"]
    for q in qs:
        item = results[q["refId"]]
        frames = [f["data"]["values"] for f in item.get("frames", [])]
        vals = [f[1][-1] for f in frames if len(f) >= 2 and f[1]]
        require(not item.get("error") and vals and all(
            isinstance(v, (int, float)) and math.isfinite(v) for v in vals), "Missing historical result")
        if q["expr"].startswith("up{"):
            require(vals == [1], "Historical exporter health failed")
    print(f"PASS Grafana SQLite, datasource, {len(actual['panels'])} panels, {len(qs)} queries")


def verify():
    import secrets
    from contextlib import ExitStack
    require(os.getuid() != 0 and Path("/etc/homelab-v1").exists(), "Run inside restore VM")
    for archive in ("runtime.tar", "data.tar.gz"):
        with tarfile.open(archive) as tar:
            tar.extractall(filter="data")
    meta = json.loads(Path("metadata.json").read_text())
    for name, value in meta["files"].items():
        require(digest(Path(name)) == value, f"Wrong file: {name}")
    db = sqlite3.connect("file:grafana.db?mode=ro", uri=True)
    try:
        require(sqlite_check(db) == meta["dashboards"], "Dashboard list changed")
    finally:
        db.close()
    print(f"PASS {len(meta['files'])} restored files including configuration and TSDB")
    home = Path("usr/share/grafana").resolve()
    exe = home / "bin/grafana"
    data = Path("grafana-data").resolve()
    data.mkdir()
    Path("grafana.db").rename(data / "grafana.db")
    env = dict(os.environ, GF_PATHS_DATA=str(data), GF_PATHS_LOGS=str(data / "logs"),
               GF_PATHS_PLUGINS=str(data / "plugins"), GF_SERVER_HTTP_ADDR="127.0.0.1",
               GF_PATHS_PROVISIONING=str(Path("grafana").resolve()),
               GF_ANALYTICS_REPORTING_ENABLED="false", GF_ANALYTICS_CHECK_FOR_UPDATES="false",
               GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES="false", GF_PLUGINS_PREINSTALL_DISABLED="true",
               GF_AUTH_ANONYMOUS_ENABLED="false", GF_USERS_ALLOW_SIGN_UP="false")
    password = secrets.token_urlsafe(32).encode()
    with ExitStack() as stack:
        def launch(args, name, environ=None):
            log = stack.enter_context(open(name + ".log", "wb"))
            proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, env=environ)
            def stop():
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=30)
            stack.callback(stop)
            return proc
        prom = launch(["bin/prometheus", "--config.file=prometheus/prometheus.yml",
                       "--storage.tsdb.path=tsdb", "--web.listen-address=127.0.0.1:9090"], "prom")
        ready(prom, 9090, "/api/v1/status/buildinfo")
        live = api(9090, "/api/v1/status/config")["data"]["yaml"]
        require(all(v in live for v in ("node-exporter:9100", "127.0.0.1:9100", "scrape_interval: 30s")),
                "Loaded Prometheus config mismatch")
        require(history(meta["at"]) == meta["history"], "Historical metric mismatch")
        count = sum(item[1] for item in meta["history"].values())
        print(f"PASS Prometheus config, {count} original samples across {len(METRICS)} metrics")
        subprocess.run([exe, "cli", "--homepath", home, "admin", "reset-admin-password",
                        "--password-from-stdin"], input=password + b"\n", env=env,
                       stdout=subprocess.DEVNULL, check=True, timeout=60)
        grafana = launch([exe, "server", "--homepath", home], "grafana", env)
        health = ready(grafana, 3000, "/api/health")
        require(health["database"] == "ok", "Grafana DB unavailable")
        grafana_verify(meta, password)


def restore(folder):
    from restore_test import isolated_guest
    require(folder and folder.resolve().parent == BASE.resolve(), "Select a private backup folder")
    hashes = json.loads((folder / "checksums.json").read_text())
    for name in ("runtime.tar", "data.tar.gz"):
        require(digest(folder / name) == hashes[name], f"Checksum failed: {name}")
    with tempfile.TemporaryDirectory(prefix="hl-restore-") as tmp:
        with isolated_guest(Path(tmp)) as ssh:
            for name, src in (("runtime.tar", folder / "runtime.tar"),
                              ("data.tar.gz", folder / "data.tar.gz"),
                              ("monitoring_backup.py", Path(__file__))):
                with src.open("rb") as f:
                    subprocess.run(ssh + [f"umask 077; set -C; cat > {name}"], stdin=f,
                                   check=True, timeout=300)
            subprocess.run(ssh + ["sudo mkdir -p /etc/grafana && "
                            "sudo ln -s /home/lab/grafana/panels /etc/grafana/panels && "
                            "echo '127.0.0.1 prometheus' | sudo tee -a /etc/hosts >/dev/null && "
                            "python3 -I -u monitoring_backup.py verify"], check=True, timeout=300)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["runtime", "capture", "backup", "restore", "verify"])
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--allow-prometheus-stop", action="store_true")
    args = parser.parse_args()
    if args.action in ("backup", "capture") and not args.allow_prometheus_stop:
        parser.error("Explicit authorization required for a brief Prometheus stop")
    if args.action in ("runtime", "capture") and sys.argv[0] != "-":
        parser.error("Guest operations are invoked through the verified SSH session")
    if args.action == "runtime":
        runtime()
    elif args.action == "capture":
        capture()
    elif args.action == "backup":
        backup()
    elif args.action == "restore":
        restore(args.folder)
    elif args.action == "verify":
        verify()


if __name__ == "__main__":
    os.umask(0o077)
    main()
