# HomelabV1

HomelabV1 builds a Debian 13 VM from a regular Fedora user account. Cloud-init sets up SSH access. Ansible configures Nginx and Docker, then starts Node Exporter and Prometheus through Docker Compose. A separate WireGuard test connects two isolated network namespaces inside Debian.

## Verified on Fedora 44 · 31 December 2026

The lab ran on an x86-64 workstation with KVM, QEMU 10.2.2 and libvirt 12.0.0 using `qemu:///session`. The Debian guest used 2 vCPUs, 2 GiB of RAM and a 20 GiB sparse disk.

### Node Exporter 1.13.1

The first deployment added Node Exporter to the running VM. Repeating the same playbook immediately confirmed that Ansible could leave the working service in place.

| Test | Observed result |
| --- | --- |
| First `make deploy` with Node Exporter | `ok=17 changed=4 unreachable=0 failed=0` |
| Immediate repeat | `ok=17 changed=0 unreachable=0 failed=0` |
| Guest metrics | Both runs matched `homelab-v1`, 2 CPUs, 1.93 GiB of RAM and 19.49 GiB of root filesystem capacity. Both RX and TX counters were present for `enp0s16`. |
| Listener in Debian | The only listener on TCP port 9100 was `127.0.0.1:9100`. |
| Nginx from Fedora | Deployment and `make check` returned HTTP 200 with `homelab-v1 ok` from `/healthz`. |
| `make vpn-test` | WireGuard completed a handshake inside Debian. All three pings returned with 0% packet loss. |

The [verification script](ansible/check_metrics.py) queried the exporter directly from Debian. After 13 minutes, a single Compose snapshot showed 7.445 MiB of memory in use by Node Exporter. The VM had 1.6 GiB of memory available, 18 GiB of disk space free and no swap.

### Prometheus deployment

Prometheus 3.13.7 runs alongside Node Exporter through Docker Compose.
Both container images are pinned by digest.

| Verification | Observed result |
| --- | --- |
| Ansible redeployment | 21 tasks, 0 changes, 0 failures |
| Prometheus API | `127.0.0.1:9090` |
| Node Exporter target | `127.0.0.1:9100`, `up=1` |
| Scrape interval | 30 seconds |
| Collected metrics | CPU, memory, root filesystem and network RX/TX |
| Persistent storage | Named Docker volume mounted at `/prometheus` |
| Restart test | All four historical samples retained with identical timestamps |

### Resource consumption

Measurements taken six minutes after startup with both monitoring
services running inside the Debian VM.

| Resource | Observed value |
| --- | ---: |
| Prometheus memory | 104.1 MiB |
| Node Exporter memory | 26.04 MiB |
| Prometheus CPU | 0.14% |
| Available guest memory | 1.5 GiB |
| Available disk space | 17 GiB |

These measurements represent a single snapshot under light load.

### Data persistence

A PromQL query retrieved two minutes of historical memory measurements
at a fixed evaluation timestamp. After restarting the Prometheus
container, repeating the same query returned identical values and
timestamps. Persistence across container recreation and backup
restoration remains to be tested.

### Original Nginx deployment

| Check | Observed result |
| --- | --- |
| `make doctor` | Q35 hardware, storage and both loopback ports passed |
| `make up` | SSH connected and Ansible reported 9 tasks OK, 4 changed, 0 failed |
| `make deploy` | The second run reported 8 tasks OK, 0 changed, 0 failed |
| Nginx health check | HTTP 200 with `homelab-v1 ok` inside Debian and through Fedora port 8081 |
| `make vpn-test` | WireGuard handshake succeeded and all 3 pings returned with 0% packet loss |

On the second run, the Nginx configuration already matched the playbook, so Ansible skipped the reload handler. That accounts for the difference in task counts.

### Docker installation before monitoring

After adding Docker to the running VM, the first `make deploy` reported
`ok=11 changed=1 failed=0`.
The repeat reported `ok=11 changed=0 failed=0`. Nginx returned HTTP 200 and
the WireGuard handshake and all three pings succeeded.

Debian reported Docker Engine 26.1.5+dfsg1 and Compose 2.26.1-4. With zero
containers, the guest had 1.6 GiB of memory available, 18 GiB of free disk
space and no swap. Docker and containerd accounted for 42.2 MiB together.
The one-shot image test printed Node Exporter 1.13.1 for linux/amd64.

## Architecture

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
    setup -->|"Docker Compose"| exporter["Node Exporter · Debian loopback 9100"]
    setup -->|"Docker Compose"| prom["Prometheus · Debian loopback 9090"]
    prom -->|"GET /metrics every 30s"| exporter
    prom -->|"Time series"| data["Docker volume · prometheus-data"]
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

## Debian guest metrics

On Fedora, run `make deploy` on a running VM, or `make up` for a fresh VM.
Debian needs access to Quay on the first image pull. Ansible installs the
[Compose file](ansible/compose.yaml), [Prometheus configuration](ansible/prometheus/prometheus.yml)
and both checks under `/opt/homelab-monitoring`. It validates changes with
`docker compose config` and the pinned image's `promtool check config` before
installing each configuration file.

Docker runs inside Debian. Node Exporter shares the guest's network, PID and
UTS namespaces and reads the guest filesystem through a read-only mount at
`/host`. It runs as a non-root user with all capabilities dropped. Only the
CPU, memory, filesystem, network and host identity collectors are enabled.
Node Exporter listens on Debian's `127.0.0.1:9100`. Prometheus shares the
guest network so it can scrape that address every 30 seconds. Its own API
listens on `127.0.0.1:9090` in Debian. Neither port is forwarded to Fedora.

Prometheus watches the read-only configuration directory for changes. It
writes time series to the `prometheus-data` volume in the VM. The volume
survives container replacement. Retention uses the first threshold reached,
7 days or 1 GiB. Allow extra space for recent data and the write-ahead log.
Back up the data separately if you need it after rebuilding the VM.

The playbook checks the listener, hostname, CPU IDs, memory total, root
filesystem capacity and both traffic counters for the default IPv4 interface.
Look for `PASS  homelab-v1`. The [Prometheus check](ansible/check_prometheus.py)
then checks readiness, the active target and recent samples through PromQL.
Ansible retries while waiting for the first scrape. Look for `node-exporter UP`
and `up=1`. To repeat both checks, run `make ssh` on Fedora and then run
these commands inside Debian.

```sh
cd /opt/homelab-monitoring
sudo docker compose ps
python3 check_metrics.py
python3 check_prometheus.py
sudo docker compose stats --no-stream
free -h
df -h /
```

If the first check fails, inspect `sudo docker compose logs --tail 40 node-exporter`.
If only the second fails, inspect `sudo docker compose logs --tail 40 prometheus`
and the target address in `prometheus/prometheus.yml`. Edit the tracked files
in the Fedora checkout and redeploy. Repeat `make deploy` to check for
`changed=0`, then run `make check` and `make vpn-test` on Fedora.

## Rebuild on a second computer

Commit changes to the files in this repository, then push them to GitHub. On the second workstation, clone the repository, enter its directory and run `make doctor` followed by `make up`. It generates a new disk, guest identity and SSH key for that machine.

The launcher keeps private state in `~/goinfre/HomelabV1-VM` when `~/goinfre` is available. Elsewhere it uses `~/.local/share/HomelabV1-VM`. The libvirt domain is temporary and disappears after shutdown. The local disk persists until the host removes the storage.

**What travels through Git** is the VM definition, cloud-init template, Ansible playbook, service configuration and tests. Put lasting configuration changes in these files. Manual guest edits, application data and private keys stay on the original machine. Back up any data separately before leaving temporary storage.

To reproduce the lab from a public checkout, run the following commands on a second Fedora host.

```sh
git clone https://github.com/nayel-herbal/Homelab.git HomelabV1
cd HomelabV1
make doctor
make up
make deploy
make vpn-test
```

For later changes, run `git pull --ff-only` and `make up` to apply the service configuration. The VM seed only runs on first boot.

## Checks and troubleshooting

- **No ISO writer on the host.** The launcher detects `genisoimage`, `xorrisofs`, `mkisofs` and `pycdlib-genisoimage`. A no-sudo fallback is available in a local Python environment.

  ```sh
  python3 -m venv .venv
  .venv/bin/python -m pip install pycdlib
  source .venv/bin/activate
  make doctor
  ```

- **Host port occupied.** Check `ss -ltn` for 2223 and 8081. The VM uses a separate domain and port from an SSH service on 2222.
- **Boot or SSH delay.** Use `virsh -c qemu:///session list` and `virsh -c qemu:///session console homelab-v1`. Leave the console with Ctrl+] and rerun `make up` when the VM is ready.
- **Service failure.** Inside `make ssh`, check `sudo nginx -t`, `systemctl status nginx` and `sudo journalctl -u nginx -n 30`. To practise recovery, stop Nginx from the guest, run `make check` from Fedora and confirm it fails. Run `make deploy` to restore service.
- **Reboot check.** Run `sudo systemctl reboot` inside the guest. After startup, run `make check` before redeploying to verify automatic startup.

## Debugging the first boot

QEMU initially refused to start because the network card occupied PCI slot 1, which libvirt had assigned to VGA. Inspecting the generated QEMU arguments with `virsh domxml-to-native` showed that the network card had no explicit address. Assigning it to slot `0x10` resolved the collision. The compatibility check now creates a temporary paused domain so it can catch the same issue before downloading the guest image.

## Next milestone at home

The current WireGuard test runs entirely inside the Debian guest. The next milestone is a private libvirt network with a WireGuard gateway on the home Fedora host. A second device on an external network will test access with the tunnel connected and disconnected, followed by separate permission checks for HTTPS and SSH. The planned `ft_transcendence` password manager will be a later application deployment.

## Technical references

[Debian image checksums](https://cloud.debian.org/images/cloud/trixie/20261217-2695/SHA512SUMS) · [cloud-init NoCloud](https://docs.cloud-init.io/en/latest/reference/datasources/nocloud.html) · [libvirt domain format](https://libvirt.org/formatdomain.html) · [QEMU networking](https://www.qemu.org/docs/master/system/invocation.html) · [WireGuard network namespaces](https://www.wireguard.com/netns/)
