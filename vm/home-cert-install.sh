#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
base=$HOME/.local/share/HomelabV1-Home
units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
test -f "$base/pki/ca.crt" && test -f "$base/pki/ca.key" || exit 1
systemd-analyze --user verify ./homelab-cert.service ./homelab-cert.timer
mkdir -p "$units" "$base/renew"
for file in home_cert_guest.py home_cert_renew.py home_tls.py; do
    install -m 600 "$file" "$base/renew/$file"
done
for file in homelab-cert.service homelab-cert.timer; do
    install -m 600 "$file" "$units/$file"
done
systemctl --user daemon-reload
systemctl --user enable --now homelab-cert.timer
systemctl --user start homelab-cert.service
systemctl --user list-timers homelab-cert.timer --no-pager
