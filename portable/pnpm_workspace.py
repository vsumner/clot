"""Observe the bounded directory profile of a frozen pnpm v9 workspace."""
import os

from inputs import ENGINE, SYSTEM, component, digest, parse, read, require

FILE = "pnpm-v9-file"
DIRECTORY = "pnpm-v9-directory"
MODES = ("live", "frozen")
MEMBER_FILES = ("package.json", "index.js")


def inode(path):
    st = path.lstat()
    return st.st_dev, st.st_ino


def workspace_members(data):
    # Literal sibling names only. No globs, catalogs, overrides or executable configuration.
    lines = data.decode().split("\n")
    if lines[-1] == "":
        lines.pop()
    require(lines[:1] == ["packages:"], "expected an explicit pnpm package list")
    names = []
    for line in lines[1:]:
        if not line.startswith("  - "):
            break
        names.append(component(line[4:]))
    settings = lines[len(names) + 1:]
    require(3 <= len(names) <= 10 and len(set(names)) == len(names) and "root" not in names
            and settings[:1] == ["autoInstallPeers: false"] and settings[1:] in (
                [], ["dedupeInjectedDeps: false"], ["dedupeInjectedDeps: true"]),
            "unsupported pnpm workspace configuration")
    return sorted(names)


def capture_workspace(root, mode):
    config = read(root / "pnpm-workspace.yaml")
    names = workspace_members(config)
    allowed = {*names, "pnpm-workspace.yaml", "pnpm-lock.yaml", "package.json", ".git", ".gitignore",
               "node_modules", ".clot-ci"}
    require(set(os.listdir(root)) <= allowed, "unexpected workspace root files")
    manifest = read(root / "package.json", 65536)
    upstream = read(root / "pnpm-lock.yaml", 262144)
    parse(manifest)
    files = {"root": {"package.json": manifest}}
    members, reads = [], {"package.json": manifest, "pnpm-lock.yaml": upstream, "pnpm-workspace.yaml": config}
    for name in names:
        folder = root / name
        require(not folder.is_symlink() and folder.is_dir() and
                set(os.listdir(folder)) <= {*MEMBER_FILES, "vendor", "node_modules"},
                "unsupported workspace directory " + name)
        ids = {key: inode(folder / key) for key in MEMBER_FILES}
        raw = {key: read(folder / key, 65536) for key in MEMBER_FILES}
        require(ids == {key: inode(folder / key) for key in MEMBER_FILES}, "workspace file replaced while reading")
        pkg = parse(raw["package.json"])
        vendor = folder / "vendor"
        if name == "app" or "peerDependencies" in pkg:
            require(not os.path.lexists(vendor), "unexpected workspace vendor directory")
        else:
            require(not vendor.is_symlink() and vendor.is_dir() and len(os.listdir(vendor)) == 1,
                    "expected one local provider archive")
        reads.update({name + "/" + k: data for k, data in raw.items()})
        members.append(dict(id=name, manifest=raw["package.json"].decode()))
        files[name] = dict(raw, ids=ids, directory=inode(folder))
    document = dict(mode=mode, manifest=manifest.decode(), upstream=upstream.decode(), members=members)
    observations = [dict(key=k, present=True, digest=digest(data)) for k, data in reads.items()]
    request = dict(system=SYSTEM, entry="root", members=[], wiring=[], observations=observations, workspace=[document])
    return request, files


def check_provider(data, source):
    """Check the local two-file profile before reporting the lock as a usable plan."""
    from io import BytesIO
    import tarfile
    import zlib

    try:
        stream = zlib.decompressobj(31)
        payload = stream.decompress(data, 262145)
        require(len(payload) <= 262144 and stream.eof and not stream.unused_data, "invalid local archive size")
        files = {}
        with tarfile.open(fileobj=BytesIO(payload), mode="r:") as archive:
            for member in archive:
                name = member.name
                require(name in ("package/package.json", "package/index.js") and name not in files
                        and member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and member.sparse is None
                        and 0 < member.size <= 65536, "unexpected workspace archive member")
                files[name] = archive.extractfile(member).read()
        require(len(files) == 2 and parse(files["package/package.json"]) ==
                dict(name=source["name"], version=source["version"]), "workspace archive identity mismatch")
    except (tarfile.TarError, zlib.error, EOFError) as error:
        raise ValueError("malformed local provider") from error


def check_workspace(mode, answer, files):
    product = answer["product"]
    spec, = product["workspace"]
    evidence = {row["key"]: row["digest"] for row in answer["evidence"]}
    require(spec["mode"] == mode and spec["upstream"] == evidence["pnpm-lock.yaml"] and
            spec["config"] == evidence["pnpm-workspace.yaml"], "workspace input mismatch")
    reader, peer = component(spec["reader"]), component(spec["peer"])
    require(reader not in ENGINE["builtins"] and peer not in ENGINE["builtins"], "workspace shadows a Node builtin")
    zones = {component(z["id"]): z for z in product["zones"]}
    require(len(zones) == len(product["zones"]) and {z["origin"] for z in zones.values()} == files.keys(),
            "workspace member inventory mismatch")
    for key, zone in zones.items():
        owner = zone["origin"]
        raw = files[owner]
        plan = zone["packages"]
        if plan["adapter"] == FILE:
            pin, = plan["archives"]
            require(key == "pin-" + owner and pin["name"] == zone["name"] == peer and not zone["imports"],
                    "wrong peer archive owner")
            continue
        package = parse(raw["package.json"])
        name = package["name"]
        require(plan["adapter"] == DIRECTORY and zone["name"] == name and not plan["archives"] and
                zone["manifest"] == digest(raw["package.json"]) and
                zone["source"] == (digest(raw["index.js"]) if mode == "frozen" and key != "root" else ""),
                "workspace directory changed")
        if owner == reader:
            provider = spec["anchor"] if key == reader else key.removeprefix("ctx-")
            expected = {peer: "pin-" + provider}
        elif owner == "root":
            expected = {"@zone/app": "app"}
        elif owner == "app":
            expected = {n: n.removeprefix("@zone/") for n in package["dependencies"]}
        else:
            injected = bool(package.get("dependenciesMeta"))
            linked = key == spec["anchor"] or not injected
            target = "ctx-" + key if "ctx-" + key in zones else reader
            require((linked if target == reader else injected) and key == owner, "unexpected reader context")
            expected = {peer: "pin-" + owner, reader: target}
        actual = {e["name"]: e["target"] for e in zone["imports"] if e["owner"] == key}
        require(len(actual) == len(zone["imports"]) and actual == expected and
                all(zones[t]["name"] == n for n, t in expected.items()), "workspace edge mismatch")
