"""Verify that Prometheus has recently scraped the guest's Node Exporter."""

import json
import socket
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

from check_metrics import check_listener, default_interface

SOURCE = "127.0.0.1:9100"


def main():
    nic = default_interface()
    address = check_listener(9090)
    base = f"http://{address}:9090"
    target_address = SOURCE if address == "127.0.0.1" else "node-exporter:9100"
    opener = build_opener(ProxyHandler({}))

    def api(path, **params):
        url = f"{base}/api/v1/{path}?{urlencode(params)}"
        with opener.open(url, timeout=5) as response:
            result = json.load(response)
        if result["status"] != "success":
            raise SystemExit(f"Prometheus API error: {result.get('error')}")
        return result["data"]

    with opener.open(f"{base}/-/ready", timeout=5):
        pass
    targets = [t for t in api("targets", state="active")["activeTargets"]
               if t["labels"].get("job") == "node-exporter"
               and t["scrapeUrl"] == f"http://{target_address}/metrics"]
    if len(targets) != 1:
        raise SystemExit(f"Expected one node-exporter target at {target_address}, found {len(targets)}")
    target = targets[0]
    if target["scrapeInterval"] != "30s":
        raise SystemExit(f"Expected a 30s interval, got {target['scrapeInterval']}")
    if target["health"] != "up":
        raise SystemExit(f"Target {target['health']}: {target['lastError'] or 'waiting for first scrape'}")

    # A range selector excludes samples older than a minute, even after a restart.
    required = {
        "up": {},
        "node_uname_info": {"nodename": socket.gethostname()},
        "node_boot_time_seconds": {},
        "node_cpu_seconds_total": {"mode": "idle"},
        "node_memory_MemTotal_bytes": {},
        "node_filesystem_size_bytes": {"mountpoint": "/"},
        "node_network_receive_bytes_total": {"device": nic},
        "node_network_transmit_bytes_total": {"device": nic},
    }
    names = "|".join(required)
    selector = f'{{job="node-exporter",instance="{SOURCE}",__name__=~"{names}"}}[1m]'
    rows = api("query", query=selector)["result"]
    for name, labels in required.items():
        matches = [row for row in rows if row["metric"]["__name__"] == name
                   and labels.items() <= row["metric"].items()]
        if not matches:
            raise SystemExit(f"No samples in the last minute for {name} {labels}")
        if name == "up" and float(matches[0]["values"][-1][1]) != 1:
            raise SystemExit("Prometheus reports up != 1 for node-exporter")
    print(f"PASS  Prometheus  {address}:9090  node-exporter UP  {target_address}  "
          f"up=1  interval=30s  host CPU RAM root {nic} RX/TX")


if __name__ == "__main__":
    try:
        main()
    except (URLError, TimeoutError) as error:
        raise SystemExit(f"Prometheus is not ready: {error}") from error
