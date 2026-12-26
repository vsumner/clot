"""Bounded input snapshots for the Blood planner. No dependency resolution."""
import base64
import hashlib
import json
import os
import stat
from pathlib import Path
import re

SHARE = Path(__file__).resolve().parents[1] / "share/clot"
ENGINE = json.loads((SHARE / "engine.json").read_bytes())
SYSTEM = ENGINE["system"]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path, limit=4096):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= limit, f"expected bounded regular {path.name}")
        data = f.read(limit + 1)
        require(len(data) == st.st_size, "input size changed while reading")
        return data


def prior(path):
    try:
        return read(path)
    except FileNotFoundError:
        return None


LOCKS = {"npm": "package-lock.json", "bun": "bun.lock", "pnpm": "pnpm-lock.yaml"}
COMPONENT = re.compile(r"[a-z][a-z0-9-]{0,48}")
VERSION = re.compile(r"(0|[1-9][0-9]{0,8})(\.(0|[1-9][0-9]{0,8})){2}")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate field")
    return result


def parse(raw):
    return json.loads(raw.decode(), object_pairs_hook=unique)


def fields(obj, allowed):
    require(type(obj) is dict and obj.keys() <= set(allowed), "unsupported fields")


def component(name):
    require(COMPONENT.fullmatch(name), "unsupported local package name")
    return name


def declaration(obj):
    fields(obj, ("name", "version", "dependencies", "devDependencies", "optionalDependencies"))
    require(VERSION.fullmatch(obj["version"]), "unsupported local version")
    for field in ("dependencies", "devDependencies", "optionalDependencies"):
        require(type(obj.get(field, {})) is dict, "expected dependency table")
    return digest(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode())


def leaf(name, spec, item, optional):
    require(name not in ENGINE["builtins"], "local package shadows a Node builtin")
    fields(item, ("version", "integrity", "resolved", "optional", "os", "cpu", "peerDependencies"))
    require(spec == item["resolved"] == f"file:vendor/{component(name)}.tgz", "unexpected local archive")
    require(item.get("optional", False) is optional and VERSION.fullmatch(item["version"]), "leaf mismatch")
    integrity = item["integrity"]
    binary = base64.b64decode(integrity.removeprefix("sha512-"), validate=True)
    require(len(binary) == 64 and integrity == "sha512-" + base64.b64encode(binary).decode(), "invalid SHA-512")
    for key in ("os", "cpu"):
        values = item.get(key, [])
        require(type(values) is list and len(values) <= 1 and all(component(x) for x in values),
                "expected one positive platform selector")
    return dict(name=name, version=item["version"], integrity=integrity, optional=optional,
                os=item.get("os", []), cpu=item.get("cpu", []))


def unpack(owner, manifest, upstream):
    package, lock = parse(manifest), parse(upstream)
    fields(lock, ("name", "version", "lockfileVersion", "requires", "packages"))
    require(type(lock["lockfileVersion"]) is int and lock["lockfileVersion"] == 3 and lock["requires"] is True,
            "expected npm v3")
    table = lock["packages"]
    root = table[""]
    if "private" not in package:
        name = component(root["name"])
        require(name not in ENGINE["builtins"] and package.get("main") == "app.js"
                and package.get("type") == "commonjs", "unsupported registry producer")
        document = dict(adapter="npm-v3-flat", manifest=manifest.decode(), upstream=upstream.decode(),
                        config=read(SHARE / "policy.json").decode())
        return dict(id=owner, name=name, declaration=declaration(root), bindings=[], leaves=[],
                    registry=[document])
    require(package.pop("private") is True and "devDependencies" not in root, "unsupported vendor manifest")
    require(root == package and root["name"] == lock["name"] == "@zone/" + owner
            and package["version"] == lock["version"], "stale zone manifest " + owner)
    signature = declaration(root)
    locations = {""}
    bindings, leaves, requests = [], [], []
    require(not (root.get("dependencies", {}).keys() & root.get("optionalDependencies", {}).keys()),
            "ambiguous local requirement")
    for key in ("dependencies", "optionalDependencies"):
        for name, spec in sorted(root.get(key, {}).items()):
            loc = "node_modules/" + name
            locations.add(loc)
            item = table[loc]
            if name.startswith("@zone/") or item.get("link") is True:
                target = component(spec.removeprefix("file:../"))
                require(name == "@zone/" + target or component(name) not in ENGINE["builtins"],
                        "unsupported workspace name")
                link = "../" + target
                require(key == "dependencies" and spec == "file:" + link and
                        item == dict(resolved=link, link=True) and item["link"] is True, "unsupported workspace link")
                edge = dict(owner=owner, name=name, target=target)
                bindings.append(dict(edge=edge, declaration=declaration(table[link])))
                locations.add(link)
            else:
                leaves.append(leaf(name, spec, item, key == "optionalDependencies"))
                if "peerDependencies" in item:
                    peers = item["peerDependencies"]
                    require(type(peers) is dict and len(peers) == 1, "expected one mandatory peer")
                    (peer, version), = peers.items()
                    require(type(version) is str and 0 < len(version) <= 32, "invalid peer range")
                    requests.append(dict(reader=name, name=component(peer), spec=version))
    require(set(table) == locations, "unexpected or unreachable npm locations")
    return dict(id=owner, name=root["name"], declaration=signature, bindings=bindings, leaves=leaves, requests=requests)


def isolated(adapter, manifest, upstream):
    policy = "isolated.json"
    if adapter == "npm":
        packages = parse(upstream)["packages"]
        require(type(packages) is dict, "expected npm locations")
        # Both readers validate every origin. A public archive can never fall back to the fixture registry.
        origin = parse(read(SHARE / "policy.json"))["registry"] + "/"
        if any(str(v.get("resolved", "")).startswith(origin) for v in packages.values()):
            adapter, policy = "npm-v3-flat", "policy.json"
    document = dict(adapter=adapter, manifest=manifest.decode(), upstream=upstream.decode(),
                    config=read(SHARE / policy).decode())
    project = parse(manifest)
    project.pop("private", None)
    signature = digest(json.dumps(project, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
    return dict(id="root", name=project["name"], declaration=signature, bindings=[], leaves=[], registry=[document])


def capture(project, adapter=None):
    if adapter in ("live", "frozen"):
        if os.path.lexists(project / "tsconfig.json"):
            from typescript import capture_solution
            return capture_solution(project, adapter)
        from pnpm_workspace import capture_workspace
        return capture_workspace(project, adapter)
    root = project if adapter else project.parent
    entry = "root" if adapter else component(project.name)
    lock = LOCKS.get(adapter, "package-lock.json")
    pending = [entry]
    members, files, reads = {}, {}, []
    while pending:
        owner = pending.pop()
        if owner in members:
            continue
        folder = project if adapter else root / owner
        require(len(members) < 32 and not folder.is_symlink() and folder.is_dir(), "missing or invalid producer")
        raw = {"package.json": read(folder / "package.json", 65536),
               lock: read(folder / lock, 1048576)}
        member = (isolated(adapter, raw["package.json"], raw[lock]) if adapter
                  else unpack(owner, raw["package.json"], raw[lock]))
        if owner != entry:
            allowed = {"package.json", "package-lock.json", "clot.lock", "node_modules"}
            allowed.update({"app.js"} if member.get("registry") else {"index.js", "vendor"})
            with os.scandir(folder) as children:
                require(all(item.name in allowed for item in children), "unsupported producer files at " + owner)
        if member.get("registry"):
            config = member["registry"][0]["config"].encode()
            reads.append(dict(key=owner + "/@policy", present=True, digest=digest(config)))
            if not adapter:
                raw["app.js"] = read(folder / "app.js", 65536)
        elif owner != entry:
            raw["index.js"] = read(folder / "index.js", 65536)
        for name, data in raw.items():
            reads.append(dict(key=owner + "/" + name, present=True, digest=digest(data)))
        companion = prior(folder / "clot.lock")
        if adapter:
            require(companion is None, "unsupported zone companion at root")
        reads.append(dict(key=owner + "/clot.lock", present=companion is not None,
                          digest=digest(companion) if companion is not None else ""))
        files[owner] = raw
        members[owner] = member
        pending.extend(b["edge"]["target"] for b in member["bindings"])
    composition = prior(root / "clot.zones.json")
    reads.append(dict(key="clot.zones.json", present=composition is not None,
                      digest=digest(composition) if composition is not None else ""))
    wiring = []
    if composition is not None:
        require(not adapter, "zone composition not supported with --from")
        doc = parse(composition)
        fields(doc, ("version", "edges"))
        require(type(doc["version"]) is int and doc["version"] == 1 and type(doc["edges"]) is list,
                "unsupported zone policy")
        observed = set()
        for edge in doc["edges"]:
            fields(edge, ("owner", "name", "target"))
            require(set(edge) == {"owner", "name", "target"}, "incomplete zone edge")
            key = (component(edge["owner"]), edge["name"])
            target = component(edge["target"])
            require(key not in observed and (edge["name"] == "@zone/" + target or component(edge["name"])),
                    "invalid or conflicting zone edge")
            observed.add(key)
            if edge["owner"] in members:
                wiring.append(edge)
        wiring.sort(key=lambda e: (e["owner"], e["name"]))
    request = dict(system=SYSTEM, entry=entry, members=list(members.values()), wiring=wiring, observations=reads)
    return request, files


def archives(root, product, *, recheck=False):
    result = {}
    for zone in product["zones"]:
        owner = zone["id"]
        packages = zone["packages"]
        for item in packages["archives"]:
            if packages["adapter"] in LOCKS:
                require(item["name"] not in ENGINE["builtins"], "dependency shadows a Node builtin")
                result[owner + "/archive/" + item["name"] + "@" + item["version"]] = item["integrity"]
                continue
            if packages["adapter"] in ("npm-v3-flat", "pnpm-v9-compiler"):
                result[owner + "/node_modules/" + item["name"]] = item["integrity"]
                continue
            require(packages["adapter"] in ("npm-v3-vendor", "pnpm-v9-file"), "unknown archive source")
            owner = zone.get("origin", zone["id"])
            path = Path(owner) / "vendor" / (item["name"] + ".tgz")
            require(not (root / path.parent).is_symlink(), "vendor must be local")
            data = read(root / path, 1048576)
            identity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
            require(identity == item["integrity"], "stale local archive " + str(path))
            if packages["adapter"] == "pnpm-v9-file":
                from pnpm_workspace import check_provider
                require(os.listdir(root / path.parent) == [path.name], "unexpected provider archive")
                if not recheck:
                    check_provider(data, item)
            result[str(path)] = identity
    return result


def check_selection(member, packages):
    public = bool(member.get("registry"))
    if public:
        require(packages["adapter"] == "npm-v3-flat", "wrong registry adapter")
        document, = member["registry"]
        table = parse(document["upstream"].encode())["packages"]
    else:
        require(packages["adapter"] == "npm-v3-vendor", "wrong local adapter")
        table = {"node_modules/" + leaf["name"]: leaf for leaf in member["leaves"]}

    slots = {}
    for source in packages["archives"]:
        key = "node_modules/" + source["name"]
        pin = table[key]
        require(all(source[k] == pin[k] for k in ("version", "integrity")), "planner changed frozen archive")
        slots[key] = pin["integrity"]

    required = {key for key, pin in table.items() if key and not pin.get("optional")}
    if public:
        policy = parse(document["config"].encode())
        required.update("node_modules/" + name for name in policy["requiredOptional"][SYSTEM])
    elif len(required) < len(table):
        require(len(slots) == len(required) + 1, "planner changed local alternative count")
    require(required <= slots.keys(), "planner omitted required package")
    instances = {node["id"]: node["archive"] for node in packages["instances"]}
    require(len(slots) == len(packages["archives"]) == len(packages["instances"]) == len(packages["layout"])
            and slots == instances and slots.keys() == set(packages["layout"]), "planner changed package inventory")


def check_bindings(request, product):
    by_id = {z["id"]: z for z in product["zones"]}
    require(len(by_id) == len(product["zones"]) == len(request["members"]), "planner changed project count")
    reads = {o["key"]: o["digest"] for o in request["observations"]}
    for member in request["members"]:
        owner = member["id"]
        zone = by_id[owner]
        entry = owner == request["entry"]
        public = bool(member.get("registry"))
        main = "app.js" if public else "index.js"
        manifest = member["declaration"] if entry else reads[owner + "/package.json"]
        edges = sorted((b["edge"] for b in member["bindings"]), key=lambda e: e["name"])
        require(zone["name"] == member["name"] and zone["manifest"] == manifest and zone["imports"] == edges
                and zone["policy"] == reads.get(owner + "/@policy", "")
                and zone["source"] == ("" if entry else reads[owner + "/" + main]), "planner changed project binding")
        check_selection(member, zone["packages"])
