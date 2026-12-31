# HomelabV1

A Debian 13 server that can be rebuilt from a Fedora checkout. The first exercise is to deploy a small Nginx service, verify it from both sides of the VM boundary, then reproduce it on a second workstation. A separate WireGuard test runs two peers inside the guest.

```mermaid
flowchart TD
    host["Fedora · user session"]
    ssh["SSH · 127.0.0.1 port 2223"]
    http["HTTP · 127.0.0.1 port 8081"]
    setup["Debian · Ansible"]
    web["Nginx · /healthz"]
    host --> ssh
    host --> http
    ssh -->|"Guest port 22"| setup
    http -->|"Guest port 80"| web
    setup -->|"Configure and verify"| web
```

## Run on Fedora

Use an x86-64 workstation with access to `/dev/kvm` and the per-user libvirt connection `qemu:///session`. The host needs Python 3.11+, Make, OpenSSH, curl, tar, virsh, QEMU with user networking, qemu-img and an ISO writer. The guest uses 2 vCPUs, 2 GiB of RAM and a 20 GiB sparse disk. Allow several GiB of free space for the initial build.

Run the compatibility check from the checkout as your regular user.

```sh
make doctor
```

The check reports the host architecture, software versions, available memory and disk space. With the lab stopped, it checks the existing disk metadata and briefly creates a separate paused VM on `qemu:///session`. This uses blank temporary media and the same Q35 devices and loopback ports as the real VM. Libvirt removes the test VM when the connection closes. A `PASS` confirms that QEMU accepted the layout. SSH, package installation and HTTP require the real guest to boot.

After the check passes, start the lab. On first use the launcher downloads the pinned image and verifies its SHA-512 digest. On subsequent runs it reuses the local disk and regenerates the XML from the template.

```sh
make up
```

A successful run ends with `PASS  http://127.0.0.1:8081/healthz  HTTP 200  homelab-v1 ok`. The first boot needs HTTPS access to the Debian image host and guest access to Debian package mirrors. A failed provision can be retried with `make up`.

| Command | What it does |
| --- | --- |
| `make ssh` | Opens a key-authenticated shell as the guest administrator, `lab`. |
| `make deploy` | Applies the playbook to the running VM and checks HTTP. Repeat immediately to check for `changed=0`. |
| `make check` | Requires HTTP 200 and the exact expected body from the host. |
| `make vpn-test` | Checks a WireGuard handshake and ping between temporary network namespaces inside Debian. |
| `make stop` | Requests an orderly shutdown and waits for the VM to stop. |
| `make up` | Reuses the local disk or creates a new VM on a fresh machine. |

## How it works

- [VM definition](vm/domain.xml) uses QEMU user-mode networking. Both forwarded ports bind to the host loopback address. The guest can retrieve packages without a host bridge or a change to the campus router.
- [First boot](vm/user-data) uses cloud-init to create the guest account with a new lab-specific SSH key. Password login is disabled. The key grants administrative access inside this VM.
- [Provisioning](ansible/site.yml) runs Ansible inside Debian over the SSH session. Only the guest needs elevated privileges. The playbook validates Nginx, enables it at boot and checks the response locally.
- [WireGuard exercise](vm/vpn-test.sh) puts each peer in its own network namespace. A virtual Ethernet pair carries the UDP packets. The test removes its keys and namespaces on exit. Internet access to a home VPN is a separate milestone.

## Rebuild on a second computer

Commit changes to the files in this repository, then push them to GitHub. On the second workstation, clone the repository, enter its directory and run `make doctor` followed by `make up`. It generates a new disk, guest identity and SSH key for that machine.

The launcher keeps private state in `~/goinfre/HomelabV1-VM` when `~/goinfre` is available. Elsewhere it uses `~/.local/share/HomelabV1-VM`. The libvirt domain is temporary and disappears after shutdown. The local disk persists until the host removes the storage.

**What travels through Git** is the VM definition, cloud-init template, Ansible playbook, service configuration and tests. Put lasting configuration changes in these files. Manual guest edits, application data and private keys stay on the original machine. Back up any data separately before leaving temporary storage.

<details>
<summary>Git commands for the first transfer</summary>

Create an empty GitHub repository called `HomelabV1`. From the extracted project directory, set the account variable to your GitHub login. These commands assume that Git is configured and your workstation already has SSH access to GitHub.

```sh
github_account=nayel-herbal
git init -b main
git add .gitignore README.md Makefile vm/domain.xml vm/user-data vm/lab.py vm/vpn-test.sh ansible/site.yml ansible/nginx.site
git diff --cached --stat
git commit -m "Provision a Debian lab with Ansible and test HTTP and WireGuard"
git remote add origin "git@github.com:$github_account/HomelabV1.git"
git push -u origin main
```

On the home workstation with GitHub access configured, use a fresh checkout.

```sh
git clone git@github.com:nayel-herbal/Homelab.git HomelabV1
cd HomelabV1
make doctor
make up
make vpn-test
```

For later changes, edit the tracked files, review `git diff`, commit and push. At home run `git pull --ff-only` and `make up` to apply the service configuration. The VM seed only runs on first boot.

</details>

## Checks and troubleshooting

- **No ISO writer on the host.** The launcher detects `genisoimage`, `xorrisofs`, `mkisofs` and `pycdlib-genisoimage`. A no-sudo fallback is available in a local Python environment.

  ```sh
  python3 -m venv .venv
  .venv/bin/python -m pip install pycdlib
  source .venv/bin/activate
  make doctor
  ```

- **Host port occupied.** Check `ss -ltn` for 2223 and 8081. The VM uses a separate domain and port from an SSH service on 2222.
- **PCI conflict at startup.** The QEMU network card uses slot `0x10` on `pcie.0`, leaving slot 1 available for VGA. After updating the checkout, run `make doctor` to validate the template before retrying. The launcher regenerates the file in the VM storage directory during startup.
- **Boot or SSH delay.** Use `virsh -c qemu:///session list` and `virsh -c qemu:///session console homelab-v1`. Leave the console with Ctrl+] and rerun `make up` when the VM is ready.
- **Service failure.** Inside `make ssh`, check `sudo nginx -t`, `systemctl status nginx` and `sudo journalctl -u nginx -n 30`. To practise recovery, stop Nginx from the guest, run `make check` from Fedora and confirm it fails. Run `make deploy` to restore service.
- **Reboot check.** Run `sudo systemctl reboot` inside the guest. After startup, run `make check` before redeploying to verify automatic startup.

## Test record

The initial test used Debian 13 under QEMU software emulation with one vCPU, a verified local copy of the Debian packages, and the same disk image, cloud-init seed template and port forwards used here. The configured Fedora target uses two vCPUs and KVM. Its libvirt XML passed schema validation. The school workstation and home network still need on-site checks.

| Test | Observed result |
| --- | --- |
| First Ansible run | 9 tasks OK, 4 changed, 0 failed |
| Nginx health check | HTTP 200 inside the guest and through host port 8081 |
| WireGuard between namespaces | Handshake established, 3 of 3 pings returned |
| Git transfer through a local remote | All nine tracked files matched the fresh clone |

## Home network milestone

Reproduce the local checks first. The next design step is a private libvirt network and a WireGuard gateway on the home Fedora host. Verify access from a second device on an external network, including the disconnected case and separate permissions for HTTPS and SSH. Record those results after testing. The future `ft_transcendence` password manager is a separate application milestone.

## Technical references

[Debian image checksums](https://cloud.debian.org/images/cloud/trixie/20261217-2695/SHA512SUMS) · [cloud-init NoCloud](https://docs.cloud-init.io/en/latest/reference/datasources/nocloud.html) · [libvirt domain format](https://libvirt.org/formatdomain.html) · [QEMU networking](https://www.qemu.org/docs/master/system/invocation.html) · [WireGuard network namespaces](https://www.wireguard.com/netns/)
