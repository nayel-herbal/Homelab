"""Issue a home-only Grafana certificate. The two private keys never travel."""
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

HOST = "grafana.lab.home.arpa"
URL = f"https://{HOST}/"
RENEW = 21 * 86400
EXTENSIONS = f"""basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:{HOST}
"""
CSR = f"""sudo sh -eu -c '
umask 077
install -d -m 0700 /etc/homelab-tls
cd /etc/homelab-tls
if [ ! -e grafana.key ]; then
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out grafana.key
fi
chmod 0600 grafana.key
openssl req -new -key grafana.key -subj /CN={HOST}
'"""


def openssl(*args, data=None):
    return subprocess.check_output(["openssl", *args], input=data)


def issue(state, ssh, *, activate=None, force=False):
    pki = state / "pki"
    if activate is None:
        pki.mkdir(mode=0o700, exist_ok=True)
    if pki.is_symlink() or pki.stat().st_uid != os.getuid() or pki.stat().st_mode & 0o077:
        raise SystemExit("Expected private PKI directory (0700)")
    key, ca, leaf = (pki / n for n in ("ca.key", "ca.crt", "grafana.crt"))
    with tempfile.TemporaryDirectory(dir=pki) as work:
        tmp = Path(work)
        if activate is None and not key.exists() and not ca.exists() and not leaf.exists():
            openssl("req", "-new", "-x509", "-nodes", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-days", "3650",
                    "-subj", "/CN=Homelab Private CA", "-keyout", tmp / key.name,
                    "-out", tmp / ca.name, "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                    "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                    "-addext", "nameConstraints=critical,permitted;DNS:lab.home.arpa")
            (tmp / key.name).chmod(0o600)
            (tmp / key.name).replace(key)
            (tmp / ca.name).replace(ca)
        if not ca.is_file() or not key.is_file() or key.is_symlink() or key.stat().st_mode & 0o077:
            raise SystemExit("Restore the private CA files before deploying")
        if openssl("pkey", "-in", key, "-pubout") != openssl("x509", "-in", ca, "-pubkey", "-noout"):
            raise SystemExit("CA key mismatch")
        openssl("x509", "-in", ca, "-checkend", str(90 * 86400), "-noout")
        request = CSR
        if activate is not None:
            request = f"sudo -n openssl req -new -key /etc/homelab-tls/grafana.key -subj /CN={HOST}"
        csr = subprocess.check_output(ssh + [request], timeout=30)
        # OpenSSL 3.5 can write the verification status to stdout.
        openssl("req", "-noout", "-verify", data=csr)
        public = openssl("req", "-noout", "-pubkey", data=csr)
        verify = ("verify", "-CAfile", ca, "-purpose", "sslserver", "-verify_hostname", HOST)
        if not force and leaf.exists() and openssl("x509", "-in", leaf, "-noout", "-pubkey") == public:
            try:
                openssl(*verify, leaf)
                openssl("x509", "-in", leaf, "-noout", "-checkend", str(RENEW))
            except subprocess.CalledProcessError:
                pass
            else:
                if activate is not None:
                    activate(leaf)
                return pki
        extensions = tmp / "extensions"
        extensions.write_text(EXTENSIONS)
        new = tmp / leaf.name
        openssl("x509", "-req", "-CA", ca, "-CAkey", key, "-set_serial",
                str(secrets.randbits(159) or 1), "-days", "90", "-sha256",
                "-subj", f"/CN={HOST}", "-extfile", extensions, "-out", new, data=csr)
        openssl(*verify, new)
        if activate is not None:
            activate(new)
        new.replace(leaf)
    return pki
