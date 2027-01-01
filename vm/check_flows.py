"""Run inside Debian over SSH. No third-party dependencies."""
import concurrent.futures
import socket
import ssl
import struct
import sys

gateway = "10.77.10.1"
site = "deb.debian.org"
query = bytes.fromhex("78ab01000001000000000000") + b"\x03deb\x06debian\x03org\x00\x00\x01\x00\x01"


def dns(kind):
    with socket.socket(socket.AF_INET, kind) as s:
        s.settimeout(6)
        s.connect((gateway, 53))
        tcp = kind == socket.SOCK_STREAM
        s.sendall((struct.pack("!H", len(query)) if tcp else b"") + query)
        if tcp:
            size = int.from_bytes(s.recv(2, socket.MSG_WAITALL), "big")
            reply = s.recv(size, socket.MSG_WAITALL)
        else:
            reply = s.recv(4096)
        if reply[:2] != query[:2] or reply[3] & 15 or not int.from_bytes(reply[6:8], "big"):
            raise RuntimeError("Bad DNS response")


def blocked(target):
    host, port = target
    try:
        with socket.create_connection(target, timeout=3):
            raise RuntimeError(f"Unexpected access to {host}:{port}")
    except TimeoutError:
        print(f"PASS  dropped {host}:{port}")


def external_dns():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(3)
        s.connect(("1.1.1.1", 53))
        s.send(query)
        try:
            s.recv(4096)
        except TimeoutError:
            print("PASS  dropped external UDP DNS")
            return
        raise RuntimeError("Unexpected external DNS response")


def main():
    dns(socket.SOCK_DGRAM)
    dns(socket.SOCK_STREAM)
    print("PASS  gateway DNS UDP and TCP")
    address = socket.gethostbyname(site)
    with socket.create_connection((address, 443), timeout=10) as sock:
        with ssl.create_default_context().wrap_socket(sock, server_hostname=site) as tls:
            tls.sendall(b"HEAD /debian/ HTTP/1.1\r\nHost: deb.debian.org\r\nConnection: close\r\n\r\n")
            if not tls.recv(256).startswith(b"HTTP/1.1 200"):
                raise RuntimeError("HTTPS mirror check failed")
    print("PASS  Debian HTTPS")
    targets = [(gateway, int(sys.argv[1])), (gateway, 22), ("192.168.1.254", 443),
               ("192.168.122.1", 443), ("1.1.1.1", 53), (address, 80)]
    with concurrent.futures.ThreadPoolExecutor() as pool:
        udp = pool.submit(external_dns)
        list(pool.map(blocked, targets))
        udp.result()


if __name__ == "__main__":
    main()
