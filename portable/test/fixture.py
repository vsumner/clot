"""Acquire only the two pinned Restate JSON files and the public archives in this test."""
import argparse
import base64
import hashlib
import json
from pathlib import Path, PurePosixPath
import platform
import re
import subprocess
import tarfile
import tempfile

REV = "8db21cba0cb7c9276e3228ed13e244fa3ff40c30"
REPO = "restatedev/lambda-typescript-template"
FILES = {
    "package.json": "e03f62417e863c6189b3d049156cdc76d502622c9ac563239dfd35f697fac90c",
    "package-lock.json": "556fea82338691a5b44b73e7907a95337ba9d9972d2a735f0ffef3582df80921",
}
HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parent
REGISTRY = "https://registry.npmjs.org/"
TARGETS = {"aarch64-darwin": ("darwin", "arm64"), "x86_64-linux": ("linux", "x64")}
EXPECTED = {"@restatedev/restate-sdk", "@restatedev/restate-sdk-core", "@types/node", "esbuild", "get-tsconfig",
            "resolve-pkg-maps", "tsx", "typescript", "undici-types", "zod"}


def expected(system):
    os_name, cpu = TARGETS[system]
    return EXPECTED | {f"@esbuild/{os_name}-{cpu}"} | ({"fsevents"} if os_name == "darwin" else set())


def host():
    return {("Darwin", "arm64"): "aarch64-darwin", ("Linux", "x86_64"): "x86_64-linux"}[
        platform.system(), platform.machine()]


def sri(data, algo):
    return algo + "-" + base64.b64encode(hashlib.new(algo, data).digest()).decode()


def pinned_file(dest, url, identity, fetch):
    algo = identity.split("-", 1)[0]
    if dest.is_symlink():
        raise ValueError("fixture input is a symlink")
    if not dest.is_file() and fetch:
        args = ["nix", "--extra-experimental-features", "nix-command", "--option", "substituters", "",
                "store", "prefetch-file", "--json", "--hash-type", algo, "--expected-hash", identity, url]
        info = json.loads(subprocess.check_output(args, timeout=180))
        payload = Path(info["storePath"]).read_bytes()
        if info["hash"] != identity or sri(payload, algo) != identity:
            raise ValueError(f"wrong digest for {url}")
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            tmp.write(payload)
        Path(tmp.name).replace(dest)
    if not dest.is_file() or sri(dest.read_bytes(), algo) != identity:
        raise ValueError(f"missing or invalid pinned input {dest.name}")


def audit(path, name, entry):
    prefix = "node v22.18" if name == "@types/node" else "package"
    seen = set()
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
        if len(members) > 5000 or sum(m.size for m in members) > 100 * 1024 * 1024:
            raise ValueError(f"large archive {name}")
        for member in members:
            parts = PurePosixPath(member.name).parts
            if (not parts or parts[0] != prefix or ".." in parts or "node_modules" in parts
                    or not (member.isfile() or member.isdir()) or member.name in seen):
                raise ValueError(f"unexpected member {member.name!r}")
            seen.add(member.name)
        data = json.load(archive.extractfile(prefix + "/package.json"))
    assert (data["name"], data["version"]) == (name, entry["version"])
    for key in ("os", "cpu", "dependencies", "optionalDependencies"):
        default = {} if key in ("dependencies", "optionalDependencies") else None
        assert data.get(key, default) == entry.get(key, default), (name, key, data.get(key), entry.get(key))
    scripts = {k: v for k, v in data.get("scripts", {}).items() if k in ("preinstall", "install", "postinstall")}
    return dict(version=data["version"], files=len(seen), install=scripts, bin=data.get("bin"),
                native=sorted(s for s in seen if s.endswith(".node")))


def prepare(folder, fetch=False, systems=None):
    folder.mkdir(parents=True, exist_ok=True)
    for name, sha in FILES.items():
        url = f"https://raw.githubusercontent.com/{REPO}/{REV}/{name}"
        pinned_file(folder / name, url, "sha256-" + base64.b64encode(bytes.fromhex(sha)).decode(), fetch)
    manifest = json.loads((folder / "package.json").read_bytes())
    lock = json.loads((folder / "package-lock.json").read_bytes())
    entries = lock["packages"]
    assert lock["lockfileVersion"] == 3 and len(entries) == 37
    assert all(entries[""][k] == manifest[k] for k in ("name", "version", "dependencies", "devDependencies"))
    packages = {}
    for location, entry in entries.items():
        if not location:
            continue
        name = location.removeprefix("node_modules/")
        assert re.fullmatch(r"(@[a-z0-9-]+/)?[a-z0-9-]+", name) and location == "node_modules/" + name
        filename = f"{name.split('/')[-1]}-{entry['version']}.tgz"
        assert entry["resolved"] == f"{REGISTRY}{name}/-/{filename}" and entry["integrity"].startswith("sha512-")
        packages[name] = entry
    wanted = set().union(*(expected(system) for system in (systems or [host()])))
    mirror = folder / "mirror"
    mirror.mkdir(exist_ok=True)
    result = {}
    for name in sorted(wanted):
        p = packages[name]
        dest = mirror / (base64.b64decode(p["integrity"][7:], validate=True).hex() + ".tgz")
        pinned_file(dest, p["resolved"], p["integrity"], fetch)
        result[name] = audit(dest, name, p)
    return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--both", action="store_true")
    options = parser.parse_args()
    print(json.dumps(prepare(options.folder, options.fetch, TARGETS if options.both else None), indent=2))
