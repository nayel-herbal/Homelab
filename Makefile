.DEFAULT_GOAL := help
.PHONY: help doctor up deploy check vpn-test ssh stop

help:
	@echo "make doctor    Check Fedora and test the VM hardware before boot"
	@echo "make up        Create or start the VM, deploy and test Nginx"
	@echo "make deploy    Apply the Ansible playbook again"
	@echo "make check     Verify Nginx from the host"
	@echo "make vpn-test  Exercise WireGuard inside the VM"
	@echo "make ssh       Open a guest shell"
	@echo "make stop      Request a clean guest shutdown"

doctor up deploy check vpn-test ssh stop:
	@python3 vm/lab.py $@
