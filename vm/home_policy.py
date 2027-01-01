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


def network_xml(filtered):
    zone = ZONE if filtered else "drop"
    mode = f'<forward mode="nat" dev="{UPLINK}"/>' if filtered else '<dns enable="no"/>'
    return f"""<network>
  <name>{NET}</name>
  <uuid>{UUID}</uuid>
  <bridge name="virbr-lab" zone="{zone}"/>
  {mode}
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


def switch(filtered):
    current = ET.fromstring(output(*VIRSH, "net-dumpxml", NET))
    if current.findtext("uuid") != UUID or int(current.get("connections", "0")):
        raise RuntimeError("Expected the dedicated unused network")
    if NET in output(*VIRSH, "net-list", "--name").splitlines():
        run(*VIRSH, "net-destroy", NET)
    with tempfile.NamedTemporaryFile(mode="w") as xml:
        xml.write(network_xml(filtered))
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
            return tuple(line.rstrip() for line in text.splitlines()
                          if not line.strip().startswith("interfaces:"))
        if rules(saved) != rules(live):
            raise RuntimeError(f"Runtime-only firewall {kind} detected. Refusing reload.")


def transition(enable, instance):
    current = ET.fromstring(output(*VIRSH, "net-dumpxml", NET))
    if current.findtext("uuid") != UUID or int(current.get("connections", "0")) > 1:
        raise RuntimeError("Unexpected network or additional guests")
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
    configure_firewall(False)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("filter", "isolate") or os.geteuid():
        sys.exit("Use make home-filter or make home-isolate")
    transition(sys.argv[1] == "filter", sys.argv[2])
