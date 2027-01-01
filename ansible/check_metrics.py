"""Verify that the local exporter describes the Debian VM."""

import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from urllib.request import build_opener, ProxyHandler


def verify(text, hostname, cpus, ram, disk, interface, address="127.0.0.1"):
    """Compare stable properties. Traffic, CPU time and free memory can change."""
    lines = text.splitlines()

    def sample(name, **labels):
        for line in lines:
            if line.startswith((name + "{", name + " ")):
                if all(f'{key}="{value}"' in line for key, value in labels.items()):
                    return float(line.rsplit(" ", 1)[1])
        raise SystemExit(f"Missing metric {name} {labels}")

    sample("node_uname_info", nodename=hostname)
    observed = {re.search(r'cpu="(\d+)"', line).group(1) for line in lines
                if line.startswith("node_cpu_seconds_total{") and 'mode="idle"' in line}
    if observed != cpus:
        raise SystemExit(f"CPU IDs differ: exporter {sorted(observed)}, guest {sorted(cpus)}")
    if sample("node_memory_MemTotal_bytes") != ram:
        raise SystemExit("MemTotal differs from /proc/meminfo")
    if sample("node_filesystem_size_bytes", mountpoint="/") != disk:
        raise SystemExit("Reported root filesystem size differs from Debian /")
    sample("node_memory_MemAvailable_bytes")
    sample("node_filesystem_avail_bytes", mountpoint="/")
    sample("node_network_receive_bytes_total", device=interface)
    sample("node_network_transmit_bytes_total", device=interface)
    print(f"PASS  {hostname}  CPUs={len(cpus)}  RAM={ram / 2**30:.2f} GiB  "
          f"root={disk / 2**30:.2f} GiB  NIC={interface} RX/TX  {address}:9100")


def check_listener(port):
    address = "127.0.0.1"
    if "--segmented" in sys.argv:
        # Keep host metrics and files, enter only the service's network namespace.
        service, address = {3000: ("grafana", "10.77.30.2"),
                            9090: ("prometheus", "10.77.30.3"),
                            9100: ("node-exporter", "10.77.31.3")}[port]
        container = subprocess.check_output(["docker", "compose", "ps", "-q", service],
                                            cwd=Path(__file__).parent, text=True).strip()
        pid = int(subprocess.check_output(["docker", "inspect", "-f", "{{.State.Pid}}", container]))
        with open(f"/proc/{pid}/ns/net", "rb") as network:
            os.setns(network.fileno(), os.CLONE_NEWNET)
    listeners = subprocess.check_output(["ss", "-Hlnt", f"sport = :{port}"], text=True)
    if [line.split()[3] for line in listeners.splitlines()] != [f"{address}:{port}"]:
        raise SystemExit(f"Expected only {address}:{port}, found {listeners.strip()!r}")
    return address


def default_interface():
    routes = json.loads(subprocess.check_output(["ip", "-j", "-4", "route", "show", "default"]))
    nic = next((route["dev"] for route in routes if route.get("dev") not in (None, "lo")), None)
    if not nic:
        raise SystemExit("No default IPv4 interface in the Debian guest")
    return nic


def main():
    nic = default_interface()
    address = check_listener(9100)
    cpus = set(re.findall(r"^cpu(\d+)\s", Path("/proc/stat").read_text(), re.MULTILINE))
    mem = Path("/proc/meminfo").read_text()
    ram = int(re.search(r"^MemTotal:\s+(\d+)", mem, re.MULTILINE).group(1)) * 1024
    root = os.statvfs("/")
    opener = build_opener(ProxyHandler({}))
    with opener.open(f"http://{address}:9100/metrics", timeout=5) as response:
        verify(response.read().decode(), socket.gethostname(), cpus, ram,
               root.f_blocks * root.f_frsize, nic, address)


if __name__ == "__main__":
    main()
