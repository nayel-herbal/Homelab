#!/usr/bin/python3
"""Restrict the two monitoring bridges without replacing Docker's rules."""
from pathlib import Path
import subprocess
import sys

BRIDGES = ("hl-query", "hl-scrape")
CHAINS = {"INPUT": "HL-MON-IN", "OUTPUT": "HL-MON-OUT", "DOCKER-USER": "HL-MON-FWD"}


def rules(ipv6):
    result = {name: [] for name in CHAINS.values()}
    for bridge in BRIDGES:
        if not ipv6:
            # Only Nginx workers can initiate a connection from Debian.
            if bridge == "hl-query":
                result["HL-MON-OUT"].append(
                    "-d 10.77.30.2/32 -o hl-query -p tcp -m tcp --dport 3000 "
                    "-m owner --uid-owner 33 -j ACCEPT")
                result["HL-MON-IN"].append(
                    "-s 10.77.30.2/32 -i hl-query -p tcp -m tcp --sport 3000 "
                    "-m conntrack --ctstate ESTABLISHED -j ACCEPT")
            src, dst, port = (("10.77.30.2", "10.77.30.3", 9090) if bridge == "hl-query"
                              else ("10.77.31.2", "10.77.31.3", 9100))
            result["HL-MON-FWD"].extend([
                f"-s {src}/32 -d {dst}/32 -i {bridge} -o {bridge} -p tcp -m tcp --dport {port} -j ACCEPT",
                f"-s {dst}/32 -d {src}/32 -i {bridge} -o {bridge} -p tcp -m tcp --sport {port} "
                "-m conntrack --ctstate ESTABLISHED -j ACCEPT",
            ])
        result["HL-MON-IN"].append(f"-i {bridge} -j DROP")
        result["HL-MON-OUT"].append(f"-o {bridge} -j DROP")
        result["HL-MON-FWD"].extend([f"-i {bridge} -j DROP", f"-o {bridge} -j DROP"])
    return result


def apply(ipv6, check):
    tool = "ip6tables" if ipv6 else "iptables"
    desired = rules(ipv6)
    # IPv6 Docker support is disabled. Guard FORWARD directly in that family.
    parents = dict(CHAINS)
    if ipv6:
        parents["FORWARD"] = parents.pop("DOCKER-USER")
    saved = subprocess.check_output([tool, "-w", "-S"], text=True).splitlines()
    update = []
    if not ipv6 and "-N DOCKER-USER" not in saved:
        update.append("-N DOCKER-USER")
    for parent, chain in parents.items():
        hook = f"-A {parent} -j {chain}"
        current = [line for line in saved if line.startswith(f"-A {parent} ")]
        if hook not in current[:1] or current.count(hook) != 1:
            update.extend([f"-D {parent} -j {chain}"] * current.count(hook))
            update.append(f"-I {parent} 1 -j {chain}")
        present = [line for line in saved if line.startswith(f"-A {chain} ")]
        wanted = [f"-A {chain} {rule}" for rule in desired[chain]]
        if present != wanted:
            update.append(("-F " if f"-N {chain}" in saved else "-N ") + chain)
            update.extend(wanted)
    if not update:
        return
    if check:
        raise SystemExit(f"{tool} monitoring rules are missing or out of order")
    # Define new chains before referencing them. Commit the changes atomically.
    update.sort(key=lambda line: not line.startswith("-N "))
    payload = "\n".join(["*filter", *update, "COMMIT", ""])
    subprocess.run([tool + "-restore", "--wait", "--noflush"], input=payload, text=True, check=True)
    print(f"Updated {tool} monitoring rules")


if __name__ == "__main__":
    check = sys.argv[1:] == ["--check"]
    if not check:
        subprocess.run(["modprobe", "br_netfilter"], check=True)
    for name in ("iptables", "ip6tables"):
        if Path(f"/proc/sys/net/bridge/bridge-nf-call-{name}").read_text().strip() != "1":
            raise SystemExit(f"Bridge filtering disabled for {name}")
    for family in (True, False):
        apply(family, check)
