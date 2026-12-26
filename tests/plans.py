import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from reference import FIXTURES, LOCKS, ROOT, twins

POLICY = ROOT / "policy.json"
JOBS = [(case, manager) for case in ("base", "change") for manager in LOCKS] + [("peers", "pnpm")]


def expected(case, manager):
    if case == "peers":
        graph = {
            "clot-red@1.0.0": ["clot-adapter@1.0.0(clot-leaf@1.0.0)", "clot-leaf@1.0.0"],
            "clot-blue@1.0.0": ["clot-adapter@1.0.0(clot-leaf@2.0.0)", "clot-leaf@2.0.0"],
            "clot-adapter@1.0.0(clot-leaf@1.0.0)": ["clot-leaf@1.0.0"],
            "clot-adapter@1.0.0(clot-leaf@2.0.0)": ["clot-leaf@2.0.0"],
            "clot-leaf@1.0.0": [], "clot-leaf@2.0.0": [],
        }
    else:
        b = "1.1.0" if case == "change" else "1.0.0"
        graph = {
            "clot-a@1.0.0": ["clot-leaf@1.0.0"], f"clot-b@{b}": ["clot-leaf@2.0.0"],
            "clot-leaf@1.0.0": [], "clot-leaf@2.0.0": [],
        }

    def location(key):
        if manager == "pnpm":
            return key
        return "clot-b/clot-leaf" if key == "clot-leaf@2.0.0" else key.split("@")[0]

    def links(targets):
        return [dict(name=k.split("@")[0], target=location(k)) for k in sorted(targets)]

    archives, instances = {}, []
    for key, targets in graph.items():
        name, version = key.split("(")[0].split("@")
        data = (FIXTURES / "archives" / f"{name}-{version}.tgz").read_bytes()
        sri = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        archives[sri] = dict(name=name, version=version, integrity=sri)
        instances.append(dict(id=location(key), archive=sri, links=links(targets)))
    return dict(schema=1, policy=json.loads(POLICY.read_text()), adapter=manager,
                archives=[archives[key] for key in sorted(archives)],
                instances=sorted(instances, key=lambda node: node["id"]), roots=links(list(graph)[:2]))


def invoke(binary, manager, directory, policy=POLICY):
    args = [binary, "plan", manager, directory / "package.json", directory / LOCKS[manager], policy]
    before = [p.read_bytes() for p in args[3:]]
    process = subprocess.run(args, capture_output=True, timeout=10)
    if before != [p.read_bytes() for p in args[3:]]:
        raise AssertionError("the planner modified a frozen input")
    return process


def cases():
    base = FIXTURES / "base"
    npm = (base / LOCKS["npm"]).read_text()
    pnpm = (base / LOCKS["pnpm"]).read_text()
    bun = (base / LOCKS["bun"]).read_text()
    peers = (FIXTURES / "peers" / LOCKS["pnpm"]).read_text()
    yield "npm", npm.replace('"lockfileVersion": 3', '"lockfileVersion": 2'), "lockfileVersion 3"
    yield "npm", npm.replace('"requires": true', '"requires": false, "requires": true'), "duplicate key"
    yield "npm", npm.replace('"clot-b": "1.0.0"', '"clot-b": "1.1.0"'), "stale root"
    yield "npm", npm.replace("node_modules/clot-a", "node_modules/.."), "invalid npm"
    yield "npm", npm.replace("http://127.0.0.1", "http://other.invalid"), "unexpected archive"
    yield "npm", npm.replace("sha512-", "sha256-", 1), "expected SHA-512"
    for key, value in [("optional", True), ("hasInstallScript", True), ("os", ["linux"]), ("link", True)]:
        doc = json.loads(npm)
        doc["packages"]["node_modules/clot-a"][key] = value
        yield "npm", json.dumps(doc), "unsupported field"
    yield "npm", npm.replace("sha512-x", "sha512-!", 1), "invalid integrity"
    yield "npm", npm.replace("1.0.0.tgz", "2.0.0.tgz", 1), "unexpected archive"
    yield "npm", npm.replace('"clot-leaf": "2.0.0"', '"@scope/clot-leaf": "2.0.0"'), "unsupported dependency"
    yield "npm", npm.replace('"clot-leaf": "2.0.0"', '"clot-leaf": "1.0.0"'), "version mismatch"
    doc = json.loads(npm)
    del doc["packages"]["node_modules/clot-leaf"]
    yield "npm", json.dumps(doc), "missing clot-leaf"
    doc = json.loads(npm)
    doc["packages"]["node_modules/clot-leaf"]["dependencies"] = {"clot-a": "1.0.0"}
    yield "npm", json.dumps(doc), "cyclic graph"
    doc = json.loads(npm)
    table = doc["packages"]
    table["node_modules/clot-a/node_modules/clot-leaf"] = dict(table["node_modules/clot-leaf"])
    yield "npm", json.dumps(doc), "unreachable"
    table["node_modules/clot-a/node_modules/clot-leaf"]["integrity"] = "sha512-" + "A" * 86 + "=="
    yield "npm", json.dumps(doc), "conflicting archives"
    yield "pnpm", pnpm.replace("'9.0'", "'8.0'"), "lockfileVersion 9.0"
    yield "pnpm", pnpm.replace("1.0.0", "^1.0.0", 1), "specifier"
    yield "pnpm", pnpm.replace("snapshots:", "snapshots: {}\nsnapshots:"), "YAML"
    yield "pnpm", pnpm.replace("snapshots:", "snapshots: &context"), "anchor"
    yield "pnpm", pnpm + "\n---\nsnapshots: {}\n", "YAML"
    yield "pnpm", peers.replace("clot-leaf: '*'", "clot-leaf: '^1.0.0'"), "one wildcard peer"
    yield "pnpm", pnpm.replace("autoInstallPeers: true", "autoInstallPeers: false"), "settings"
    yield "pnpm", pnpm.replace("  clot-leaf@2.0.0: {}", ""), "unused pnpm archive"
    yield "pnpm", pnpm.replace("clot-leaf: 2.0.0", "clot-leaf: 3.0.0"), "missing clot-leaf"
    yield "pnpm", peers.replace("clot-leaf: 1.0.0", "clot-leaf: 2.0.0", 1), "peer binding mismatch"
    yield "pnpm", peers.replace("clot-adapter: 1.0.0(clot-leaf@2", "clot-adapter: 1.0.0(clot-leaf@1"), "peer context missing"
    yield "pnpm", peers.replace("      clot-leaf: 1.0.0", "      clot-leaf: 1.0.0\n      clot-blue: 1.0.0", 1), "conflicting dependencies"
    yield "bun", bun.replace('"configVersion": 1', '"configVersion": 2'), "unsupported Bun"
    yield "bun", bun.replace("clot-a@1", "other@1"), "alias"
    yield "bun", bun.replace("clot-b/clot-leaf", "../clot-leaf"), "invalid Bun"
    yield "bun", bun.replace('"packages": {', '"packages": { "clot-a": [],'), "duplicate key"
    yield "bun", bun.replace('"packages": {', '"overrides": {}, "packages": {'), "unsupported field"
    yield "bun", bun.replace('"clot-a": [', '"clot-a": [null,'), "unsupported Bun tuple"
    yield "bun", bun[:-4], "malformed JSON"


def conflicting_locations(binary, directory):
    twins(directory)
    npm = directory / LOCKS["npm"]
    doc = json.loads(npm.read_bytes())
    bun = directory / LOCKS["bun"]
    source = (FIXTURES / "base" / LOCKS["bun"]).read_text()
    leaf = next(line for line in source.splitlines() if '"clot-leaf": ["clot-leaf@1.' in line)
    nested = leaf.replace('"clot-leaf":', '"clot-a/clot-leaf":', 1)
    source = source.replace(leaf, nested + "\n" + leaf)
    source = source.replace('"clot-a": "1.0.0",', '"clot-a": "1.0.0", "clot-leaf": "1.0.0",')
    bun.write_text(source)
    for manager in ("npm", "bun"):
        accepted = invoke(binary, manager, directory)
        accepted.check_returncode()
        graph = json.loads(accepted.stdout)
        assert len(graph["instances"]) == 5 and len(graph["archives"]) == 4
    doc["packages"]["node_modules/clot-a/node_modules/clot-leaf"]["dependencies"] = {"clot-b": "1.0.0"}
    npm.write_text(json.dumps(doc))
    bun.write_text(source.replace(nested, nested.replace('{}', '{"dependencies":{"clot-b":"1.0.0"}}')))
    for manager in ("npm", "bun"):
        rejected = invoke(binary, manager, directory)
        if rejected.returncode != 2 or rejected.stdout or b"conflicting dependencies" not in rejected.stderr:
            raise AssertionError(("contradictory pins", manager, rejected.stderr, rejected.stdout[:120]))
    print("npm and Bun accepted distinct reachable locations but rejected contradictory archive dependencies")


def reject(binary, scratch):
    conflicting_locations(binary, scratch / "twins")
    total = 2
    policy = scratch / "policy.json"
    policy.write_bytes(POLICY.read_bytes())
    for manager, text, message in cases():
        case = "peers" if "clot-adapter" in text else "base"
        (scratch / "package.json").write_bytes((FIXTURES / case / "package.json").read_bytes())
        (scratch / LOCKS[manager]).write_text(text)
        result = invoke(binary, manager, scratch, policy)
        if result.returncode != 2 or result.stdout or message.encode() not in result.stderr:
            raise AssertionError((manager, message, result.returncode, result.stdout[:120], result.stderr[:400]))
        total += 1
    for old, new in [('1,', '2,'), ('"deny"', '"allow"'), ('"isolated"', '"hoisted"')]:
        policy.write_text(POLICY.read_text().replace(old, new))
        result = invoke(binary, "npm", FIXTURES / "base", policy)
        if result.returncode != 2 or result.stdout or b"unsupported" not in result.stderr:
            raise AssertionError(("policy", result))
        total += 1
    print(f"{total} invalid inputs rejected without output or mutations")


def verify(binary, update):
    with tempfile.TemporaryDirectory(prefix="plans-", dir=ROOT) as tmp:
        reject(binary, Path(tmp))
    for case, manager in JOBS:
        result = invoke(binary, manager, FIXTURES / case)
        if result.returncode or json.loads(result.stdout) != expected(case, manager):
            raise AssertionError((case, manager, result.stderr, result.stdout))
        target = FIXTURES / case / f"{manager}.plan.json"
        if update:
            target.write_bytes(result.stdout)
        elif result.stdout != target.read_bytes():
            raise AssertionError(f"stale plan {target}")
        print("plan", case, manager, "ok")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--update", action="store_true")
    args = parser.parse_args()
    verify(args.binary.resolve(), args.update)
