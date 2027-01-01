"""Renew an existing home identity only. No libvirt or deployment privileges."""
import argparse
import base64
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import uuid

import home_tls

STATE = Path.home() / ".local/share/HomelabV1-Home"


def renew(force):
    os.umask(0o077)
    if STATE.is_symlink() or STATE.stat().st_mode & 0o077 or STATE.stat().st_uid != os.getuid():
        raise SystemExit("Unsafe home state directory")
    with (STATE / "home.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity = str(uuid.UUID((STATE / "instance-id").read_text().strip()))
        ssh = ["ssh", "-F", "/dev/null", "-i", str(STATE / "id_ed25519"),
               "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=10",
               "-o", "StrictHostKeyChecking=yes", "-o", f'UserKnownHostsFile="{STATE}/known_hosts"',
               "lab@10.77.10.10"]
        actual = subprocess.check_output(ssh + ["cat /etc/homelab-v1"], text=True, timeout=20)
        if actual.strip() != identity:
            raise SystemExit("Home guest identity mismatch")

        def activate(leaf):
            public = base64.b64encode(leaf.read_bytes()).decode()
            helper = Path(__file__).with_name("home_cert_guest.py")
            subprocess.run(ssh + ["sudo -n python3 -I - " + public],
                           input=helper.read_bytes(), check=True, timeout=130)

        home_tls.issue(STATE, ssh, activate=activate, force=force)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="Replace a valid leaf for a manual drill")
    try:
        renew(parser.parse_args().force)
    except BlockingIOError:
        sys.exit("Home operation in progress, retry later")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Certificate renewal failed: {type(error).__name__}. Check SSH, PKI and Nginx logs.")
