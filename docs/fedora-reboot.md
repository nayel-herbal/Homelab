# Validation après redémarrage de Fedora

Ce document ne déclenche aucune action. Obtenir l’accord avant les arrêts,
le redémarrage et toute correction. Conserver un accès local à Fedora.

## Avant l’arrêt

1. Relever `cat /proc/sys/kernel/random/boot_id`, `uname -r`, les unités en
   échec et les états des invités. Vérifier les sauvegardes avec leurs sommes
   SHA-256. La copie locale ne protège pas de la perte du disque Fedora.
2. Sur la VM maison, conserver les résultats des commandes ci-dessous.
   Relever également la dernière valeur horodatée de `up` dans Grafana.
3. Vérifier `sudo dnf5 --cacheonly offline status`, les liens
   `/system-update` et `/etc/system-update` et le noyau par défaut.
   Une nouvelle transaction planifiée change le périmètre du test.
4. Après accord, arrêter proprement chaque VM active et attendre sa disparition
   de `virsh -r -c qemu:///system list` ou `virsh -r -c qemu:///session list`.
   Utiliser `make home-stop` pour la maison. Pour 42, obtenir un accord
   spécifique avant `make stop`. En cas de blocage, suspendre le test.
   Ne jamais forcer un arrêt. Les deux domaines sont transitoires,
   `libvirt-guests` est désactivé. Préserver disques, volumes, XML et clés.

Dans Debian maison, avant et après le redémarrage, via `make home-ssh` :

```bash
set -eo pipefail
{
  sudo docker inspect -f '{{.Name}} {{.Id}} {{.Image}}' homelab-monitoring-{grafana,prometheus,node-exporter}-1
  sudo docker volume inspect -f '{{.Name}} {{.CreatedAt}} {{.Mountpoint}}' homelab-monitoring_grafana-data homelab-monitoring_prometheus-data
} | LC_ALL=C sort | sha256sum
sudo sha256sum /etc/homelab-tls/grafana.crt
```

## Au retour de Fedora, avant toute réparation

Attendre la fin du démarrage avant de se connecter. Depuis `~/Homelab`,
commencer par le rapport passif. Utiliser l’identifiant relevé avant l’arrêt.

```bash
PREVIOUS_BOOT="<identifiant précédent>" make home-boot-report
```

Le rapport affiche les états et les journaux sans appeler libvirt, SSH,
Docker ni l’API firewalld. Un code non nul indique un écart ou une lecture
impossible. Conserver la sortie. Si la VM maison manque, si 42 tourne ou
si une dépendance est en échec, examiner les journaux et signaler la cause
avant toute autre action. Ne pas lancer home-up, home-network, home-deploy,
home-wg-setup, home-boot-install ni de relance systemd.

### Contrôles complémentaires si le premier relevé est conforme

- Vérifier le changement de boot ID, le noyau et `systemctl --failed`.
  Relever les erreurs du démarrage avec `journalctl -b -p err`.
- **Avant toute commande virsh**, vérifier `ip -br -4 addr`,
  `sysctl net.ipv4.ip_forward` (attendu 1) et les services ci-dessous.
  Une requête libvirt peut activer un démon par socket et masquer un défaut.
  Attendre enp5s0 sur le LAN, virbr-lab à 10.77.10.1/24 et wg0 à 10.77.20.1/24.
- Contrôler les zones FedoraWorkstation, hlab et hlwg, les six politiques
  hlab/hlwg, les deux refus DNS directs et les règles nftables. Le démarrage
  de wg0 attend network-online.target, firewalld et virtnetworkd.
  Son précontrôle exige les chaînes guest_input et guest_output
  de libvirt. Les deux règles homelab-wg doivent exister avant les refus.
  Le DNS VPN dépend de wg0. Si un contrôle échoue, conserver les journaux
  avant de proposer une correction. Ne pas relancer home-wg-setup.

```bash
systemctl is-active NetworkManager firewalld virtnetworkd.socket virtqemud.socket wg-quick@wg0 home-wg-dns homelab-home
systemctl is-enabled homelab-home.service
systemctl show homelab-home.service -p Result -p ActiveEnterTimestamp
loginctl list-sessions
# Pour la première session interactive, comparer son heure à ActiveEnterTimestamp.
loginctl show-session "$XDG_SESSION_ID" -p Timestamp -p Class
firewall-cmd --get-active-zones
firewall-cmd --get-active-policies
firewall-cmd --direct --get-all-rules
sudo nft -sn list table inet homelab_wg
sudo nft -sn list table ip libvirt_network | grep -E 'homelab-wg|virbr-lab'
sudo wg show wg0 listen-port
virsh -r -c qemu:///system net-info homelab-private
virsh -r -c qemu:///system domstate homelab-home
virsh -r -c qemu:///session list --all
make home-boot-check
journalctl -b -o short-monotonic -u firewalld -u virtnetworkd -u wg-quick@wg0 -u home-wg-dns -u homelab-home
loginctl show-user "$USER" -p Linger
systemctl --user list-timers homelab-cert.timer
journalctl --user -b -u homelab-cert.service
```

Le réseau libvirt doit être actif, persistant et en autostart. Le démon
virtnetworkd peut sortir après inactivité, son socket reste disponible.
Attendre la fin du démarrage avant de se connecter. Comparer les journaux
de homelab-home et de la première session interactive. La VM maison doit
déjà tourner et la VM 42 rester arrêtée. Le timer utilisateur persistant peut s’exécuter avant
Debian et échouer en SSH. Consigner ce résultat sans relancer le service. Contrôler l’écart d’horloge Fedora/Debian avant TLS.

## Après démarrage automatique de la maison

1. Exécuter `make home-ssh` seulement si la VM maison est déjà active.
   Vérifier dans Debian le marqueur `homelab-filtered` dans
   `/sys/class/dmi/id/product_serial` et le fichier
   `/run/systemd/network/10-netplan-lab0.network.d/50-homelab.conf`.
   Ils distinguent la persistance native du réglage temporaire de home-up.
   Vérifier `ip -4 route show default`, `resolvectl status lab0`,
   DNS 10.77.10.1, domaine ~. et résolution privée et publique.
2. Contrôler que homelab-network-profile précède systemd-networkd et que
   homelab-monitoring-filter précède Docker. Les trois conteneurs utilisent
   unless-stopped. Attendre Nginx et deux collectes Prometheus. Comparer les
   empreintes, expliquer tout changement de certificat par le journal.
3. Exécuter `make home-check`, `make home-docker-check` (3 flux et 21 refus),
   `make home-https-check`. Vérifier les refus hors tunnel. Pour le diagnostic
   initial, exclure `make home-wg-check` (création de pair temporaire) et
   `make home-cert-check` (rotation possible). Demander un accord séparé.
4. Dans Debian, depuis /opt/homelab-monitoring, lancer avec sudo
   `python3 check_prometheus.py --segmented` et
   `python3 check_grafana.py --segmented`. Vérifier les 10 panneaux,
   12 requêtes, les données antérieures à l'arrêt et la reprise de collecte.
5. Laisser 42 arrêtée. Ne pas lancer `make up`, qui redéploie.
   Rapporter séparément les contrôles réussis, en échec et non exécutés.
   Attendre un accord avant toute intervention.
