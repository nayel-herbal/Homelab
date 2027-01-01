"""Round-trip synthetic data through a verified archive onto a clean guest."""
import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import socket
import sys
import subprocess
import tarfile
import tempfile



def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest(root):
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError(f"Unsupported file: {path}")
        result[str(path.relative_to(root))] = [
            path.stat().st_mode & 0o777, sha(path) if path.is_file() else None]
    return result


def create_fixture(root):
    root.mkdir()
    (root / "empty").mkdir()
    (root / "nested").mkdir()
    (root / "nested/binary data").write_bytes(os.urandom(65536))
    (root / "notes.txt").write_text("Homelab — restauration\n")
    (root / "notes.txt").chmod(0o640)
    token = secrets.token_hex(16)
    db = sqlite3.connect(root / "test.sqlite")
    try:
        db.execute("CREATE TABLE sample(value TEXT)")
        db.execute("INSERT INTO sample VALUES (?)", (token,))
        db.commit()
    finally:
        db.close()
    return token


def backup(root, output):
    expected = manifest(root)
    with tarfile.open(output, "x:gz") as archive:
        for name in expected:
            archive.add(root / name, arcname=name, recursive=False)
    return dict(files=expected, sha256=sha(output))


def restore(data, meta, target):
    if hashlib.sha256(data).hexdigest() != meta["sha256"]:
        raise ValueError("Archive checksum mismatch")
    target.mkdir(mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            if not (member.isfile() or member.isdir()) or member.name not in meta["files"]:
                raise ValueError("Unexpected archive member")
            archive.extract(member, target, filter="data")
            (target / member.name).chmod(meta["files"][member.name][0])
    if manifest(target) != meta["files"]:
        raise ValueError("Restored file list, contents or permissions differ")
    db = sqlite3.connect((target / "test.sqlite").as_uri() + "?mode=ro", uri=True)
    try:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        return db.execute("SELECT value FROM sample").fetchall()
    finally:
        db.close()


def verify(data, meta, target):
    try:
        restore(data[:-1] + bytes([data[-1] ^ 1]), meta, target)
    except ValueError as exc:
        if str(exc) != "Archive checksum mismatch" or target.exists():
            raise
    else:
        raise RuntimeError("Damaged archive accepted")
    rows = restore(data, meta, target)
    try:
        restore(data, meta, target)
    except FileExistsError:
        pass
    else:
        raise RuntimeError("Existing destination overwritten")
    return rows


def exercise(folder, local):
    source = folder / "source"
    token = create_fixture(source)
    archive = folder / "fixture.tar.gz"
    meta = backup(source, archive)
    data = archive.read_bytes()
    if local:
        rows = verify(data, meta, folder / "restored")
    else:
        rows = guest_restore(folder, meta, data)
    if [list(row) for row in rows] != [[token]]:
        raise RuntimeError("SQLite query result differs from the original")
    print("PASS archive integrity, files, modes, SQLite, corruption and overwrite refusal")


def guest_restore(folder, meta, data):
    with isolated_guest(folder) as ssh:
        subprocess.run(ssh + ["umask 077; set -C; cat > restore_test.py"],
                       input=Path(__file__).read_bytes(), check=True, timeout=15)
        result = subprocess.check_output(ssh + ["python3 -I restore_test.py --receive"],
                                         input=json.dumps(meta).encode() + b"\n" + data,
                                         timeout=30)
        return json.loads(result)


@contextmanager
def isolated_guest(folder):
    import lab

    disk = folder / "debian.qcow2"
    lab.create_disk(disk)
    identity = lab.prepare_seed(folder, "homelab-restore")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [
        "qemu-system-x86_64", "-name", "homelab-restore", "-enable-kvm",
        "-m", "2048", "-smp", "2", "-display", "none", "-monitor", "none",
        "-serial", f"file:{folder}/serial.log",
        "-drive", f"file={disk},format=qcow2,if=virtio",
        "-drive", f"file={folder}/seed.iso,format=raw,media=cdrom,readonly=on",
        "-nic", f"user,model=virtio-net-pci,restrict=on,hostfwd=tcp:127.0.0.1:{port}-:22",
    ]
    ssh = lab.ssh_command(port=port, state=folder)
    guest = subprocess.Popen(command)
    try:
        lab.wait_for_ssh(ssh, identity)
        subprocess.run(ssh + ["cloud-init status --wait"], check=True, timeout=90)
        yield ssh
        subprocess.run(ssh + ["sudo systemctl poweroff"], check=True, timeout=15)
        guest.wait(timeout=45)
        if guest.returncode:
            raise RuntimeError("Unexpected QEMU exit")
    finally:
        if guest.poll() is None:
            guest.terminate()
            guest.wait(timeout=15)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--local", action="store_true", help="Run without a VM")
    modes.add_argument("--receive", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.receive:
        metadata = json.loads(sys.stdin.buffer.readline())
        print(json.dumps(verify(sys.stdin.buffer.read(), metadata, Path.home() / "restored")))
    else:
        with tempfile.TemporaryDirectory(prefix="homelab-restore-") as work:
            exercise(Path(work), args.local)
