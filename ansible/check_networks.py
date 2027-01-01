"""Verify the deployed Compose topology and probe traffic from each network namespace."""
import concurrent.futures
import errno
import http.client
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys

ROOT = Path(__file__).parent
GRAFANA, QUERY, SCRAPE, EXPORTER = "10.77.30.2", "10.77.30.3", "10.77.31.2", "10.77.31.3"
MEMBERS = {"grafana": {GRAFANA}, "prometheus": {QUERY, SCRAPE}, "node-exporter": {EXPORTER}}


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def inspect_service(service):
    cid = output("docker", "compose", "ps", "-q", service)
    data = json.loads(output("docker", "inspect", cid))[0]
    host = data["HostConfig"]
    require(not host["Privileged"] and not host["CapAdd"] and "ALL" in host["CapDrop"]
            and host["ReadonlyRootfs"] and not host["PortBindings"]
            and "no-new-privileges:true" in host["SecurityOpt"]
            and all(host[k] != "host" for k in ("NetworkMode", "PidMode", "UTSMode"))
            and data["Config"]["User"].split(":")[0] not in ("", "0", "root"),
            f"Excess privilege or exposed port on {service}")
    if service == "node-exporter":
        require(all(not m["RW"] for m in data["Mounts"]), "Writable exporter mount")
    require(not any(m["Source"] in ("/", "/var/run/docker.sock", "/run/docker.sock")
                    for m in data["Mounts"]), f"Unexpected host mount on {service}")
    networks = data["NetworkSettings"]["Networks"]
    require({n["IPAddress"] for n in networks.values()} == MEMBERS[service],
            f"Unexpected membership for {service}")
    for net in networks:
        config = json.loads(output("docker", "network", "inspect", net))[0]
        require(config["Internal"] and not config["EnableIPv6"]
                and config["Options"]["com.docker.network.bridge.enable_icc"] == "false",
                f"Unexpected bridge policy on {net}")
    return data["State"]["Pid"]


def check_http(address, port, path):
    conn = http.client.HTTPConnection(address, port, timeout=4)
    try:
        conn.request("GET", path)
        require(conn.getresponse().status == 200, f"Failed permitted HTTP flow to {address}:{port}")
    finally:
        conn.close()


def denied(target):
    host, port = target
    try:
        with socket.create_connection(target, timeout=2):
            raise SystemExit(f"Unexpected access to {host}:{port}")
    except OSError as exc:
        # A closed port is not proof of filtering.
        if not isinstance(exc, TimeoutError) and exc.errno not in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            raise


def check_dns(service):
    # Even though there is no default route, verify Docker's local DNS does
    # not relay queries to external resolvers on the daemon's behalf.
    name = b"\x03deb\x06debian\x03org\x00"
    packet = struct.pack("!6H", 100, 256, 1, 0, 0, 0) + name + struct.pack("!2H", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.connect(("127.0.0.11", 53))
        sock.send(packet)
        response = sock.recv(4096)
    require(response[:2] == packet[:2] and response[3] & 15 in (2, 5)
            and response[6:8] == b"\0\0", f"Unexpected external DNS result for {service}")


def probe(service):
    if service == "nginx":
        check_http(GRAFANA, 3000, "/api/health")
        targets = [(QUERY, 9090), (EXPORTER, 9100)]
    else:
        require(not output("ip", "-4", "route", "show", "default"), "Unexpected default route")
        check_dns(service)
        if service == "grafana":
            check_http(QUERY, 9090, "/-/ready")
            targets = [(EXPORTER, 9100), (QUERY, 3000), ("10.77.30.1", 22)]
        elif service == "prometheus":
            check_http(EXPORTER, 9100, "/metrics")
            targets = [(GRAFANA, 3000), (EXPORTER, 9090), ("10.77.30.1", 22), ("10.77.31.1", 22)]
        else:
            targets = [(GRAFANA, 3000), (SCRAPE, 9090), ("10.77.31.1", 22)]
        targets.extend([("10.77.10.1", 53), ("192.168.1.254", 443), ("1.1.1.1", 443)])
    with concurrent.futures.ThreadPoolExecutor() as pool:
        list(pool.map(denied, targets))
    print(f"PASS  {service}: blocked " + ", ".join(f"{h}:{p}" for h, p in targets))


def main():
    subprocess.run(["/usr/local/sbin/homelab-monitoring-filter", "--check"], check=True)
    forward = output("iptables", "-S", "FORWARD").splitlines()
    require(forward[1:2] == ["-A FORWARD -j DOCKER-USER"], "Docker hook missing or bypassed")
    for port in (3000, 9090, 9100):
        require(not output("ss", "-Hlnt", f"sport = :{port}"), f"Host listener on {port}")
    pids = {service: inspect_service(service) for service in MEMBERS}
    for service, pid in pids.items():
        subprocess.run(["nsenter", f"--net=/proc/{pid}/ns/net", sys.executable,
                        __file__, service], check=True, timeout=15)
    subprocess.run(["runuser", "-u", "www-data", "--", sys.executable, __file__, "nginx"],
                   check=True, timeout=15)
    print("PASS  no external Docker DNS forwarding or default route")
    print("PASS  Nginx -> Grafana:3000, Grafana -> Prometheus:9090, Prometheus -> Node Exporter:9100")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        probe(sys.argv[1])
