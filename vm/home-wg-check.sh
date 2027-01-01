#!/usr/bin/bash
# Keep the encrypted UDP socket on Fedora, move only the client into a netns.
set -euo pipefail
umask 077
exec 9>/run/homelab-wg.lock
flock -n 9 || exit 1
export PATH=/usr/sbin:/usr/bin
port=$(wg show wg0 listen-port)
endpoint=$(ip -4 -o addr show dev enp5s0 scope global | awk 'NR==1 {split($4,a,"/");print a[1]}')
: "${endpoint:?Missing LAN address}"
name="hlwg$RANDOM$$"
[[ -z $(wg show wg0 peers) ]] || { echo "Existing peer, skipping temporary test" >&2; exit 1; }
key=$(mktemp /run/homelab-wg.XXXXXXXX)
cleanup() {
    if [[ -n ${pub:-} ]]; then wg set wg0 peer "$pub" remove; fi
    if [[ -e /run/netns/$name ]]; then ip netns del "$name"; fi
    unlink "$key"
}
trap cleanup EXIT
wg genkey > "$key"
pub=$(wg pubkey < "$key")
ip netns add "$name"
wg set wg0 peer "$pub" allowed-ips 10.77.20.2/32
client() { ip netns exec "$name" "$@"; }
ip link add "$name" type wireguard
ip link set "$name" netns "$name" || { ip link del "$name"; exit 1; }
client wg set "$name" private-key "$key" peer "$(wg show wg0 public-key)" \
    endpoint "$endpoint:$port" allowed-ips 0.0.0.0/0
ip -n "$name" addr add 10.77.20.2/32 dev "$name"
ip -n "$name" link set lo up
ip -n "$name" link set "$name" up
ip -n "$name" route add default dev "$name"
client ping -q -n -c 3 -W 2 10.77.20.1
client wg show "$name" latest-handshakes | awk '$2 > 0 {ok=1} END {exit !ok}'
echo "PASS WireGuard $endpoint:$port"
# Route even forbidden targets through the tunnel to test the server filter.
host=grafana.lab.home.arpa
for transport in +notcp +tcp; do
    answer=$(client dig @10.77.20.1 "$host" A +short +tries=1 +time=3 "$transport")
    [[ $answer == 10.77.10.10 ]] || { echo "DNS failed: $answer"; exit 1; }
done
echo 'PASS private DNS UDP/TCP'
client python3 -I - <<'PY'
import socket
for dest,ports in [('10.77.10.10',(22,80,3000,9090,9100)),('10.77.20.1',(22,)),('192.168.1.254',(443,))]:
    for port in ports:
        try:
            socket.create_connection((dest,port),timeout=1).close()
        except TimeoutError:
            continue
        raise SystemExit(f'Unexpected access: {dest}:{port}')
print('PASS SSH, HTTP, monitoring ports and LAN denied')
PY
ca=${1:?Missing public CA}
code=$(client curl -sS --noproxy '*' --cacert "$ca" --resolve "$host:443:$answer" \
    --connect-timeout 4 --max-time 10 -o /dev/null -w '%{http_code}' "https://$host/login")
echo "Grafana TLS /login HTTP $code"
[[ $code == 200 ]]
client curl -fsS --noproxy '*' --cacert "$ca" --resolve "$host:443:$answer" \
    --max-time 10 "https://$host/api/health" | python3 -I -c 'import json,sys; assert json.load(sys.stdin)["database"]=="ok"'
echo 'PASS Grafana database'
for transport in +notcp +tcp; do
    if dig @10.77.20.1 "$host" A +tries=1 +time=1 "$transport" >/dev/null; then
        echo 'DNS reachable outside tunnel' >&2
        exit 1
    fi
done
echo 'PASS direct DNS denied'
