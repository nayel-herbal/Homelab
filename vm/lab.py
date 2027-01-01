"""Manage one disposable libvirt domain with a persistent, private disk."""
import argparse
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import shutil
import socket
from string import Template
import subprocess
import sys
import tempfile
import time
import uuid
from xml.sax.saxutils import escape

VM = Path(__file__).resolve().parent
PROJECT = VM.parent
SCHOOL = Path.home() / "goinfre"
STORAGE = SCHOOL if SCHOOL.is_dir() else Path.home() / ".local/share"
STATE = (STORAGE / "HomelabV1-VM").resolve()
DISK = STATE / "debian.qcow2"
SEED = STATE / "seed.iso"
KEY = STATE / "id_ed25519"
IDENTITY = STATE / "instance-id"
VIRSH = ["virsh", "-c", "qemu:///session"]
NAME = "homelab-v1"
SSH_PORT = 2223
HTTP_PORT = 8081
BUILD = "20261217-2695"
IMAGE = f"debian-13-generic-amd64-{BUILD}.qcow2"
URL = f"https://cloud.debian.org/images/cloud/trixie/{BUILD}/{IMAGE}"
SHA512 = (
    "9f1a8c1fbca490070086a4c815400a9e6da6815aabe14cc855f295177feb51b4"
    "d24eb88beeafcd8979231f7b0571b03cea264aa4a1c4eb8e18fcbcf8fb953c96"
)


def output(command):
    return subprocess.check_output(command, text=True).strip()


def iso_writer():
    for name in ("genisoimage", "xorrisofs", "mkisofs", "pycdlib-genisoimage"):
        if shutil.which(name):
            return name
    raise SystemExit("Missing ISO writer. See the no-sudo fallback in README.md.")


def running():
    domains = output(VIRSH + ["list", "--all", "--name"]).splitlines()
    if NAME not in domains:
        return False
    if not IDENTITY.is_file() or output(VIRSH + ["domuuid", NAME]) != IDENTITY.read_text().strip():
        raise SystemExit("An unrelated homelab-v1 domain exists. Choose a free domain name first.")
    if NAME not in output(VIRSH + ["list", "--name"]).splitlines():
        raise SystemExit("An inactive persistent domain already owns the lab name.")
    return True


def check_storage_permissions():
    if STATE.exists() and (STATE.stat().st_uid != os.getuid() or STATE.stat().st_mode & 0o077):
        raise SystemExit(f"Use a private directory owned by you (mode 0700): {STATE}")


def write_domain(folder, name, instance):
    domain = Template((VM / "domain.xml").read_text()).substitute(
        name=name, instance_id=instance,
        disk=escape(str(folder / DISK.name), {'"': '&quot;'}),
        seed=escape(str(folder / SEED.name), {'"': '&quot;'}),
        ssh_port=SSH_PORT, http_port=HTTP_PORT)
    path = folder / "domain.xml"
    path.write_text(domain)
    return path


def probe_hardware(storage):
    # Use a unique transient domain and blank media. The guest CPU never runs.
    instance = str(uuid.uuid4())
    with tempfile.TemporaryDirectory(prefix="homelab-probe-", dir=storage) as folder:
        scratch = Path(folder)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2",
                        scratch / DISK.name, "20G"], check=True)
        (scratch / SEED.name).write_bytes(bytes(2048))
        xml = write_domain(scratch, f"{NAME}-probe-{instance[:8]}", instance)
        print("Checking the Q35 hardware layout in a temporary paused VM...", flush=True)
        subprocess.run(VIRSH + ["create", xml, "--validate", "--paused", "--autodestroy"],
                       check=True, stdout=subprocess.DEVNULL)
        # Wait for libvirt to release the port forwards before the real launch.
        for _ in range(50):
            if instance not in output(VIRSH + ["list", "--uuid"]).splitlines():
                return
            time.sleep(0.1)
        raise SystemExit("Waiting for libvirt to finish cleaning up the test VM. Retry make doctor.")


def doctor():
    print(f"Host: {platform.machine()}, Linux {platform.release()}, Python {platform.python_version()}")
    print(f"VM storage: {STATE}", flush=True)
    required = ("virsh", "qemu-img", "qemu-system-x86_64", "curl", "ssh", "ssh-keygen", "tar")
    missing = [name for name in required if not shutil.which(name)]
    if sys.version_info < (3, 11):
        missing.append("Python 3.11 or later")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        missing.append("read/write access to /dev/kvm")
    if missing:
        raise SystemExit("Missing: " + ", ".join(missing))
    print(output(["qemu-system-x86_64", "--version"]).splitlines()[0])
    print(output(VIRSH + ["version"]))
    storage = next(folder for folder in (STATE, STORAGE, Path.home()) if folder.is_dir())
    print(f"Storage available: {shutil.disk_usage(storage).free / 2**30:.1f} GiB")
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            print(f"Memory available: {int(line.split()[1]) / 2**20:.1f} GiB (guest uses 2 GiB)")
            break
    if "user" not in output(["qemu-system-x86_64", "-netdev", "help"]).split():
        raise SystemExit("QEMU user-mode networking is unavailable on this host.")
    if running():
        print("The lab is running. Skipping the offline disk and hardware checks.")
        return True
    check_storage_permissions()
    if SEED.exists() and not (IDENTITY.is_file() and KEY.is_file()):
        raise SystemExit("The cloud-init seed is missing its original identity or key.")
    if DISK.exists():
        if not SEED.is_file():
            raise SystemExit("Incomplete VM state. Restore the missing files before starting this disk.")
        info = json.loads(output(["qemu-img", "info", "--output=json", "-f", "qcow2", DISK]))
        print(f"Existing disk: {info['format']}, {info['virtual-size'] / 2**30:g} GiB virtual size")
    if not SEED.exists():
        print(f"ISO writer: {iso_writer()}")
    for port in (SSH_PORT, HTTP_PORT):
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                test.bind(("127.0.0.1", port))
            except OSError as error:
                raise SystemExit(f"Loopback port {port} unavailable: {error}") from error
    probe_hardware(storage)
    print(f"PASS  KVM, Q35, VGA, virtio NIC, storage and loopback ports {SSH_PORT}/{HTTP_PORT}")
    return False


def create_disk(disk=DISK):
    if disk.exists():
        return
    print(f"Downloading Debian 13 build {BUILD} (417 MiB)", flush=True)
    with tempfile.TemporaryDirectory(dir=disk.parent) as folder:
        image = Path(folder) / IMAGE
        subprocess.run(["curl", "--fail", "--location", "--proto", "=https", "--retry", "3",
                        "--connect-timeout", "20", "--progress-bar", "-o", image, URL], check=True)
        with image.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha512").hexdigest()
        if digest != SHA512:
            raise SystemExit("Debian image checksum mismatch. The download was discarded.")
        subprocess.run(["qemu-img", "resize", "-f", "qcow2", image, "20G"], check=True)
        image.rename(disk)


def prepare_seed(state, name, network=None):
    identity = state / "instance-id"
    key = state / "id_ed25519"
    seed = state / "seed.iso"
    if not identity.exists():
        identity.write_text(str(uuid.uuid4()))
    instance = identity.read_text().strip()
    if not key.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name,
                        "-f", key], check=True)
    if not seed.exists():
        public_key = output(["ssh-keygen", "-y", "-P", "", "-f", key])
        config = Template((VM / "user-data").read_text()).substitute(
            public_key=public_key, instance_id=instance, hostname=name)
        with tempfile.TemporaryDirectory(dir=state) as folder:
            seed_dir = Path(folder)
            (seed_dir / "user-data").write_text(config)
            (seed_dir / "meta-data").write_text(f"instance-id: {instance}\nlocal-hostname: {name}\n")
            files = ["user-data", "meta-data"]
            if network:
                (seed_dir / "network-config").write_text(network)
                files.append("network-config")
            subprocess.run([iso_writer(), "-quiet", "-o", "seed.iso", "-V", "cidata",
                            "-J", "-R", *files], cwd=folder, check=True)
            (seed_dir / "seed.iso").rename(seed)
    return instance


def prepare_machine():
    instance = prepare_seed(STATE, NAME)
    create_disk()
    write_domain(STATE, NAME, instance)


def ssh_command(host="127.0.0.1", port=SSH_PORT, state=STATE):
    return ["ssh", "-F", "/dev/null", "-p", str(port), "-i", str(state / KEY.name),
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=10",
            "-o", "StrictHostKeyChecking=accept-new", "-o", f'UserKnownHostsFile="{state}/known_hosts"',
            f"lab@{host}"]


def wait_for_ssh(command=None, expected=None):
    command = command or ssh_command()
    expected = expected or IDENTITY.read_text().strip()
    deadline = time.monotonic() + 240
    print("Waiting for the guest identity over SSH...", flush=True)
    while time.monotonic() < deadline:
        probe = subprocess.run(command + ["cat /etc/homelab-v1"],
                               capture_output=True, text=True)
        if probe.returncode == 0:
            if probe.stdout.strip() != expected:
                raise SystemExit("Guest identity mismatch. Stopping before deployment.")
            return
        time.sleep(2)
    raise SystemExit(f"Guest did not become ready. {probe.stderr.strip()}\n"
                     "Check the guest serial console in the selected libvirt profile.")


def deploy(ssh=None, expected=None, pki=None):
    ssh = ssh or ssh_command()
    wait_for_ssh(ssh, expected)
    print("Running Ansible inside Debian...", flush=True)
    files = ("site.yml", "nginx.site", "compose.yaml", "prometheus/prometheus.yml",
             "check_metrics.py", "check_prometheus.py", "check_grafana.py",
             "grafana/datasources/prometheus.yaml", "grafana/dashboards/provider.yaml",
             "grafana/panels/homelab.json")
    archive = ["tar", "-C", PROJECT / "ansible", "-cf", "-", *files]
    if pki:
        archive.extend(["grafana-https.site", "check_https.py", "segmentation.yml",
                        "compose.home.yaml", "monitoring_filter.py", "monitoring-filter.service",
                        "check_networks.py", "-C", pki, "ca.crt", "grafana.crt"])
    payload = subprocess.check_output(archive)
    command = """set -eu
    cloud-init status --wait
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    tar -xf - -C "$work"
    if ! command -v ansible-playbook >/dev/null; then
        sudo apt-get -o Acquire::Retries=3 update
        sudo env DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y --no-install-recommends ansible-core
    fi
    if [ -f "$work/grafana.crt" ]; then
        sudo ansible-playbook -i localhost, -c local "$work/site.yml" -e home_https=true
        sudo python3 "$work/check_https.py"
    else
        sudo ansible-playbook -i localhost, -c local "$work/site.yml"
    fi
    """
    subprocess.run(ssh + [command], input=payload, check=True)


def check():
    connection = http.client.HTTPConnection("127.0.0.1", HTTP_PORT, timeout=5)
    try:
        connection.request("GET", "/healthz")
        response = connection.getresponse()
        if response.status != 200 or response.read(64) != b"homelab-v1 ok\n":
            raise SystemExit(f"Unexpected health response (HTTP {response.status}).")
    finally:
        connection.close()
    print(f"PASS  http://127.0.0.1:{HTTP_PORT}/healthz  HTTP 200  homelab-v1 ok")


def provision(action):
    if action == "up":
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not STATE.is_dir():
        raise SystemExit("No VM state here. Run make up.")
    check_storage_permissions()
    with (STATE / "provision.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "up":
            if not doctor():
                prepare_machine()
                subprocess.run(VIRSH + ["create", STATE / "domain.xml", "--validate"], check=True)
        elif not running():
            raise SystemExit("The lab is stopped. Run make up.")
        deploy()
        check()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["doctor", "up", "deploy", "check", "vpn-test",
                                             "ssh", "grafana", "stop"])
    action = parser.parse_args().command
    if STATE.is_relative_to(PROJECT) or PROJECT.is_relative_to(STATE):
        raise SystemExit("Keep the checkout and VM storage in separate directories.")
    if action == "doctor":
        doctor()
        return
    if action in ("up", "deploy"):
        provision(action)
        return
    if not running():
        if action == "stop":
            print("Already stopped.")
            return
        raise SystemExit("The lab is stopped. Run make up.")
    if action == "ssh":
        subprocess.run(ssh_command(), check=True)
    elif action == "grafana":
        check_storage_permissions()
        wait_for_ssh()
        command = ssh_command()
        command[-1:-1] = ["-o", "ExitOnForwardFailure=yes",
                          "-L", "127.0.0.1:3001:127.0.0.1:3000"]
        print("Once connected, open http://127.0.0.1:3001/d/homelab-v1/guest in Fedora.")
        print("Keep this shell open. Type exit to close the tunnel.", flush=True)
        subprocess.run(command, check=True)
    elif action == "check":
        check()
    elif action == "vpn-test":
        with (VM / "vpn-test.sh").open() as script:
            subprocess.run(ssh_command() + ["sudo bash -s"], stdin=script, check=True)
    elif action == "stop":
        subprocess.run(VIRSH + ["shutdown", IDENTITY.read_text().strip()], check=True)
        for _ in range(60):
            if not running():
                print("Stopped. The disk is saved locally.")
                return
            time.sleep(1)
        raise SystemExit("Shutdown is still pending. Check virsh -c qemu:///session list.")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, http.client.HTTPException, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
