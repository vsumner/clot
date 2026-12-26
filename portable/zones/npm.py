"""Strict importer for the offline, sibling-file subset of npm v3."""
import base64
import hashlib
import json
from pathlib import Path
import re

from effects import ENGINE, SYSTEM, digest, prior, read, require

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
    fields(obj, ("name", "version", "dependencies", "optionalDependencies"))
    require(VERSION.fullmatch(obj["version"]), "unsupported local version")
    for field in ("dependencies", "optionalDependencies"):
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
    require(package.pop("private", None) is True, "synthetic zones must be private")
    root = table[""]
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
            if name.startswith("@zone/"):
                target = component(name.removeprefix("@zone/"))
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


def capture(project):
    root = project.parent
    entry = component(project.name)
    pending = [entry]
    members, files, reads = {}, {}, []
    while pending:
        owner = pending.pop()
        if owner in members:
            continue
        folder = root / owner
        require(len(members) < 32 and not folder.is_symlink() and folder.is_dir(), "missing or invalid producer")
        raw = {"package.json": read(folder / "package.json", 65536),
               "package-lock.json": read(folder / "package-lock.json", 1048576)}
        if owner != entry:
            raw["index.js"] = read(folder / "index.js", 65536)
        for name, data in raw.items():
            reads.append(dict(key=owner + "/" + name, present=True, digest=digest(data)))
        companion = prior(folder / "clot.lock")
        reads.append(dict(key=owner + "/clot.lock", present=companion is not None,
                          digest=digest(companion) if companion is not None else ""))
        files[owner] = raw
        member = unpack(owner, raw["package.json"], raw["package-lock.json"])
        members[owner] = member
        pending.extend(b["edge"]["target"] for b in member["bindings"])
    composition = prior(root / "clot.zones.json")
    reads.append(dict(key="clot.zones.json", present=composition is not None,
                      digest=digest(composition) if composition is not None else ""))
    wiring = []
    if composition is not None:
        doc = parse(composition)
        fields(doc, ("version", "edges"))
        require(type(doc["version"]) is int and doc["version"] == 1 and type(doc["edges"]) is list,
                "unsupported zone policy")
        observed = set()
        for edge in doc["edges"]:
            fields(edge, ("owner", "name", "target"))
            require(set(edge) == {"owner", "name", "target"}, "incomplete zone edge")
            key = (component(edge["owner"]), edge["name"])
            require(key not in observed and edge["name"] == "@zone/" + component(edge["target"]),
                    "invalid or conflicting zone edge")
            observed.add(key)
            if edge["owner"] in members:
                wiring.append(edge)
        wiring.sort(key=lambda e: (e["owner"], e["name"]))
    request = dict(system=SYSTEM, entry=entry, members=list(members.values()), wiring=wiring, observations=reads)
    return request, files


def archives(root, product):
    result = {}
    for zone in product["zones"]:
        owner = zone["id"]
        for item in zone["leaves"]:
            path = Path(owner) / "vendor" / (item["name"] + ".tgz")
            require(not (root / path.parent).is_symlink(), "vendor must be local")
            data = read(root / path, 1048576)
            identity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
            require(identity == item["integrity"], "stale local archive " + str(path))
            result[str(path)] = identity
    return result
