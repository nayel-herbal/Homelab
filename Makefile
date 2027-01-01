.DEFAULT_GOAL := help
.PHONY: help doctor up deploy check vpn-test ssh grafana stop

help:
	@echo "make doctor    Check Fedora and test the VM hardware before boot"
	@echo "make up        Create or start the VM, deploy and test Nginx"
	@echo "make deploy    Apply the Ansible playbook again"
	@echo "make check     Verify Nginx from the host"
	@echo "make vpn-test  Exercise WireGuard inside the VM"
	@echo "make ssh       Open a guest shell"
	@echo "make grafana   Open a guest shell with Grafana on 127.0.0.1:3001"
	@echo "make stop      Request a clean guest shutdown"
	@echo "make home-plan Validate the separate Fedora system profile (no changes)"
	@echo "make home-dns      Configure and test lab.home.arpa"
	@echo "make home-dns-test Check DNS from the lab, session guest and a temporary network"
	@echo "make home-dns-off  Remove the private zone and keep filtered egress"
	@echo "make home-ssh      Open the home guest shell"
	@echo "make home-https-check Verify TLS, Grafana login and network isolation"
	@echo "make home-cert-install Install the Fedora user timer and check HTTPS"
	@echo "make home-cert-check   Run scheduled certificate maintenance now"
	@echo "make home-docker-check Verify monitoring isolation and service connections"
	@echo "make home-grafana  Open private Grafana in a dedicated Firefox profile"
	@echo "make home-deploy   Test filtering, deploy Ansible in the home VM and retest"
	@echo "make home-filter   Enable filtered egress and test the home guest"
	@echo "make home-isolate  Restore the isolated home network"
	@echo "make home-check    Verify the selected home network profile"
	@echo "make home-boot-install Enable filtered home guest startup at next boot"
	@echo "make home-boot-check   Verify boot network prerequisites"
	@echo "make home-boot-report Capture initial boot evidence without activating libvirt"
	@echo "make home-boot-remove  Disable home startup without stopping services"
	@echo "make home-wg-setup Configure Fedora WireGuard on the LAN (WG_PORT=41820)"
	@echo "make home-wg-check Test the Fedora tunnel with a temporary local client"
	@echo "make restore-test   Restore test data to a disposable, isolated Debian VM"
	@echo "make home-backup    Back up Grafana and Prometheus (requires ALLOW_PROMETHEUS_STOP=yes)"
	@echo "make home-restore-test BACKUP=...  Verify a private backup in an isolated VM"

doctor up deploy check vpn-test ssh grafana stop:
	@python3 vm/lab.py $@

# Explicit Fedora home profile. Keep the default targets unprivileged.
.PHONY: home-plan home-network home-up home-check home-stop home-filter home-isolate home-deploy home-dns home-dns-off home-dns-test home-grafana home-https-check home-ssh home-docker-check
home-plan home-network home-up home-check home-stop home-filter home-isolate home-deploy home-dns home-dns-off home-dns-test home-grafana home-https-check home-ssh home-docker-check:
	@python3 vm/home.py $(@:home-%=%)

WG_PORT ?= 41820
.PHONY: home-wg-setup home-wg-check
home-wg-setup:
	@pkexec /usr/bin/bash "$(CURDIR)/vm/home-wg-setup.sh" "$(WG_PORT)"

home-wg-check:
	@pkexec /usr/bin/bash "$(CURDIR)/vm/home-wg-check.sh" "$(HOME)/.local/share/HomelabV1-Home/pki/ca.crt"

.PHONY: restore-test
restore-test:
	@python3 -B vm/restore_test.py

.PHONY: home-backup home-restore-test
home-backup:
	@test "$(ALLOW_PROMETHEUS_STOP)" = yes || { echo "Prometheus stop not authorized."; exit 1; }
	@python3 -B vm/monitoring_backup.py backup --allow-prometheus-stop

home-restore-test:
	@test -n "$(BACKUP)" || { echo "Specify BACKUP=/absolute/path/to/backup"; exit 1; }
	@python3 -B vm/monitoring_backup.py restore "$(BACKUP)"

.PHONY: home-cert-install home-cert-check
home-cert-install:
	@sh vm/home-cert-install.sh

home-cert-check:
	@systemctl --user start homelab-cert.service

.PHONY: home-boot-install home-boot-check home-boot-remove
home-boot-install:
	@cmp "$(HOME)/.local/share/HomelabV1-Home/installed" "$(HOME)/.local/share/HomelabV1-Home/instance-id"
	@pkexec /usr/bin/python3 -IB "$(CURDIR)/vm/boot/install.py" install "$$(cat "$(HOME)/.local/share/HomelabV1-Home/installed")"

home-boot-check:
	@pkexec /usr/bin/python3 -IB /etc/homelab-boot/guard.py check

home-boot-remove:
	@pkexec /usr/bin/python3 -IB "$(CURDIR)/vm/boot/install.py" remove

.PHONY: home-boot-report
home-boot-report:
	@bash vm/boot/report.sh
