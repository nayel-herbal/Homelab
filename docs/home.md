# Fedora home staging profile

Run these targets as the normal Fedora user. The existing `make up`, `make check`
and `make stop` still use `qemu:///session` without host sudo. They continue to
manage the school VM, including while the home candidate runs.

1. Run `make home-plan` to validate the XML with `virt-xml-validate`.
   Run `python3 vm/test_home.py` for offline regression tests (requires
   `isoinfo`, an ISO writer and `ssh-keygen`).
2. Run `make home-network` to create the persistent `homelab-private` network
   in `qemu:///system`. Fedora needs active firewalld, modular libvirt and authorization
   through Polkit. This enables network autostart and, if needed, enables
   `virtnetworkd.service` at boot using `pkexec`.
   The bridge `virbr-lab` uses 10.77.10.1/24 in the drop zone. This staging
   network has no forwarding, DNS or DHCP.
3. Run `make home-up` to download and verify a fresh Debian image and boot
   `homelab-home` at 10.77.10.10/24. Allow 2 GiB of extra guest RAM and
   space for a 20 GiB sparse disk. The guest has no default route.
   Only the host needs Internet access. The script checks the VM UUID,
   SSH identity marker and cloud-init status. Repeat with `make home-check`.
4. Run `make home-stop` to request shutdown of the candidate only. After it
   stops, the transient domain disappears. The private network stays active.
   After a host restart, verify it with `virsh -r -c qemu:///system net-info
   homelab-private` and run `make home-up` to start the guest manually.

Keep the private key and identity in `~/.local/share/HomelabV1-Home`.
The corresponding disk and seed live in `/var/lib/libvirt/images/<instance-id>/`.
Existing volumes block fresh installation. Inspect any interrupted
copy before retrying. Never point either profile at the other profile's disk.

This phase prepares an independent rebuild. It copies no application data.
Keep the session VM until filtered egress, provisioning, service tests and
any required data restoration have been validated separately.

## Filtered provisioning network

Start from the isolated guest above. Run `make home-filter` to change the home
profile. The transition gracefully stops only `homelab-home`, loads the lab
zone and policies with a normal firewalld reload, switches the private bridge
to libvirt NAT over `enp5s0`, then starts and checks the guest. Polkit can
request authentication for the transition and guest startup. The profile
expects FedoraWorkstation on that uplink and IPv4 forwarding already enabled.
Before reloading, the helper compares active and permanent zone and policy
rules, excluding dynamic interface assignments. Preserve any other temporary
firewalld changes before switching modes.

The `hlab` zone and its four policies drop new traffic by default. Established
replies remain allowed. The following exceptions are specific to this stage.

| Origin | Destination | Protocol |
| --- | --- | --- |
| Fedora 10.77.10.1 | Debian 10.77.10.10 | SSH TCP 22 |
| Debian 10.77.10.10 | libvirt DNS 10.77.10.1 | UDP and TCP 53 |
| Debian 10.77.10.10 | Public IPv4 via enp5s0 | TCP 443 |

The HTTPS rule filters addresses and ports. It allows public destinations
beyond Debian mirrors. It does not inspect TLS or block DNS over HTTPS.
The special-use exclusions cover the home LAN, other private networks and
shared IPv4 space. There is no guest IPv6 default route. Use the private DNS step below to
add local records to the forwarder. There is no inbound port forwarding.

After checking the saved and live network, bridge and firewall policies,
the launcher puts the selected profile in the VM's SMBIOS serial number.
On the first filtered startup, `make home-up` installs
`homelab-network-profile.service` in Debian. The service runs before
systemd-networkd. Only the `homelab-filtered` marker enables the runtime
drop-in for Netplan's lab0 network. It sets the default gateway and DNS
server to 10.77.10.1 and the DNS routing domain to `~.`. A missing marker
or the isolated profile leaves the base static address alone. The drop-in
lives in /run and disappears at shutdown.

For an existing running VM, use `make home-up` once to install the unit,
then `make home-stop` and, after shutdown, `make home-up` to refresh SMBIOS.
After a Debian reboot, use `make home-check` directly to verify persistence.
Run `make home-docker-check` and `make home-https-check` after the services
are ready. Without the optional system unit below, the transient VM still
needs a manual `make home-up` after a Fedora reboot.

To check idempotence, repeat `make home-up` twice on the running filtered
guest. Compare the unit and profile hashes and timestamps, systemd invocation
IDs, lab0 routes and DNS settings, iptables rules and container IDs before
and after each run. Expect no changes. Repeat `make home-wg-check` with
no permanent peer and `make check` if the session VM is running.

Tests use a real HTTPS connection, DNS queries and temporary
listeners on both ends. The LAN test assumes a gateway at 192.168.1.254.
A timeout alone cannot establish which device dropped a packet.

### Unattended Fedora startup

After installing the filtered network, private DNS and WireGuard, run
`make home-boot-install` once. It checks the current configuration,
installs root-owned files in /etc/homelab-boot and systemd system units,
and enables homelab-home.service for multi-user.target. Repeating the
installation checks for drift. No host service or VM is restarted.
The installed VM definition uses the existing UUID, disk and seed from
system libvirt. It contains no home-directory path, keys or session VM.

The system virtnetworkd drop-in requires firewalld first. This dependency
also applies to other networks served by that system daemon. The wg0
drop-in waits for network-online.target, firewalld and libvirt, then checks
the actual bridge, routing, firewall and libvirt reject chains before
wg-quick starts. Its existing PreUp installs the VPN filter before listening.
The guest unit checks the live VPN table and HTTPS exceptions before
creating the transient domain. Missing prerequisites block startup after
a bounded wait. The unit requests graceful guest shutdown at system shutdown.
It does not force power-off or monitor guest application health.

Run `make home-boot-report` before any libvirt request after reboot.
Use `make home-boot-check` for live prerequisites and
`python3 -B vm/boot/test_guard.py` for isolated tests. For boot verification,
see [the Fedora checklist](fedora-reboot.md). Do not use home-up to mask
a failed automatic start. Check the system journal first.

For rollback, run `make home-boot-remove` from the same checkout. This
disables the unit, removes the managed files and reloads systemd metadata.
It does not stop running guests, reload firewalld or undo WireGuard itself.
The next boot returns to manual VM startup. Roll back before changing the
managed network or switching to the isolated profile. After rollback,
shut down the transient guest manually before powering off Fedora.

### Return to isolation

Run `make home-isolate` to restart the candidate on the original network
without forwarding, DNS or a default route. The helper removes only matching
lab policy files. Keep the same checkout during rollback. The disk, keys and
session VM are retained. Run `make home-check` and `make check` afterwards.
On failed validation during the initial switch, the controller attempts the
same rollback and can prompt for authentication. If interrupted after the
guest stops, inspect `virsh -r -c qemu:///system net-info homelab-private`
and use `make home-network` then `make home-up` to resume the saved profile.

## Provision the home guest

Run `make home-dns` first, then `make home-deploy` with the filtered guest running. The command checks
the network, verifies the guest identity and runs the same Ansible playbook as
the session profile over SSH to 10.77.10.10. The Debian image uses HTTPS for
both APT mirrors. Keep outbound HTTP blocked. The playbook tests Nginx and
Grafana inside Debian. Fedora repeats the flow checks after provisioning.

Run `make home-deploy` again to verify idempotence. Expect `changed=0`,
`unreachable=0` and `failed=0` on an immediate second run. The separate
`make deploy` command still targets only the school VM.

## Docker monitoring isolation

The home playbook installs `compose.home.yaml` as a Compose override
(Compose 2.24.4 or newer). Two internal bridges have no default route
and publish no ports. Debian allows these TCP connections and their replies.

| Bridge | Initiator | Destination |
| --- | --- | --- |
| hl-query (10.77.30.0/29) | Nginx workers (www-data) | Grafana 10.77.30.2:3000 |
| hl-query | Grafana 10.77.30.2 | Prometheus 10.77.30.3:9090 |
| hl-scrape (10.77.31.0/29) | Prometheus 10.77.31.2 | Node Exporter 10.77.31.3:9100 |

Docker requires `homelab-monitoring-filter.service` to run first. It filters
guest traffic in INPUT and OUTPUT and forwarded traffic in DOCKER-USER
for IPv4 and FORWARD for IPv6. Node Exporter uses private network, PID and
UTS namespaces with selected read-only mounts for guest metrics. Prometheus
scrapes `node-exporter:9100` and preserves the historical dashboard label
`instance="127.0.0.1:9100"`.

Once Docker and all three services are ready, run `make home-docker-check`.
It checks the rules, all three connections, 21 denied connections, the
absence of default routes and blocked external DNS forwarding. Run
`make home-https-check` to verify access through Nginx.

For an immediate repeat deployment, compare full container IDs, volume
creation times and mounts, the Grafana certificate fingerprint and the
IPv4 and IPv6 rules before and after. Ignore packet counters and timestamps
in the firewall dumps. Check certificate renewal separately when due.

## Private DNS

Run `make home-dns` on a running, filtered home guest. The first activation
checks access controls before publishing records, restarts the dedicated
libvirt network and home guest, then validates access. A repeat run on the
same profile only checks the configuration and traffic. No extra DNS daemon
or package is installed. Libvirt manages dnsmasq on 10.77.10.1.

| Name | IPv4 address |
| --- | --- |
| gateway.lab.home.arpa | 10.77.10.1 |
| debian.lab.home.arpa | 10.77.10.10 |
| grafana.lab.home.arpa | 10.77.10.10 |

Only the Debian guest is allowed to query this server at present. The Grafana
name points to the private HTTPS proxy. Adding a name opens no service ports.
The zone is local to dnsmasq. Unknown names return NXDOMAIN. Fedora keeps its
usual DNS servers and does not register this suffix with systemd-resolved.
QEMU session networking can relay requests through Fedora. Two firewalld
direct rules drop IPv4 packets to 10.77.10.1 port 53 over UDP and TCP unless
they arrive on virbr-lab, including requests originating on the host. The
hlab-dns policy then permits only the guest address. The direct interface is
deprecated. Preserve the loopback test when migrating those rules.

- `make home-check` compares active and saved XML, verifies active and permanent
  DNS guards, tests each record over both transports from Debian, checks a
  negative answer, and tests public DNS, HTTPS and blocked traffic.
- `make home-dns-test` repeats those checks and tests denial from the session
  guest if running. It uses Polkit for a temporary routed namespace on
  192.0.2.0/30, removed on exit. This simulates another network. Test separately
  from a physical LAN device during final validation.
- `make home-dns-off` returns to filtered egress with ordinary DNS forwarding.
  This restarts the home guest. Use `make home-isolate` for full isolation.

### LAN WireGuard test on Fedora

With the filtered home network and private HTTPS running, install
`wireguard-tools` on Fedora. Run `make home-wg-setup WG_PORT=41820`
to configure the LAN listener (default UDP 41820, allowed range 1025–65535).
This enables wg-quick@wg0 and home-wg-dns, reloads firewalld when its
managed zone or policies change and installs
nftables rules for enp5s0 on 192.168.1.0/24. Keep the server key under
/etc/wireguard. Reapply the setup if libvirt recreates its NAT chains.
The setup refuses an existing peer. No router changes are required.

Repeat the setup with the same port before enrolling any peer. Expect
`WireGuard unchanged` and unchanged systemd invocation IDs for wg-quick@wg0,
home-wg-dns and firewalld. Compare key and configuration hashes privately,
file timestamps, addresses and rules without packet counters. No service
should restart. The expected nftables rules are compiled in a temporary
network namespace. The check never prints private keys.

Run `make home-wg-check` with the updated Nginx allowlist. It adds a
temporary peer (10.77.20.2), moves its WireGuard interface into a network
namespace and keeps the UDP socket on Fedora. Packets reach Fedora's LAN
address locally. A second device is still needed to verify physical LAN
ingress. The check removes the peer and its key on exit.

The VPN DNS server at 10.77.20.1 serves the private records from
`vm/home_policy.py` without upstream forwarding. The libvirt resolver at
10.77.10.1 remains guest-only. The peer can ping the tunnel gateway and
reach Nginx at 10.77.10.10:443 with its original source address. The test
routes forbidden destinations into the tunnel to exercise the server rules.

## Private Grafana over HTTPS

On Fedora, run `make home-grafana` in a graphical session. Leave the terminal
open while using [Grafana](https://grafana.lab.home.arpa/). Closing that Firefox
instance removes its temporary profile and closes the tunnel. A normal browser
profile has neither the lab DNS route nor the private trust anchor.

Use the home VM's `admin` account. For initial access, run `make home-ssh` in
a private terminal and read `sudo cat /etc/homelab-monitoring/grafana-admin`
inside Debian. Keep this value out of Git, logs and chat. The checks expect
the stored credential to match the current Grafana password.

The launcher needs OpenSSH, curl, Firefox and the NSS `certutil` tool from
Fedora's `nss-tools` package. It also checks
`~/.local/share/HomelabV1-Home/bin/certutil` for a user-local copy.
An ephemeral loopback CONNECT proxy accepts only grafana.lab.home.arpa:443.
SSH forwards this destination through a private Unix socket. Debian resolves
the private name. Firefox verifies Nginx's certificate end to end using the
private CA in the temporary profile. The launcher leaves the host DNS,
system trust and ordinary Firefox profiles untouched.

Nginx listens on 10.77.10.10:443. Its address allowlist accepts guest-local
connections from the SSH forward. The host firewall still denies direct
connections to 443. Grafana listens on 10.77.30.2:3000 with anonymous
access disabled and secure session cookies. The home Compose override leaves
the school profile unchanged. HTTP still serves the two health routes.

### Keys, validation and renewal

- Fedora stores the CA key at `~/.local/share/HomelabV1-Home/pki/ca.key`
  with mode 0600. Protect its backup separately. The CA is limited to the
  lab DNS namespace and cannot sign subordinate CAs under its path constraint.
- The server key is created in Debian at `/etc/homelab-tls/grafana.key`,
  owned by root with mode 0600. Only its CSR travels to Fedora. The deployment
  archive receives the public `ca.crt` and `grafana.crt` files.
- Use `make home-deploy` for initial provisioning. After the first successful
  HTTPS deployment, run `make home-cert-install` as the Fedora user. This
  copies the renewal scripts into the private home state, installs and
  enables `homelab-cert.timer` and runs the service once. Repeat the install
  after changing the scripts. The user manager needs lingering to run while
  logged out. Check with `loginctl show-user "$USER" -p Linger`.
- The persistent timer checks every six hours with up to 15 minutes of
  jitter. `make home-cert-check` runs the same check immediately. The service
  uses the deployment lock, a pinned SSH host key and the guest identity.
  It never starts a stopped VM, creates a CA or copies either private key.
  A failed check is recorded in the user journal and retried at the next
  scheduled run. Inspect `journalctl --user -u homelab-cert.service -n 25`
  and `systemctl --user list-timers homelab-cert.timer`. Check the VM,
  network, clock and PKI before retrying. Renew the CA separately if it
  has fewer than 90 days left.
- The 90-day leaf renews within 21 days of expiry or on a guest key change.
  The guest verifies the candidate against the CA, hostname and its key.
  If Debian is slightly behind Fedora it waits up to 30 seconds for the
  validity window, then runs full verification. Larger offsets fail before
  replacement. Check both clocks with `timedatectl` if that happens.
  It replaces the leaf atomically, tests Nginx, reloads it and checks the
  actual TLS certificate and Grafana health. On activation failure it
  restores the previous file and attempts a reload. Fedora publishes the
  candidate only after the guest succeeds. An unchanged leaf still requires
  a successful TLS and health check.
- Run `python3 -B vm/test_home_cert.py` for offline tests with disposable
  keys. For an approved live drill only, run
  `python3 -B vm/home_cert_renew.py --force` and then `make home-cert-check`.
  Verify the new serial and expiry, unchanged CA and no second rotation.
- Run `make home-https-check` for TLS, login, dashboard, Grafana Live, logout,
  a headless Firefox login-page check and the network tests. These checks use
  the default Debian Nginx access log to confirm the Firefox request.

On 2 January 2027 the live rotation and the subsequent unchanged check
passed. The new leaf expires on 1 April 2027 at 23:01:10 UTC (2 April at
01:01:10 in Paris). The CA and server key stayed in place. The TLS chain,
login, dashboard, 12 queries, Grafana Live and logout passed. A transient
user timer also ran the installed checker with just HOME and PATH. Fedora
reported `Linger=yes` and the user manager started before the interactive
session. This test kept the active session open. After a later logout,
confirm an actual scheduled run with the user journal.

### Future VPN clients

Enroll a separate device before testing physical LAN access. Use its own
key, route 10.77.20.1/32 and 10.77.10.10/32, and send only lab.home.arpa
DNS queries to 10.77.20.1. Verify the public CA fingerprint out of band.
Check Grafana with the tunnel on and off. Internet access remains disabled.

## Restore drill on a clean host

Run `make restore-test` as a regular user with KVM and the lab VM tools.
It creates synthetic files and a closed SQLite database, archives them,
downloads and verifies the pinned Debian image and boots a disposable
QEMU guest. The guest uses restricted user networking with a temporary
SSH port on loopback. Its disk, identity and SSH key are independent of
the home and school guests.

The guest checks the archive SHA-256 before extraction and verifies every
path, file digest and permission mode. It checks SQLite integrity and returns
the stored row for comparison with the original. The drill also requires
rejection of a damaged archive and an existing destination. The temporary
directory is removed after shutdown. For the file checks alone, run
`python3 -B vm/restore_test.py --local`.

This drill covers synthetic data only. It leaves live volumes, credentials,
certificates and existing guests untouched. A production recovery procedure
still needs consistent service snapshots and separate retention.

## Monitoring backup and isolated recovery

Run from Fedora while the home guest is healthy. Each backup needs explicit
approval for a short Prometheus outage. Grafana stays up, but its queries
and metric collection can pause. Do not deploy or edit configurations during
the operation. Allow space for the TSDB copy under /var/tmp on Debian, and
for the private archive and temporary VM on Fedora.

```sh
make home-backup ALLOW_PROMETHEUS_STOP=yes
```

The backup uses the verified home SSH identity and takes the project lock.
It saves the exact Grafana and Prometheus executables, Grafana assets,
deployed Compose files, provisioning, panel JSON and Prometheus settings.
It uses the [SQLite online backup API](https://www.sqlite.org/backup.html)
and runs an integrity check on the Grafana copy. The current profile has
no external plugins. The command stops before the outage if plugins appear.

The Prometheus admin API stays disabled. After a clean container stop,
the command copies the [TSDB](https://prometheus.io/docs/prometheus/latest/storage/)
including persisted blocks, head chunks and WAL. It attempts to restart the
same container in a finally block before compression or transfer. It checks
container identities, volume paths and source health. If the machine fails
during the stop, check the home guest and start the existing Prometheus
container if needed. Never delete or recreate its volume.

Each completed directory under `~/.local/share/HomelabV1-Backups/`
contains `runtime.tar`, `data.tar.gz` and `checksums.json`. Keep the
directory private (0700, files 0600). The database can contain sensitive
information. These are local, unencrypted archives. Do not commit them.
The standalone admin password, CA and WireGuard keys are excluded. Copy
to protected independent storage separately for disaster recovery.
A future improvement is to encrypt backups, keep the recovery key separately
and test decryption on a clean host.
A failed run can leave a private `.prepare-*` directory. Only use completed
timestamped directories. Checksums detect corruption, not malicious changes.

Set `BACKUP` to the full directory printed by the successful backup.

```sh
make home-restore-test BACKUP="$BACKUP"
```

This verifies both archive hashes and restores into a fresh Debian VM with
restricted QEMU networking. It starts the saved binaries on loopback,
preserves the Prometheus service name locally and resets the Grafana admin
password only inside the disposable copy. It compares all saved file hashes,
SQLite integrity and dashboard UIDs before provisioning. It then checks
the running Prometheus configuration, Grafana datasource, panel definitions
and historical queries. Five metric families cover exporter health, CPU,
memory, root filesystem and network. Labels, timestamps and sample values
are compared at a fixed pre-backup instant over the preceding seven days
of available data. Run promptly, since normal retention applies on restart.
The command removes the VM on exit and never writes to the original volumes.
This validates application data recovery. Production cutover, TLS, firewall
and Docker redeployment remain separate operations.
