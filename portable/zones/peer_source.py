"""Verify and copy the two files of a synthetic direct peer consumer."""
import base64
import gzip
from hashlib import sha512
from io import BytesIO
import json
import os
from pathlib import Path
import tarfile


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate key in peer reader manifest")
    return obj


def extract(source, declaration, archive):
    with archive.open("rb") as raw:
        data = raw.read(1048577)
    integrity = "sha512-" + base64.b64encode(sha512(data).digest()).decode()
    require(len(data) <= 1048576 and integrity == source["integrity"], "peer archive integrity mismatch")
    with gzip.GzipFile(fileobj=BytesIO(data)) as gz:
        payload = gz.read(262145)
    require(len(payload) <= 262144, "oversized peer reader")
    files = {}
    with tarfile.open(fileobj=BytesIO(payload), mode="r:") as tar:
        for item in tar:
            require(item.name in ("package/package.json", "package/index.js") and item.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    and item.sparse is None and not item.mode & 0o111 and 0 < item.size <= 65536, "unsupported peer reader file")
            name = item.name.split("/")[1]
            require(name not in files, "duplicate peer reader file")
            files[name] = tar.extractfile(item).read()
    require(len(files) == 2, "incomplete peer reader")
    manifest = json.loads(files["package.json"].decode(), object_pairs_hook=unique)
    expected = dict(name=source["name"], version=source["version"],
                    peerDependencies={declaration["name"]: declaration["spec"]})
    if declaration["dependencies"]:
        expected["dependencies"] = {row["name"]: row["spec"] for row in declaration["dependencies"]}
    require(manifest == expected, "peer reader manifest differs from lock")
    return files


if __name__ == "__main__":
    env = os.environ
    out = Path(env["out"])
    verified = extract(json.loads(env["source"]), json.loads(env["declaration"]), Path(env["tarball"]))
    out.mkdir()
    for name, data in verified.items():
        (out / name).write_bytes(data)
