"""Nix builder. Decode public archive data without running dependency code."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile

env = os.environ
out = Path(env["out"])


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "duplicate JSON field")
    return data


def unpack(tarball):
    prefix = None
    paths = set()
    total = 0
    with tarfile.open(tarball, "r:gz", stream=True) as archive:
        for member in archive:
            parts = member.name.split("/")
            if prefix is None:
                prefix = parts[0]
            total += member.size
            require(len(paths) < 5000 and member.size >= 0 and total <= 100 << 20, "archive too large")
            require(parts[0] == prefix and all(part not in ("", ".", "..", "node_modules") and
                    "\\" not in part for part in parts) and member.name not in paths, "invalid member path")
            paths.add(member.name)
            require(member.isdir() or member.isfile(), "unsupported archive member")
            dest = out.joinpath(*parts[1:])
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                require(len(parts) > 1, "archive must have a top-level directory")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as src, dest.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                dest.chmod(0o755 if member.mode & 0o111 else 0o644)


def check_manifest(source, node):
    pkg = json.loads((out / "package.json").read_bytes(), object_pairs_hook=unique)
    for key in ("name", "version"):
        require(source[key] == pkg[key], "package identity mismatch")
    for key in ("os", "cpu"):
        require(node[key] == pkg.get(key, []), f"{key} differs from lock")
    for key in ("dependencies", "optionalDependencies"):
        declared = {e["name"]: e["spec"] for e in node[key]}
        require(declared == pkg.get(key, {}), f"{key} differs from lock")
    for key in ("peerDependencies", "peerDependenciesMeta", "bundledDependencies", "bundleDependencies",
                "libc", "workspaces"):
        require(not pkg.get(key), f"unsupported {key}")
    bins = pkg.get("bin", {})
    if isinstance(bins, str):
        bins = {source["name"].split("/")[-1]: bins}
    actual = {name: path.removeprefix("./") for name, path in bins.items()}
    require(actual == {b["name"]: b["path"] for b in node["bins"]}, "bin differs from lock")
    for path in actual.values():
        require(all(p not in ("", ".", "..") for p in path.split("/")), "invalid executable")
        require((out / path).is_file(), "missing executable")
        (out / path).chmod(0o755)


def link_packages(edges, root=False):
    modules = out if root else out / "node_modules"
    if root:
        (modules / ".bin").mkdir(parents=True)
    for edge in edges:
        name = edge["name"]
        require(re.fullmatch(r"(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", name), "invalid module")
        target = Path(edge["path"])
        require(target.parent == Path("/nix/store") and target.is_dir(), "missing store package")
        link = modules / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)
        if root:
            for b in edge["bins"]:
                require(re.fullmatch(r"[a-z0-9][a-z0-9._-]*", b["name"]), "invalid bin")
                require(all(p not in ("", ".", "..") for p in b["path"].split("/")), "invalid bin path")
                (modules / ".bin" / b["name"]).symlink_to(f"../{name}/{b['path']}")


def package():
    source = json.loads(env["source"])
    node = json.loads(env["instance"])
    with open(env["tarball"], "rb") as f:
        digest = hashlib.file_digest(f, "sha512").digest()
    require("sha512-" + base64.b64encode(digest).decode() == source["integrity"] == node["archive"],
            "archive integrity mismatch")
    unpack(env["tarball"])
    check_manifest(source, node)
    link_packages(json.loads(env["links"]))


def tree():
    selected = subprocess.check_output([env["core"], "select", env["system"], env["manifest"],
                                        env["upstream"], env["policy"]], timeout=30)
    require(selected == Path(env["plan"]).read_bytes(), "Blood plan mismatch")
    observed = subprocess.check_output([env["node"], "-p", "process.platform+'-'+process.arch"], text=True)
    expected = {"aarch64-darwin": "darwin-arm64", "x86_64-linux": "linux-x64"}
    require(observed.strip() == expected[env["system"]], "incompatible Node runtime")
    link_packages(json.loads(env["links"]), root=True)
    (out / ".clot-plan.json").write_bytes(selected)


out.mkdir()
{"package": package, "tree": tree}[sys.argv[1]]()
