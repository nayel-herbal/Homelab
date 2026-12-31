#!/usr/bin/env bash
# Run in the disposable Debian guest. Both endpoints live in temporary network namespaces.
set -euo pipefail
umask 077
test -f /etc/homelab-v1 || { echo "Use make vpn-test from the host." >&2; exit 1; }

keys=$(mktemp -d /run/homelab-wg.XXXXXXXX)
client="client-$(basename "$keys")"
server="server-$(basename "$keys")"
cleanup() {
    ip netns del "$client" 2>/dev/null || true
    ip netns del "$server" 2>/dev/null || true
    rm -rf "$keys"
}
trap cleanup EXIT
ip netns add "$client"
ip netns add "$server"

# The virtual Ethernet pair carries the WireGuard UDP traffic.
ip -n "$client" link add uplink0 type veth peer name uplink1 netns "$server"
ip -n "$client" addr add 192.0.2.1/30 dev uplink0
ip -n "$server" addr add 192.0.2.2/30 dev uplink1
ip -n "$client" link set uplink0 up
ip -n "$server" link set uplink1 up

for peer in "$client" "$server"; do
    wg genkey > "$keys/$peer"
    wg pubkey < "$keys/$peer" > "$keys/$peer.pub"
    ip -n "$peer" link set lo up
    ip -n "$peer" link add wg0 type wireguard
done

ip netns exec "$server" wg set wg0 private-key "$keys/$server" listen-port 51820 \
    peer "$(cat "$keys/$client.pub")" allowed-ips 198.51.100.1/32
ip netns exec "$client" wg set wg0 private-key "$keys/$client" \
    peer "$(cat "$keys/$server.pub")" allowed-ips 198.51.100.2/32 endpoint 192.0.2.2:51820
ip -n "$server" addr add 198.51.100.2/30 dev wg0
ip -n "$client" addr add 198.51.100.1/30 dev wg0
ip -n "$server" link set wg0 up
ip -n "$client" link set wg0 up
ip netns exec "$client" ping -n -I wg0 -c 3 -W 3 198.51.100.2
ip netns exec "$client" wg show wg0 latest-handshakes | awk '$2 > 0 { ok=1 } END { exit !ok }'
echo "PASS  WireGuard handshake and tunnel traffic inside Debian"
