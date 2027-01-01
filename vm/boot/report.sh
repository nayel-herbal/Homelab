#!/usr/bin/bash
# Initial evidence only. Do not query libvirt, firewalld's D-Bus API, SSH or Docker.
set -uo pipefail
export LC_ALL=C
status=0
problem() {
    printf 'ALERTE  %s\n' "$*"
    status=1
}
boot=$(cat /proc/sys/kernel/random/boot_id) || exit 2
echo "Fedora  $boot  $(uname -r)"
if [[ -n ${PREVIOUS_BOOT:-} && $boot == "$PREVIOUS_BOOT" ]]; then
    problem "Même démarrage Fedora que la référence"
fi
units=(NetworkManager.service firewalld.service virtnetworkd.socket virtqemud.socket
       wg-quick@wg0.service home-wg-dns.service homelab-home.service)
for unit in "${units[@]}"; do
    state=$(systemctl is-active "$unit")
    printf '%-28s %s\n' "$unit" "$state"
    [[ $state == active ]] || problem "$unit"
done
systemctl is-enabled --quiet homelab-home.service || problem "Démarrage maison désactivé"
systemctl show homelab-home.service -p Result -p ActiveEnterTimestamp
systemctl --failed --no-pager --no-legend
ip -br -4 addr show
[[ $(cat /proc/sys/net/ipv4/ip_forward) == 1 ]] || problem "Transfert IPv4 désactivé"
for pair in virbr-lab:10.77.10.1/24 wg0:10.77.20.1/24; do
    ip -o -4 addr show dev "${pair%:*}" | awk '{print $4}' | grep -Fxq "${pair#*:}" ||
        problem "Adresse manquante $pair"
done
# Read process names without showing the full QEMU command lines.
if guests=$(ps -C qemu-system-x86_64 -o args=); then
    grep -Fq 'guest=homelab-home,' <<< "$guests" || problem "Processus maison non visible"
    if grep -Fq 'guest=homelab-v1,' <<< "$guests"; then problem "VM 42 déjà active"; fi
else
    problem "Aucun processus QEMU visible"
fi
[[ $(loginctl show-user "$USER" -p Linger --value) == yes ]] || problem "Linger inactif"
systemctl --user is-active --quiet homelab-cert.timer || problem "Timer HTTPS inactif"
systemctl --user show homelab-cert.timer -p NextElapseUSecRealtime
systemctl --user show homelab-cert.service -p Result
journalctl -b --no-pager -o short-monotonic -n 25 -u firewalld -u virtnetworkd \
    -u wg-quick@wg0 -u home-wg-dns -u homelab-home || problem "Journal système indisponible"
journalctl --user -b --no-pager -n 4 -u homelab-cert.service || problem "Journal utilisateur indisponible"
exit "$status"
