"""Opt-in Fedora staging VM. Requires access to the system libvirt connection."""
import argparse
import concurrent.futures
import fcntl
import ipaddress
import json
import os
from pathlib import Path
from string import Template
import shlex
import socket
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

import lab
import home_policy
import home_tls
import home_browser
import check_dns

NAME = "homelab-home"
STATE = Path.home() / ".local/share/HomelabV1-Home"
IMAGES = Path("/var/lib/libvirt/images")
VIRSH = ["virsh", "-c", "qemu:///system"]
READ = VIRSH + ["--readonly"]
NETWORK_XML = lab.VM / "home-network.xml"
NETWORK = ET.parse(NETWORK_XML).getroot()
NET = NETWORK.findtext("name")
BRIDGE = NETWORK.find("bridge").get("name")
GUEST = ipaddress.ip_interface("10.77.10.10/24")
MAC = "52:54:00:77:10:10"
# No default route until the host forwarding policy is installed.
CONFIG = f"""version: 2
ethernets:
  lab0:
    match:
      macaddress: "{MAC}"
    set-name: lab0
    dhcp4: false
    addresses: [{GUEST}]
"""


def run(*args):
    subprocess.run(args, check=True)


def domain(instance, filtered=False):
    folder = IMAGES / str(uuid.UUID(instance))
    return Template((lab.VM / "home-domain.xml").read_text()).substitute(
        name=NAME, instance_id=instance, disk=folder / "debian.qcow2",
        seed=folder / "seed.iso", network=NET, mac=MAC,
        profile="homelab-filtered" if filtered else "homelab-isolated")


def validate():
    run("virt-xml-validate", NETWORK_XML, "network")
    with tempfile.TemporaryDirectory() as tmp:
        xml = Path(tmp) / "domain.xml"
        xml.write_text(domain(str(uuid.uuid4())))
        run("virt-xml-validate", xml, "domain")
    if STATE.resolve() == lab.STATE or STATE.is_symlink():
        raise SystemExit("Unsafe home state path")
    print(f"qemu:///system  {NET}  {BRIDGE}  {GUEST}  {NAME}", flush=True)


def has_dns(root):
    domain = root.find("domain")
    if domain is None:
        if root.findall("dns/host"):
            raise SystemExit("Unexpected DNS records without local domain")
        return False
    records = {(n.text, h.get("ip")) for h in root.findall("dns/host") for n in h.findall("hostname")}
    expected = {(f"{k}.{home_policy.DOMAIN}", v) for k, v in home_policy.RECORDS.items()}
    if (domain.get("name") != home_policy.DOMAIN or domain.get("localOnly") != "yes"
            or domain.get("register", "no") != "no" or records != expected):
        raise SystemExit("Unexpected lab domain or DNS records")
    return True


def check_dns_guards():
    for flags, scope in (([], "active"), (["--permanent"], "permanent")):
        listing = lab.output(["firewall-cmd", *flags, "--direct", "--get-all-rules"])
        rules = {tuple(shlex.split(line)) for line in listing.splitlines()}
        if not rules.issuperset(home_policy.guard_rules()):
            raise SystemExit(f"Missing {scope} lab DNS protection")
    print("PASS  active and permanent DNS guards")


def check_network(root, filtered=False):
    ip = root.find("ip")
    bridge = root.find("bridge")
    zone = home_policy.ZONE if filtered else "drop"
    forward = root.find("forward")
    if filtered:
        if (forward is None or forward.get("mode") != "nat"
                or forward.get("dev") != home_policy.UPLINK or root.find("dns[@enable='no']") is not None):
            raise SystemExit("Expected filtered NAT on the home uplink")
    elif forward is not None or root.find("dns[@enable='no']") is None:
        raise SystemExit("Expected isolated network")
    if (root.findtext("uuid") != NETWORK.findtext("uuid")
            or bridge is None or bridge.get("name") != BRIDGE or bridge.get("zone") != zone
            or ip is None or ip.get("address") != NETWORK.find("ip").get("address")
            or ip.get("prefix") != "24" or ip.find("dhcp") is not None):
        raise SystemExit("Unexpected libvirt network. Refusing to reuse it.")


def network(create=False):
    names = lab.output(READ + ["net-list", "--all", "--name"]).splitlines()
    routes = json.loads(lab.output(["ip", "-j", "-4", "route", "show", "table", "all"]))
    for route in routes:
        dst = route.get("dst", "default")
        if dst != "default" and route.get("dev") != BRIDGE and GUEST.network.overlaps(
                ipaddress.ip_network(dst, strict=False)):
            raise SystemExit(f"Conflicting route: {dst}")
    check_network(NETWORK)
    if NET not in names:
        if not create:
            raise SystemExit("Run make home-network first.")
        if Path("/sys/class/net", BRIDGE).exists():
            raise SystemExit(f"{BRIDGE} already exists")
        run("firewall-cmd", "--state")
        run(*VIRSH, "net-define", NETWORK_XML, "--validate")
    saved = ET.fromstring(lab.output(READ + ["net-dumpxml", NET, "--inactive"]))
    filtered = saved.find("bridge").get("zone") == home_policy.ZONE
    check_network(saved, filtered)
    if has_dns(saved):
        check_dns_guards()
    if create:
        commands = []
        if NET not in lab.output(READ + ["net-list", "--name"]).splitlines():
            commands.append(f"net-start {NET}")
        if NET not in lab.output(READ + ["net-list", "--all", "--autostart", "--name"]).splitlines():
            commands.append(f"net-autostart {NET}")
        if commands:
            run(*VIRSH, "; ".join(commands))
    if NET not in lab.output(READ + ["net-list", "--persistent", "--autostart", "--name"]).splitlines():
        raise SystemExit("Expected an active persistent network with autostart")
    active_xml = ET.fromstring(lab.output(READ + ["net-dumpxml", NET]))
    check_network(active_xml, filtered)
    if has_dns(saved) != has_dns(active_xml):
        raise SystemExit("Persistent and live DNS settings differ")
    if lab.output(["firewall-cmd", "--get-zone-of-interface", BRIDGE]) != saved.find("bridge").get("zone"):
        raise SystemExit("Wrong firewall zone on the private bridge")
    if json.loads(lab.output(["ip", "-j", "route", "get", str(GUEST.ip)]))[0]["dev"] != BRIDGE:
        raise SystemExit("Wrong route to the guest")
    link = json.loads(lab.output(["ip", "-j", "-d", "addr", "show", "dev", BRIDGE]))[0]
    addresses = [(a["local"], a["prefixlen"]) for a in link["addr_info"] if a["family"] == "inet"]
    if (link["linkinfo"]["info_kind"] != "bridge" or "UP" not in link["flags"]
            or addresses != [(NETWORK.find("ip").get("address"), GUEST.network.prefixlen)]):
        raise SystemExit("Unexpected bridge type, state or address")
    # Socket activation alone can defer network autostart until the first client.
    boot_check = ["systemctl", "is-enabled", "--quiet", "virtnetworkd.service"]
    if create and subprocess.run(boot_check).returncode:
        run("pkexec", "/usr/bin/systemctl", "enable", "virtnetworkd.service")
    run(*boot_check)
    if filtered:
        active = lab.output(["firewall-cmd", "--get-active-policies"]).split()
        for name in home_policy.files():
            if name.startswith("policies/") and Path(name).stem not in active:
                raise SystemExit(f"Inactive firewall policy: {name}")
    print("PASS  bridge, address, host route, persistence and autostart")
    return filtered


def start(filtered):
    marker = STATE / "installed"
    if not marker.exists():
        instance = lab.prepare_seed(STATE, NAME, CONFIG)
        folder = IMAGES / str(uuid.UUID(instance))
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            disk = Path(tmp) / "debian.qcow2"
            lab.create_disk(disk)
            # A temporary directory pool lets libvirt manage ownership and SELinux.
            # Never upload to a volume unless we just created it successfully.
            pool = f"homelab-{instance}"
            run(*VIRSH, "pool-create-as", pool, "dir", "--target", folder, "--build")
            try:
                for image in (disk, STATE / "seed.iso"):
                    run(*VIRSH, "vol-create-as", pool, image.name, str(image.stat().st_size),
                        "--format", "raw", "--allocation", "0")
                    run(*VIRSH, "vol-upload", image.name, image, "--pool", pool)
                marker.write_text(instance)
            finally:
                run(*VIRSH, "pool-destroy", pool)
    instance = marker.read_text().strip()
    if instance != (STATE / "instance-id").read_text().strip():
        raise SystemExit("Inconsistent home VM identity")
    xml = STATE / "domain.xml"
    xml.write_text(domain(instance, filtered))
    run(*VIRSH, "create", xml, "--validate")


def manage(action):
    if action != "stop":
        filtered = network()
        if action in ("deploy", "grafana", "https-check", "docker-check") and not filtered:
            raise SystemExit("Run make home-filter before deployment.")
    names = lab.output(READ + ["list", "--all", "--name"]).splitlines()
    if NAME not in names:
        if action == "stop":
            return
        if action != "up":
            raise SystemExit("Run make home-up first.")
        start(filtered)
    instance = (STATE / "instance-id").read_text().strip()
    if lab.output(READ + ["domuuid", NAME]) != instance:
        raise SystemExit("Unrelated domain. Refusing to proceed.")
    if action == "stop":
        run(*VIRSH, "shutdown", instance)
        return
    ssh = lab.ssh_command(str(GUEST.ip), 22, STATE)
    lab.wait_for_ssh(ssh, instance)
    if action == "ssh":
        return ssh
    if action == "docker-check":
        run(*ssh, "sudo /usr/bin/python3 /opt/homelab-monitoring/check_networks.py")
        return
    run(*ssh, "cloud-init status --wait && ip -4 -br addr && test -z \"$(ip -6 route show default)\"")
    if not filtered:
        run(*ssh, 'test -z "$(ip -4 route show default)" && '
            'test ! -e /run/systemd/network/10-netplan-lab0.network.d/50-homelab.conf && '
            '! resolvectl dns lab0 | grep -Fq 10.77.10.1')
        print("PASS  isolated candidate, no default route")
        return
    if action in ("grafana", "https-check"):
        if not has_dns(ET.fromstring(lab.output(READ + ["net-dumpxml", NET]))):
            raise SystemExit("Run make home-dns and make home-deploy first.")
        if action == "grafana":
            return ssh
        with (lab.PROJECT / "ansible/check_https.py").open() as checks:
            subprocess.run(ssh + ["sudo python3 -"], stdin=checks, check=True, timeout=60)
        check_ports(ssh)
        home_browser.open_grafana(STATE, ssh, "headless")
    if action == "up":
        with (lab.VM / "home-network-boot.sh").open() as setup:
            subprocess.run(ssh + ["sudo sh -se"], stdin=setup, check=True)
        # Bootstrap only the first boot, when networkd has already started.
        run(*ssh, "if ! test -e /run/systemd/network/10-netplan-lab0.network.d/50-homelab.conf; then "
            "sudo ip route replace default via 10.77.10.1 dev lab0 && "
            "sudo resolvectl dns lab0 10.77.10.1 && sudo resolvectl domain lab0 '~.'; fi")
    run(*ssh, "ip -4 route show default | grep -q '^default via 10[.]77[.]10[.]1 dev lab0' && "
        "resolvectl dns lab0 | grep -Eq ': 10[.]77[.]10[.]1$' && "
        "resolvectl domain lab0 | grep -Fq ': ~.'")
    check_flows(ssh)
    if action == "deploy":
        if not has_dns(ET.fromstring(lab.output(READ + ["net-dumpxml", NET]))):
            raise SystemExit("Run make home-dns before deploying private HTTPS.")
        pki = home_tls.issue(STATE, ssh)
        lab.deploy(ssh, instance, pki)
        network()
        check_flows(ssh)
        check_ports(ssh)
        home_browser.open_grafana(STATE, ssh, "check")


def check_ports(ssh):
    def blocked(port):
        try:
            with socket.create_connection((str(GUEST.ip), port), timeout=3):
                raise SystemExit(f"Unexpected direct access to {port}")
        except TimeoutError:
            pass

    with concurrent.futures.ThreadPoolExecutor() as pool:
        list(pool.map(blocked, (80, 443, 3000, 9090, 9100)))
    run(*ssh, "sudo test ! -e /etc/homelab-tls/ca.key && "
        "test \"$(sudo stat -c '%a:%U' /etc/homelab-tls/grafana.key)\" = 600:root")
    print("PASS  guest key permissions and direct HTTP, HTTPS and monitoring port denials")


def check_flows(ssh):
    if has_dns(ET.fromstring(lab.output(READ + ["net-dumpxml", NET]))):
        args = ["allow", "10.77.10.1", home_policy.DOMAIN]
        args.extend(f"{label}={address}" for label, address in home_policy.RECORDS.items())
        with (lab.VM / "check_dns.py").open() as checks:
            subprocess.run(ssh + ["python3 -", *args], stdin=checks, check=True, timeout=30)
        check_dns.probe("deny", "10.77.10.1", home_policy.DOMAIN)
        socket.getaddrinfo("deb.debian.org", 443)
    check_inbound(ssh)
    with socket.socket() as listener:
        listener.bind(("10.77.10.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        with (lab.VM / "check_flows.py").open() as checks:
            subprocess.run(ssh + [f"python3 - {port}"], stdin=checks, check=True, timeout=50)


def check_inbound(ssh):
    # Test against an actual listening socket. Closing SSH stdin releases it.
    code = ("import socket, sys; sock = socket.socket(); "
            f"sock.bind(('{GUEST.ip}', 0)); sock.listen(); "
            "print(sock.getsockname()[1], flush=True); sys.stdin.read()")
    with subprocess.Popen(ssh + ["timeout 12 python3 -c " + shlex.quote(code)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        port = int(proc.stdout.readline())
        try:
            with socket.create_connection((str(GUEST.ip), port), timeout=3):
                raise SystemExit(f"Unexpected Fedora access to Debian port {port}")
        except TimeoutError:
            print("PASS  dropped Fedora connection to non-SSH listener")
        proc.stdin.close()
        if proc.wait(timeout=12):
            raise SystemExit("Debian listener exited unexpectedly")


def change_policy(action):
    instance = str(uuid.UUID((STATE / "instance-id").read_text().strip()))
    helper = ["pkexec", "/usr/bin/python3", "-I", str(lab.VM / "home_policy.py")]
    active = ET.fromstring(lab.output(READ + ["net-dumpxml", NET]))
    filtered = active.find("bridge").get("zone") == home_policy.ZONE
    dns_action = action in ("dns", "dns-off")
    if dns_action and not filtered:
        raise SystemExit("Run make home-filter first.")
    unchanged = has_dns(active) == (action == "dns") if dns_action else filtered == (action == "filter")
    if unchanged:
        manage("check" if dns_action else "up")
        return
    if action in ("filter", "dns"):
        manage("check")
    run(*helper, action, instance)
    try:
        manage("up")
        run("curl", "--noproxy", "*", "-4fsSI", "--max-time", "10",
            "-o", "/dev/null", "https://deb.debian.org/debian/")
    except (Exception, SystemExit, KeyboardInterrupt):
        if action in ("filter", "dns"):
            print("Validation failed. Restoring previous network.", flush=True)
            run(*helper, "dns-off" if dns_action else "isolate", instance)
            manage("up")
        raise


def test_dns_isolation():
    if not has_dns(ET.fromstring(lab.output(READ + ["net-dumpxml", NET]))):
        raise SystemExit("Run make home-dns first.")
    manage("check")
    if lab.running():
        lab.wait_for_ssh()
        with (lab.VM / "check_dns.py").open() as checks:
            subprocess.run(lab.ssh_command() + ["python3 - deny 10.77.10.1", home_policy.DOMAIN],
                           stdin=checks, check=True, timeout=15)
        print("PASS  session guest cannot query the private resolver")
    else:
        print("SKIP  session guest is stopped")
    run("pkexec", "/usr/bin/python3", "-I", str(lab.VM / "home_policy.py"), "dns-test")
    print("PASS  separate network namespace cannot query the private resolver")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["plan", "network", "up", "check", "stop", "filter", "isolate", "deploy", "dns", "dns-off", "dns-test", "grafana", "https-check", "ssh", "docker-check"])
    action = parser.parse_args().action
    validate()
    if action == "plan":
        return
    if os.geteuid() == 0:
        raise SystemExit("Run make as your normal user.")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.stat().st_uid != os.getuid() or STATE.stat().st_mode & 0o077:
        raise SystemExit("Home state must be private and owned by you.")
    with (STATE / "home.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "network":
            network(create=True)
        elif action == "dns-test":
            test_dns_isolation()
        elif action in ("filter", "isolate", "dns", "dns-off"):
            change_policy(action)
        else:
            ssh = manage(action)
    # Interactive sessions must not hold the deployment lock.
    if action == "grafana":
        home_browser.open_grafana(STATE, ssh)
    elif action == "ssh":
        run(*ssh)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
