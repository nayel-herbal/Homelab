"""Small DNS probes for the host, Debian and an untrusted network namespace."""
import concurrent.futures
import secrets
import socket
import struct
import sys


def query(server, name, tcp, deny=False):
    transaction = secrets.token_bytes(2)
    labels = b"".join(bytes([len(label)]) + label.encode("ascii") for label in name.split("."))
    packet = transaction + struct.pack("!5H", 256, 1, 0, 0, 0) + labels + b"\0\0\1\0\1"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as sock:
        sock.settimeout(2)
        try:
            sock.connect((server, 53))
            if tcp:
                if deny:
                    raise RuntimeError(f"TCP connection to {server}:53 succeeded")
                sock.sendall(struct.pack("!H", len(packet)) + packet)
                size = int.from_bytes(sock.recv(2, socket.MSG_WAITALL), "big")
                reply = sock.recv(size, socket.MSG_WAITALL)
            else:
                sock.send(packet)
                reply = sock.recv(4096)
        except TimeoutError:
            if deny:
                return
            raise
        if deny:
            raise RuntimeError(f"Unexpected DNS reply from {server}")
        if reply[:2] != transaction or len(reply) < 12 or not reply[2] & 128:
            raise RuntimeError("Invalid DNS response")
        return reply


def probe(mode, server, domain, *records):
    if mode == "deny":
        with concurrent.futures.ThreadPoolExecutor() as pool:
            list(pool.map(lambda tcp: query(server, "gateway." + domain, tcp, True), (False, True)))
        print("PASS  DNS UDP/TCP denied from outside the lab")
        return
    for pair in records:
        label, address = pair.split("=")
        name = f"{label}.{domain}"
        if socket.gethostbyname(name) != address:
            raise RuntimeError(f"Unexpected resolution of {name}")
        for tcp in (False, True):
            reply = query(server, name, tcp)
            if (reply[3] & 15 or reply[6:8] != b"\0\1"
                    or reply[-6:] != b"\0\4" + socket.inet_aton(address)):
                raise RuntimeError(f"Invalid A record for {name}")
        print(f"PASS  {name} -> {address} (UDP/TCP)")
    if query(server, f"unknown-{secrets.token_hex(4)}.{domain}", False)[3] & 15 != 3:
        raise RuntimeError("Expected NXDOMAIN for an unknown private name")
    print("PASS  unknown private name returns NXDOMAIN")


if __name__ == "__main__":
    probe(*sys.argv[1:])
