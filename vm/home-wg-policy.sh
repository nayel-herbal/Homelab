#!/usr/bin/bash
# Render the desired zone and policies without changing firewalld.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin
cd "$1"
mkdir zones policies
cat > zones/hlwg.xml <<'XML'
<!-- Homelab WireGuard -->
<zone target="DROP">
  <interface name="wg0"/>
  <rule family="ipv4"><source address="10.77.20.2"/><destination address="10.77.20.1"/><icmp-type name="echo-request"/><accept/></rule>
  <rule family="ipv4"><source address="10.77.20.2"/><destination address="10.77.20.1"/><service name="dns"/><accept/></rule>
</zone>
XML
cat > policies/hlwg-web.xml <<'XML'
<!-- Homelab WireGuard -->
<policy priority="-21000" target="DROP">
  <ingress-zone name="hlwg"/>
  <egress-zone name="hlab"/>
  <rule family="ipv4"><source address="10.77.20.2"/><destination address="10.77.10.10"/><port protocol="tcp" port="443"/><accept/></rule>
</policy>
XML
cat > policies/hlwg-in.xml <<'XML'
<!-- Homelab WireGuard -->
<policy priority="-20999" target="DROP">
  <ingress-zone name="hlwg"/>
  <egress-zone name="ANY"/>
</policy>
XML
