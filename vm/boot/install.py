"""Install boot dependencies only. No --now, reboot, daemon restart or firewall reload."""
import fcntl
import json
import os
from pathlib import Path
import shutil
from string import Template
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET

SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC))
sys.path.insert(1, str(SRC.parent))
import guard
import home_policy
from guard import ROOT, VIRSH, out, require

SYSTEM = Path("/etc/systemd/system")
UNIT = "homelab-home.service"
UNITS = {UNIT: UNIT, "virtnetworkd.service.d/90-homelab.conf": "virtnetworkd.conf.in",
         "wg-quick@wg0.service.d/90-homelab.conf": "wg0.conf.in"}
FILES = ("domain.xml", "guard.py", "firewall.json", "guard.txt", "guard.nft", "route.sh")


def run(*cmd):
    subprocess.run(cmd, check=True, timeout=60)


def render(stage, identity):
    # Derive the definition from the reviewed template, never from a user's writable domain.xml.
    identity = str(uuid.UUID(identity))
    disks = Path("/var/lib/libvirt/images") / identity
    disk, seed = disks / "debian.qcow2", disks / "seed.iso"
    require(disk.is_file() and seed.is_file(), "Expected existing home disk and seed")
    if guard.NAME in out(*VIRSH, "list", "--all", "--name").split():
        live = ET.fromstring(out(*VIRSH, "dumpxml", guard.NAME))
        require(live.findtext("uuid") == identity and
                live.find("devices/disk[@device='disk']/source").get("file") == str(disk),
                "Existing VM does not match the home identity")
    template = Template((SRC.parent / "home-domain.xml").read_text())
    (stage / "domain.xml").write_text(template.substitute(
        name=guard.NAME, instance_id=identity, profile="homelab-filtered", network=guard.NET,
        mac="52:54:00:77:10:10", disk=disk, seed=seed))
    run("virt-xml-validate", stage / "domain.xml", "domain")
    shutil.copyfile(SRC / "guard.py", stage / "guard.py")
    for name in ("guard.nft", "route.sh"):
        shutil.copyfile(SRC.parent / ("home-wg.nft" if name == "guard.nft" else "home-wg-route.sh"),
                        stage / name)
    baseline = out("unshare", "--net", "bash", "-ec",
                   'nft -D port=65011 -f "$1"; nft -s list table inet homelab_wg',
                   "bash", stage / "guard.nft")
    (stage / "guard.txt").write_text(baseline.replace("dport 65011 ", "dport $port "))
    home_policy.check_reload()
    for path, data in home_policy.files().items():
        require((Path("/etc/firewalld") / path).read_text() == data, f"Unexpected {path}")
    with tempfile.TemporaryDirectory() as work:
        run("bash", SRC.parent / "home-wg-policy.sh", work)
        for file in Path(work).glob("*/*.xml"):
            require(file.read_bytes() == (Path("/etc/firewalld") / file.relative_to(work)).read_bytes(),
                    f"Unexpected {file.name}")
    (stage / "firewall.json").write_text(json.dumps(guard.firewall(), sort_keys=True))
    guard.ROOT = stage
    try:
        guard.ready(True)
    finally:
        guard.ROOT = ROOT


def owned():
    require(ROOT.is_dir() and not ROOT.is_symlink() and (ROOT / "managed-v1").is_file(),
            "Unmanaged installation")
    require({p.name for p in ROOT.iterdir()} == set(FILES) | {"managed-v1"}, "Unexpected files")
    for path, src in UNITS.items():
        dest = SYSTEM / path
        require(not dest.is_symlink() and dest.read_bytes() == (SRC / src).read_bytes(),
                f"Unmanaged unit: {path}")


def remove():
    if not ROOT.exists():
        print("Already absent")
        return
    owned()
    run("systemctl", "disable", UNIT)
    for path in UNITS:
        (SYSTEM / path).unlink()
    run("systemctl", "daemon-reload")
    for name in (*FILES, "managed-v1"):
        (ROOT / name).unlink()
    ROOT.rmdir()
    print("Boot integration removed. Running services and guests left untouched.")


def install(identity):
    with tempfile.TemporaryDirectory(dir="/etc") as tmp:
        stage = Path(tmp)
        render(stage, identity)
        if ROOT.exists():
            owned()
            for name in FILES:
                require((ROOT / name).read_bytes() == (stage / name).read_bytes(),
                        f"Drift in {name}; inspect before replacing")
            if out("systemctl", "is-enabled", UNIT) == "enabled":
                print("PASS boot configuration unchanged")
                return
        require(not ROOT.is_symlink(), "Unexpected symlink")
        for path in UNITS:
            dest = SYSTEM / path
            require(not dest.exists() and not dest.is_symlink() and not dest.parent.is_symlink(),
                    f"Existing file: {dest}")
        require(not out("systemctl", "show", UNIT, "-p", "FragmentPath", "--value"),
                "Existing home unit")
        created = []
        enabled = False
        ROOT.mkdir(mode=0o700)
        try:
            for name in FILES:
                shutil.copyfile(stage / name, ROOT / name)
            (ROOT / "managed-v1").touch()
            for path, src in UNITS.items():
                dest = SYSTEM / path
                dest.parent.mkdir(exist_ok=True, mode=0o755)
                with dest.open("xb") as stream:
                    created.append(dest)
                    stream.write((SRC / src).read_bytes())
                dest.chmod(0o644)
            run("restorecon", "-RF", ROOT, *created)
            run("systemd-analyze", "verify", UNIT, "virtnetworkd.service", "wg-quick@wg0.service")
            run("systemctl", "daemon-reload")
            run("systemctl", "enable", UNIT)
            enabled = True
            require(out("systemctl", "is-enabled", UNIT) == "enabled", "Enable failed")
        except BaseException:
            if enabled:
                run("systemctl", "disable", UNIT)
            for path in created:
                path.unlink()
            shutil.rmtree(ROOT)
            run("systemctl", "daemon-reload")
            raise
        print("PASS enabled for next boot only")


if __name__ == "__main__":
    os.umask(0o022)
    os.environ.update(PATH="/usr/sbin:/usr/bin", LC_ALL="C")
    with open("/run/homelab-boot.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if sys.argv[1:] == ["remove"]:
            remove()
        elif len(sys.argv) == 3 and sys.argv[1] == "install":
            install(sys.argv[2])
        else:
            raise SystemExit("Expected install UUID or remove")
