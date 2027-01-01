#!/usr/bin/bash
# libvirt's NAT bridge rejects even firewalld-approved routed connections.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin
table=(ip libvirt_network)
for chain in guest_input guest_output; do
    rules=$(nft -a list chain "${table[@]}" "$chain")
    while read -r handle; do
        [[ -z $handle ]] || nft delete rule "${table[@]}" "$chain" handle "$handle"
    done < <(awk '/comment "homelab-wg"/ {print $NF}' <<< "$rules")
done
if [[ $1 == up ]]; then
    nft -f - <<'NFT'
insert rule ip libvirt_network guest_input iifname "wg0" oifname "virbr-lab" ip saddr 10.77.20.2 ip daddr 10.77.10.10 tcp dport 443 ct state new,established counter accept comment "homelab-wg"
insert rule ip libvirt_network guest_output iifname "virbr-lab" oifname "wg0" ip saddr 10.77.10.10 ip daddr 10.77.20.2 tcp sport 443 ct state established counter accept comment "homelab-wg"
NFT
fi
