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
