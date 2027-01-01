"""Verify the provisioned dashboard and query every panel through Grafana."""

import base64
import http.client
import json
import math
from pathlib import Path
import time

from check_metrics import check_listener

PASSWORD = Path("/etc/homelab-monitoring/grafana-admin")
DASHBOARD = Path(__file__).parent / "grafana/panels/homelab.json"


def request(address, path, headers=None, payload=None):
    """Use the verified listener and never forward credentials on redirects."""
    conn = http.client.HTTPConnection(address, 3000, timeout=8)
    try:
        body = json.dumps(payload) if payload else None
        conn.request("POST" if body else "GET", path, body, headers or {})
        response = conn.getresponse()
        if response.status != 200:
            raise SystemExit(f"Grafana {path} returned HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def expressions(dashboard):
    return {(panel["id"], target["refId"]): (panel["title"], target["datasource"]["uid"],
                                              target["expr"])
            for panel in dashboard["panels"] for target in panel["targets"]}


def main():
    address = check_listener(3000)
    if request(address, "/api/health").get("database") != "ok":
        raise SystemExit("Grafana database is not ready")
    token = base64.b64encode(b"admin:" + PASSWORD.read_bytes().strip()).decode()
    headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
    expected = json.loads(DASHBOARD.read_text())
    actual = request(address, "/api/dashboards/uid/" + expected["uid"], headers)["dashboard"]
    targets = expressions(actual)
    if not targets or targets != expressions(expected):
        raise SystemExit("Grafana has not loaded the current dashboard queries")

    # An instant evaluation also tests the five-minute rate expressions.
    # A fresh VM needs at least two successful 30-second scrapes for those.
    queries = []
    for i, (_, uid, expr) in enumerate(targets.values()):
        queries.append({"refId": f"Q{i}", "expr": expr, "instant": True, "range": False,
                        "datasource": {"type": "prometheus", "uid": uid}})
    now = int(time.time() * 1000)
    result = request(address, "/api/ds/query", headers, {
        "from": str(now - 300000), "to": str(now), "queries": queries,
    })["results"]
    for query, (title, _, expr) in zip(queries, targets.values()):
        series = result.get(query["refId"], {})
        frames = [frame["data"]["values"] for frame in series.get("frames", [])]
        values = [frame[1][-1] for frame in frames if len(frame) >= 2 and frame[1]]
        if series.get("error") or not values or not all(
                isinstance(value, (int, float)) and math.isfinite(value) for value in values):
            raise SystemExit(f"No valid data for {title} yet. Check Prometheus scrapes.")
        if expr.startswith("up{") and values != [1]:
            raise SystemExit("Grafana reports Node Exporter down")
    print(f"PASS  Grafana  {address}:3000  {expected['uid']}  "
          f"{len(actual['panels'])} panels  {len(queries)} queries  up=1")


if __name__ == "__main__":
    try:
        main()
    except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
        raise SystemExit(f"Grafana check failed: {error}") from error
