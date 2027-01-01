#!/bin/sh
# Install only in the home guest, after Fedora has checked the filtered network.
set -eu
unit=homelab-network-profile.service
file=/etc/systemd/system/$unit
profile=/etc/homelab-filtered.network.conf
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
cat > "$temp/$unit" <<'UNIT'
[Unit]
Description=Apply the filtered lab0 profile before networkd
DefaultDependencies=no
After=systemd-remount-fs.service
Before=systemd-networkd.service

[Service]
Type=oneshot
ExecCondition=/usr/bin/grep -Fxq homelab-filtered /sys/class/dmi/id/product_serial
ExecStart=/usr/bin/install -Dm644 /etc/homelab-filtered.network.conf /run/systemd/network/10-netplan-lab0.network.d/50-homelab.conf
RemainAfterExit=yes

[Install]
WantedBy=systemd-networkd.service
UNIT
cat > "$temp/profile" <<'PROFILE'
[Network]
DNS=10.77.10.1
Domains=~.

[Route]
Destination=0.0.0.0/0
Gateway=10.77.10.1
PROFILE
if ! cmp -s "$temp/$unit" "$file" || ! cmp -s "$temp/profile" "$profile"; then
    systemd-analyze verify "$temp/$unit"
    install -m 644 "$temp/profile" "$profile"
    install -m 644 "$temp/$unit" "$file"
    systemctl daemon-reload
fi
systemctl is-enabled --quiet "$unit" || systemctl enable "$unit"
