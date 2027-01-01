"""Root-owned boot checks. Never create disks, change firewall rules or touch qemu:///session."""
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

ROOT = Path("/etc/homelab-boot")
VIRSH = ("virsh", "-c", "qemu:///system")
NET = "homelab-private"
NAME = "homelab-home"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def out(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=15).strip()


def firewall():
    # Ignore dynamic activation flags and order of independent rich rules.
    policies = {}
    for kind, wanted in (("zones", {"hlab", "hlwg"}),
                         ("policies", {"hlab-in", "hlab-dns", "hlab-ssh", "hlab-web",
                                       "hlwg-in", "hlwg-web"})):
        text = out("firewall-cmd", "--list-all-" + kind)
        for block in text.split("\n\n"):
            lines = block.splitlines()
            if lines and lines[0].split()[0] in wanted:
                key = lines[0].split()[0]
                policies[key] = sorted(s.strip() for s in lines[1:] if s.strip()
                                       and not s.strip().startswith("interfaces:"))
        require(wanted <= policies.keys(), "Missing Homelab firewall configuration")
    for interface, zone in (("virbr-lab", "hlab"), ("enp5s0", "FedoraWorkstation")):
        require(out("firewall-cmd", "--get-zone-of-interface", interface) == zone,
                f"Wrong zone for {interface}")
    rules = [shlex.split(line) for line in out("firewall-cmd", "--direct", "--get-all-rules").splitlines()]
    for proto in ("udp", "tcp"):
        expected = f"ipv4 raw PREROUTING 0 ! -i virbr-lab -d 10.77.10.1 -p {proto} --dport 53 -j DROP"
        require(expected.split() in rules, "Missing private DNS guard")
    return policies


def network():
    xml = ET.fromstring(out(*VIRSH, "net-dumpxml", NET))
    require(xml.findtext("uuid") == "c0205be4-cc34-4372-9d76-2aea0fd20d40"
            and xml.find("bridge[@name='virbr-lab'][@zone='hlab']") is not None
            and xml.find("forward[@mode='nat'][@dev='enp5s0']") is not None
            and xml.find("ip[@address='10.77.10.1'][@prefix='24']") is not None
            and xml.find("ip/dhcp") is None, "Not the filtered home network")
    require(NET in out(*VIRSH, "net-list", "--autostart", "--persistent", "--name").split(),
            "Filtered network not active or not on autostart")
    require(Path("/proc/sys/net/ipv4/ip_forward").read_text().strip() == "1", "IPv4 forwarding off")
    require("10.77.10.1/24" in out("ip", "-4", "-o", "addr", "show", "dev", "virbr-lab").split(),
            "Private bridge not ready")
    routes = json.loads(out("ip", "-j", "route", "get", "10.77.10.10"))
    require(routes[0]["dev"] == "virbr-lab", "Wrong guest route")


def chains(rules, vpn):
    forward = rules.partition("chain forward {")[2].split("}", 1)[0]
    require("hook forward" in forward, "Missing libvirt forwarding hook")
    for chain, interface in (("guest_input", "oif"), ("guest_output", "iif")):
        require(f"jump {chain}" in forward, f"Missing jump to {chain}")
        body = rules.partition(f"chain {chain} {{")[2].split("}", 1)[0]
        deny = f'{interface} "virbr-lab" counter reject'
        require(deny in body, f"Missing libvirt {chain} rejection")
        if vpn:
            expected = ('iifname "wg0" oifname "virbr-lab" ip saddr 10.77.20.2 '
                        'ip daddr 10.77.10.10 tcp dport 443 ct state established,new'
                        if chain == "guest_input" else
                        'iifname "virbr-lab" oifname "wg0" ip saddr 10.77.10.10 '
                        'ip daddr 10.77.20.2 tcp sport 443 ct state established')
            expected += ' counter accept comment "homelab-wg"'
            require(body.count('comment "homelab-wg"') == 1 and expected in body.split(deny)[0],
                    f"Missing or misplaced {chain} VPN exception")


def ready(vpn):
    for name in ("guard.nft", "route.sh"):
        require((Path("/etc/wireguard/homelab") / name).read_bytes() == (ROOT / name).read_bytes(),
                f"Changed WireGuard file: {name}")
    # Reject a changed hook before wg-quick creates its UDP listener.
    config = Path("/etc/wireguard/wg0.conf").read_text().splitlines()
    port, = [int(line.split("=", 1)[1]) for line in config if line.strip().startswith("ListenPort")]
    require(1025 <= port <= 65535, "Invalid WireGuard port")
    hooks = [line.strip() for line in config
             if line.strip().startswith(("PreUp", "PostUp"))]
    require(len(hooks) == 2 and hooks[0] == f"PreUp = nft -D port={port} -f /etc/wireguard/homelab/guard.nft"
            and hooks[1] == "PostUp = bash /etc/wireguard/homelab/route.sh up", "Unexpected WG hooks")
    network()
    chains(out("nft", "-s", "list", "table", "ip", "libvirt_network"), vpn)
    require(firewall() == json.loads((ROOT / "firewall.json").read_text()),
            "Unexpected live firewall policy")
    if vpn:
        require(out("firewall-cmd", "--get-zone-of-interface", "wg0") == "hlwg", "Wrong wg0 zone")
        require(out("wg", "show", "wg0", "listen-port") == str(port), "Wrong active WG port")
        expected = (ROOT / "guard.txt").read_text().strip().replace("$port", str(port))
        require(out("nft", "-s", "list", "table", "inet", "homelab_wg") == expected,
                "Unexpected VPN filter")
        require(out("systemctl", "is-active", "wg-quick@wg0.service") == "active", "VPN not ready")


def wait_ready(vpn):
    end = time.monotonic() + 60
    while True:
        try:
            ready(vpn)
            return
        except (RuntimeError, subprocess.CalledProcessError) as error:
            if time.monotonic() >= end:
                raise
            print(f"Waiting for filtered network: {error}", file=sys.stderr)
            time.sleep(3)


def guest():
    xml = ET.parse(ROOT / "domain.xml")
    identity = xml.findtext("uuid")
    require(xml.findtext("name") == NAME and identity, "Unexpected home definition")
    if NAME not in out(*VIRSH, "list", "--all", "--name").split():
        return None
    require(out(*VIRSH, "domuuid", NAME) == identity, "Home guest identity mismatch")
    return identity


def main(action):
    if action == "shutdown":
        identity = guest()
        if identity:
            out(*VIRSH, "shutdown", identity)
            for _ in range(40):
                if not guest():
                    return
                time.sleep(2)
            raise RuntimeError("Graceful shutdown still pending; no forced power off")
        return
    require(action in ("check", "pre", "start"), "Unknown boot action")
    if action == "check":
        ready(True)
    else:
        wait_ready(action == "start")
    if action == "start" and not guest():
        print(out(*VIRSH, "create", str(ROOT / "domain.xml"), "--validate"))
        require(guest(), "Guest startup failed")
    print(f"PASS {action}: filtered network ready")


if __name__ == "__main__":
    main(sys.argv[1])
