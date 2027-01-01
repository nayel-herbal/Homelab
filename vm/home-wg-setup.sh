#!/usr/bin/bash
# Fedora LAN only. Never print or place private keys in process arguments.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin
umask 077
exec 9>/run/homelab-wg.lock
flock -n 9 || exit 1
stage=$(mktemp -d /run/homelab-wg.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
port=${1:-41820}
[[ $port =~ ^[1-9][0-9]{3,4}$ ]] && ((port >= 1025 && port <= 65535)) || exit 2
dir=/etc/wireguard/homelab
config=/etc/wireguard/wg0.conf
src=$(dirname "$(realpath "$0")")
endpoint=$(ip -4 -o addr show dev enp5s0 scope global | awk '$4 ~ /^192\.168\.1\.[0-9]+\/24$/ {split($4,a,"/");print a[1];exit}')
: "${endpoint:?Expected 192.168.1.0/24 on enp5s0}"
command -v wg wg-quick nft >/dev/null
if [[ -e $config ]] && ! grep -Fxq '# Managed by Homelab LAN' "$config"; then
    echo "Unmanaged wg0.conf" >&2
    exit 1
fi
if [[ -f $config ]] && grep -q "^\[Peer\]" "$config"; then exit 1; fi
if ip link show wg0 &>/dev/null; then
    [[ -f $config ]] && systemctl is-active --quiet wg-quick@wg0 || exit 1
    current=$(wg show wg0 listen-port)
    [[ -z $(wg show wg0 peers) ]] || { echo "Existing peer, refusing reconfiguration" >&2; exit 1; }
fi
if [[ ${current:-} != "$port" && -n $(ss -Huln "sport = :$port") ]]; then
    echo "UDP port in use" >&2
    exit 1
fi
nft -c -D port="$port" -f "$src/home-wg.nft"
if [[ -f $config && ! -s $dir/server.key ]]; then
    echo "Missing server key, refusing rotation" >&2
    exit 1
fi
[[ -d $dir ]] || install -d -m 700 "$dir"
if [[ ! -e $dir/server.key ]]; then
    wg genkey > "$dir/server.key"
fi
wg pubkey < "$dir/server.key" > "$stage/server.pub"
python3 -B -I - "$src" > "$stage/dns.conf" <<'PYDNS'
import sys
sys.path.insert(0,sys.argv[1])
from home_policy import RECORDS, DOMAIN
print("interface=wg0\nexcept-interface=lo\nbind-interfaces\nno-hosts\nno-resolv\nno-poll")
print(f"local=/{DOMAIN}/")
for name, address in RECORDS.items():
    print(f"host-record={name}.{DOMAIN},{address}")
PYDNS
dnsmasq --test --conf-file="$stage/dns.conf"
bash "$src/home-wg-policy.sh" "$stage"
cat > "$stage/wg0.conf" <<CONF
# Managed by Homelab LAN
[Interface]
Address = 10.77.20.1/24
ListenPort = $port
PrivateKey = $(cat "$dir/server.key")
PreUp = nft -D port=$port -f $dir/guard.nft
PostUp = bash $dir/route.sh up
PostDown = bash $dir/route.sh down || true
PostDown = nft delete table inet homelab_wg
CONF
unit=/etc/systemd/system/home-wg-dns.service
firewall=(zones/hlwg.xml policies/hlwg-web.xml policies/hlwg-in.xml)
reload=false
for path in "${firewall[@]}"; do
    target=/etc/firewalld/$path
    if [[ -e $target ]] && ! grep -q '<!-- Homelab WireGuard -->' "$target"; then
        echo "Unmanaged $target" >&2
        exit 1
    fi
    cmp -s "$stage/$path" "$target" || reload=true
done
# Compile the expected rules in an isolated namespace. Compare without counters.
unshare --net bash -ec 'nft -D port="$1" -f "$2"; nft -sn list table inet homelab_wg' \
    bash "$port" "$src/home-wg.nft" > "$stage/expected"
nft -sn list table inet homelab_wg > "$stage/live" 2>/dev/null || :
nft -sn list table ip libvirt_network | grep 'comment "homelab-wg"' > "$stage/routes" || :
if [[ ${current:-} == "$port" && $reload == false ]] &&
    cmp -s "$stage/wg0.conf" "$config" &&
    cmp -s "$stage/server.pub" "$dir/server.pub" &&
    cmp -s "$stage/dns.conf" "$dir/dns.conf" &&
    cmp -s "$src/home-wg-dns.service" "$unit" &&
    cmp -s "$src/home-wg-route.sh" "$dir/route.sh" &&
    cmp -s "$src/home-wg.nft" "$dir/guard.nft" &&
    cmp -s "$stage/expected" "$stage/live" &&
    [[ $(wc -l < "$stage/routes") == 2 ]] &&
    grep -q 'iifname "wg0" oifname "virbr-lab".*tcp dport 443' "$stage/routes" &&
    grep -q 'iifname "virbr-lab" oifname "wg0".*tcp sport 443' "$stage/routes" &&
    [[ $(stat -c %u:%a "$config" "$dir/server.key" | sort -u) == 0:600 ]] &&
    [[ $(wg show wg0 public-key) == "$(cat "$stage/server.pub")" ]] &&
    ip -4 -o addr show wg0 | grep -q '10.77.20.1/24 ' &&
    [[ $(firewall-cmd --get-zone-of-interface=wg0) == hlwg ]] &&
    systemctl is-active --quiet home-wg-dns.service &&
    systemctl is-enabled --quiet home-wg-dns.service &&
    systemctl is-enabled --quiet wg-quick@wg0; then
    echo "WireGuard unchanged (UDP $port)"
    exit 0
fi
if $reload; then
    python3 -B -I -c 'import sys; sys.path.insert(0,sys.argv[1]); import home_policy; home_policy.check_reload()' "$src"
    for path in "${firewall[@]}"; do
        install -m 600 "$stage/$path" "/etc/firewalld/$path"
        restorecon "/etc/firewalld/$path"
    done
    firewall-cmd --check-config
    firewall-cmd --reload
fi
firewall-cmd --get-zone-of-interface=wg0 | grep -Fx hlwg
if [[ -n ${current:-} ]]; then
    systemctl stop wg-quick@wg0
fi
install -m 600 "$stage/wg0.conf" "$config"
install -m 600 "$stage/server.pub" "$stage/dns.conf" "$dir/"
chmod 600 "$dir/server.key"
install -m 600 "$src/home-wg-route.sh" "$dir/route.sh"
install -m 600 "$src/home-wg.nft" "$dir/guard.nft"
restorecon -RF "$dir" "$config"
install -m 644 "$src/home-wg-dns.service" /etc/systemd/system/home-wg-dns.service
restorecon /etc/systemd/system/home-wg-dns.service
systemctl daemon-reload
systemctl enable home-wg-dns.service
systemctl enable --now wg-quick@wg0
systemctl is-active home-wg-dns.service
wg show wg0 listen-port
