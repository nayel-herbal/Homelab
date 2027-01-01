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

The network and firewall configuration persist. The guest route and DNS
settings are applied at runtime by `make home-up` after the firewall checks.
Use that command again after a guest reboot. The guest starts manually after
a Fedora reboot. Run `make home-check` to repeat the checks without changing
the profile. Tests use a real HTTPS connection, DNS queries and temporary
listeners on both ends. The LAN test assumes a gateway at 192.168.1.254.
A timeout alone cannot establish which device dropped a packet.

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

Run `make home-deploy` with the filtered guest running. The command checks
the network, verifies the guest identity and runs the same Ansible playbook as
the session profile over SSH to 10.77.10.10. The Debian image uses HTTPS for
both APT mirrors. Keep outbound HTTP blocked. The playbook tests Nginx and
Grafana inside Debian. Fedora repeats the flow checks after provisioning.

Run `make home-deploy` again to verify idempotence. Expect `changed=0`,
`unreachable=0` and `failed=0` on an immediate second run. The separate
`make deploy` command still targets only the school VM.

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
name points to the future HTTPS proxy. Adding a name opens no service ports.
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

### Future WireGuard access

Keep the private DNS endpoint at 10.77.10.1. Route that address and the
private proxy through the tunnel. Configure split DNS on authorized clients
for `lab.home.arpa` only. Before enabling VPN DNS, update both the early drop
rules and the firewalld host policy to allow only the approved peer addresses
on wg0 for UDP/TCP 53. Keep the existing lab restrictions. Verify positive
answers through the tunnel and repeat the outside tests with it disconnected.
