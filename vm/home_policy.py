"""Fedora-only transition between isolated and filtered homelab-private."""
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

NET = "homelab-private"
UUID = "c0205be4-cc34-4372-9d76-2aea0fd20d40"
UPLINK = "enp5s0"
ZONE = "hlab"
DOMAIN = "lab.home.arpa"
RECORDS = {"gateway": "10.77.10.1", "debian": "10.77.10.10", "grafana": "10.77.10.10"}
VIRSH = ("virsh", "-c", "qemu:///system")
# Exclude private, shared, link-local, special-use, test and multicast destinations.
EXCLUDE = """0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16
172.16.0.0/12 192.0.0.0/24 192.0.2.0/24 192.88.99.0/24 192.168.0.0/16
198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 224.0.0.0/4 240.0.0.0/4""".split()


def policy(origin, destination, rules=""):
    return f"""<policy target="DROP" priority="-20000">
  <ingress-zone name="{origin}"/>
  <egress-zone name="{destination}"/>
  {rules}
</policy>
"""


def allow(port, destination="", source=""):
    src = f'<source address="{source}"/>' if source else ""
    dst = f'<destination address="{destination}"/>' if destination else ""
    return (f'<rule family="ipv4">{src}{dst}<port port="{port}" '
            'protocol="tcp"/><accept/></rule>')


def files():
    guest, gateway = "10.77.10.10", "10.77.10.1"
    denied = "".join(f'<rule family="ipv4" priority="-100"><destination address="{cidr}"/>'
                     '<drop/></rule>\n  ' for cidr in EXCLUDE)
    dns = (f'<rule family="ipv4"><source address="{guest}"/><destination address="{gateway}"/>'
           '<service name="dns"/><accept/></rule>')
    return {
        "zones/hlab.xml": '<zone target="DROP"/>\n',
        "policies/hlab-in.xml": policy("ANY", ZONE),
        "policies/hlab-ssh.xml": policy("HOST", ZONE, allow(22, guest, gateway)),
        "policies/hlab-dns.xml": policy(ZONE, "HOST", dns),
        "policies/hlab-web.xml": policy(ZONE, "FedoraWorkstation", denied + allow(443, source=guest)),
    }


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def run(*args):
    subprocess.run(args, check=True)


def dns_xml():
    # Keep this suffix off the host resolver shared by other QEMU networks.
    root = ET.Element("dns")
    for address in sorted(set(RECORDS.values())):
        host = ET.SubElement(root, "host", ip=address)
        for label, ip in RECORDS.items():
            if ip == address:
                ET.SubElement(host, "hostname").text = f"{label}.{DOMAIN}"
    return (f'<domain name="{DOMAIN}" localOnly="yes" register="no"/>'
            + ET.tostring(root, encoding="unicode"))


def guard_rules():
    # QEMU user-mode networking originates on the host. Filter loopback too,
    # before firewalld's generic INPUT accept for local traffic.
    for proto in ("udp", "tcp"):
        yield ("ipv4", "raw", "PREROUTING", "0", "!", "-i", "virbr-lab",
               "-d", "10.77.10.1", "-p", proto, "--dport", "53", "-j", "DROP")


def guard(enable):
    for permanent in (True, False):
        cmd = ["firewall-cmd"] + (["--permanent"] if permanent else []) + ["--direct"]
        for rule in guard_rules():
            status = subprocess.run(cmd + ["--query-rule", *rule], stdout=subprocess.DEVNULL).returncode
            if status not in (0, 1):
                raise RuntimeError("Cannot check DNS guard")
            if enable != (status == 0):
                run(*cmd, "--add-rule" if enable else "--remove-rule", *rule)


def test_outside():
    # A temporary routed pair, independent of the physical LAN and libvirt bridges.
    import secrets
    name = "hld-" + secrets.token_hex(4)
    peer = name + "p"
    script = Path(__file__).with_name("check_dns.py")
    probe = ["/usr/bin/python3", "-I", script, "deny", "10.77.10.1", DOMAIN]
    run(*probe)
    if " via " not in output("ip", "-4", "route", "get", "192.0.2.2"):
        raise RuntimeError("Test subnet already in use")
    run("ip", "netns", "add", name)
    try:
        run("ip", "link", "add", name, "type", "veth", "peer", "name", peer, "netns", name)
        run("ip", "addr", "add", "192.0.2.1/30", "dev", name)
        run("ip", "link", "set", name, "up")
        run("ip", "-n", name, "addr", "add", "192.0.2.2/30", "dev", peer)
        run("ip", "-n", name, "link", "set", peer, "up")
        run("ip", "-n", name, "route", "add", "10.77.10.1/32", "via", "192.0.2.1")
        run("ip", "netns", "exec", name, *probe)
        if "lladdr" not in output("ip", "-n", name, "neigh", "show", "192.0.2.1"):
            raise RuntimeError("Test peer could not reach Fedora")
    finally:
        run("ip", "netns", "del", name)


def network_xml(filtered, dns=False):
    zone = ZONE if filtered else "drop"
    mode = f'<forward mode="nat" dev="{UPLINK}"/>' if filtered else '<dns enable="no"/>'
    return f"""<network>
  <name>{NET}</name>
  <uuid>{UUID}</uuid>
  <bridge name="virbr-lab" zone="{zone}"/>
  {mode}
  {dns_xml() if dns and filtered else ""}
  <ip address="10.77.10.1" prefix="24"/>
</network>
"""


def configure_firewall(enable):
    # Only manage our own exact files. Leave all pre-existing host settings alone.
    paths = {Path("/etc/firewalld") / k: v for k, v in files().items()}
    for path, data in paths.items():
        if path.is_symlink() or (path.exists() and path.read_text() != data):
            raise RuntimeError(f"Unmanaged file: {path}")
    for path, data in paths.items():
        if enable and not path.exists():
            with path.open("x") as stream:
                stream.write(data)
        elif not enable:
            path.unlink(missing_ok=True)
    run("firewall-cmd", "--check-config")
    run("firewall-cmd", "--reload")


def switch(filtered, dns=False):
    current = ET.fromstring(output(*VIRSH, "net-dumpxml", NET))
    if current.findtext("uuid") != UUID or int(current.get("connections", "0")):
        raise RuntimeError("Expected the dedicated unused network")
    if NET in output(*VIRSH, "net-list", "--name").splitlines():
        run(*VIRSH, "net-destroy", NET)
    with tempfile.NamedTemporaryFile(mode="w") as xml:
        xml.write(network_xml(filtered, dns))
        xml.flush()
        run(*VIRSH, "net-define", xml.name, "--validate")
    run(*VIRSH, "net-autostart", NET)
    run(*VIRSH, "net-start", NET)


def check_reload():
    # Normal reload discards runtime-only rules. Device assignments are dynamic.
    for kind in ("zones", "policies"):
        flag = "--list-all-" + kind
        saved = output("firewall-cmd", "--permanent", flag)
        live = output("firewall-cmd", flag)
        live = re.sub(r" \((?:active|disabled)\)|, active(?=\))", "", live)
        def rules(text):
            lines = [line.rstrip() for line in text.splitlines()
                     if not line.strip().startswith("interfaces:")]
            # firewalld can swap these independent wg0 accepts on reload.
            for i, line in enumerate(lines[:-1]):
                pair = lines[i:i+2]
                if all(rule.strip().startswith('rule family="ipv4" source address="10.77.20.2" ')
                       and rule.endswith(" accept") for rule in pair):
                    lines[i:i+2] = sorted(pair)
            return tuple(lines)
        if rules(saved) != rules(live):
            raise RuntimeError(f"Runtime-only firewall {kind} detected. Refusing reload.")


def transition(action, instance):
    enable = action == "filter"
    dns_change = action in ("dns", "dns-off")
    current = ET.fromstring(output(*VIRSH, "net-dumpxml", NET))
    if current.findtext("uuid") != UUID or int(current.get("connections", "0")) > 1:
        raise RuntimeError("Unexpected network or additional guests")
    if dns_change:
        if (current.find("bridge").get("zone") != ZONE or current.find("forward[@mode='nat']") is None):
            raise RuntimeError("DNS requires the filtered network")
        if action == "dns":
            try:
                guard(True)
                test_outside()
            except Exception:
                guard(False)
                raise
    else:
        check_reload()
    if enable:
        if output("firewall-cmd", "--get-zone-of-interface", UPLINK) != "FedoraWorkstation":
            raise RuntimeError("Unexpected uplink zone")
        if output("sysctl", "-n", "net.ipv4.ip_forward") != "1":
            raise RuntimeError("IPv4 forwarding is disabled")
        if ZONE in output("firewall-cmd", "--get-zones").split():
            raise RuntimeError("Existing zone hlab")
    if "homelab-home" in output(*VIRSH, "list", "--name").splitlines():
        if output(*VIRSH, "domuuid", "homelab-home") != instance:
            raise RuntimeError("VM identity mismatch")
        run(*VIRSH, "shutdown", instance)
        for _ in range(60):
            if instance not in output(*VIRSH, "list", "--uuid").splitlines():
                break
            time.sleep(1)
        else:
            raise RuntimeError("Shutdown still pending")
    if dns_change:
        try:
            switch(True, action == "dns")
            if action == "dns":
                test_outside()
        except Exception:
            switch(True)
            guard(False)
            raise
        if action == "dns-off":
            guard(False)
        return
    if enable:
        try:
            configure_firewall(True)
            switch(True)
            return
        except Exception:
            switch(False)
            configure_firewall(False)
            raise
    switch(False)
    if current.find("domain") is not None:
        guard(False)
    configure_firewall(False)


if __name__ == "__main__":
    if sys.argv[1:] == ["dns-test"] and os.geteuid() == 0:
        test_outside()
        sys.exit(0)
    if len(sys.argv) != 3 or sys.argv[1] not in ("filter", "isolate", "dns", "dns-off") or os.geteuid():
        sys.exit("Use the home network targets in the Makefile")
    transition(sys.argv[1], sys.argv[2])
