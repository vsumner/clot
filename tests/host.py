"""Check the packaged Mac observer against independent hashes and exact wire bytes."""

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile


def qualify(binary, folder, *, serial=False):
    host = binary.resolve(strict=True).parents[1] / "share/clot/host"
    inputs = [b'{"name":"probe"}\n', b"lock\n" + bytes(65536), b"{}\n"]
    files = [folder / f"input {i}" for i in range(3)]
    for path, value in zip(files, inputs):
        path.write_bytes(value)
    names = [folder / f"archive {i}" for i in range(9)]
    hashes = {}
    for i, n in enumerate([0, 1, 65535, 65536, 65537, 262143, 262144, 262145, 1048576]):
        data = bytes([i]) * n
        names[i].write_bytes(data)
        hashes[names[i]] = hashlib.sha512(data).hexdigest().encode() + b"\n"
    key = hashlib.sha256(b"observer-fixture\0npm\0" + b"".join(hashlib.sha256(v).digest() for v in inputs))
    prefix = b"".join(str(len(v)).encode() + b":" + v for v in inputs)
    prefix += b"".join(hashlib.sha256(v).hexdigest().encode() + b"\n" for v in inputs)
    prefix += key.hexdigest().encode() + b"\n"

    def observe(chosen, bad=None):
        args = [host, "observe", "", "observer-fixture", "npm", *files, *chosen]
        p = subprocess.run(args, capture_output=True, cwd=folder, timeout=12)
        if bad is None:
            assert p.returncode == 0 and not p.stderr, p.stderr[-300:]
        else:
            assert p.returncode == 2 and b"expected plain frozen inputs and regular archives" in p.stderr
        assert p.stdout == prefix + b"".join(hashes[path] for path in chosen[:bad])

    for count in (0, 1, 2, 3, 4, 17, 128):
        selected = [names[i] for i in (7, 0, 5, 2, 1, 4, 3, 8, 6)] * 15
        for shift in (0, 1, 4, 7):
            observe(selected[shift:shift + count])
    observe([names[3]] * 4 + [names[8], names[0], names[4]])
    observe([names[5], names[1], names[6], names[4]])
    missing, dangling, alias, fifo = [folder / s for s in ("missing", "dangling", "alias", "pipe")]
    dangling.symlink_to(missing)
    alias.symlink_to(names[6])
    os.mkfifo(fifo, 0o600)
    for path in (missing, dangling, alias, fifo, folder):
        for index in (0, 1, 9, 16):
            selected = [names[8]] + names[:8] * 2
            selected[index] = path
            observe(selected, index)
    observe([names[8], names[0], alias, names[3], missing], 2)
    if not serial:
        p = subprocess.run([host, "observe", "", "observer-fixture", "npm", *files, *([names[1]] * 129)],
                           capture_output=True, cwd=folder, timeout=12)
        assert p.returncode == 2 and b"too many archives" in p.stderr and p.stdout == prefix
        print("refused 129 archive arguments before reading any archives")
    print("matched independent SHA-256 and SHA-512 at 0–128 files in input order, 21 failure cases passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", action="store_true", help="old observer predates the host limit")
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("run without -O")
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1], prefix="observer-test-") as root:
        qualify(args.binary, Path(root), serial=args.serial)
