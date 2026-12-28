from collections import Counter
import hashlib
import json
import math
import re
from typing import NamedTuple

from fixture import FILES, HERE, ROOT, expected
from unified_results import MAC, TREE, digest, load, reachable

DATA = ROOT / "docs/branches"
BASE = "4.10.0"
OWNERS = ("typescript", "report", "lib", "binding", "spare", "app")
EXTRA = {"@restatedev/restate-sdk", "@restatedev/restate-sdk-core", "zod"}
SIZES = (2, 16, 100)


def duration(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def check_time(row, cores):
    assert duration(row["ms"]) and duration(row["cpuMs"])
    assert row["cpuMs"] + row.get("driverCpuMs", 0) <= (row["ms"] + 1) * cores


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def stamp(item):
    return sha(json.dumps(item, sort_keys=True).encode())


def commit(row, parent):
    identity = "Clot experiment <clot@localhost> 946684800 +0000\n"
    data = "tree " + row["tree"] + "\n"
    if parent:
        data += "parent " + parent + "\n"
    title = "Select get-tsconfig " + " and ".join(row["pair"]) if parent else "Offline fixture"
    data += "author " + identity + "committer " + identity + "\n" + title + "\n"
    return hashlib.sha1(f"commit {len(data)}\0{data}".encode(), usedforsecurity=False).hexdigest()


def observations(files, locks):
    reads = {"clot.zones.json": ""}
    for i, owner in enumerate(OWNERS):
        prefix = owner + "/"
        reads[prefix + "clot.lock"] = ""
        reads[prefix + "package.json"] = files[prefix + "package.json"]
        key = prefix + "package-lock.json"
        reads[key] = locks[i] if i < 2 else files[key]
        if i < 2:
            reads[prefix + "@policy"] = sha((HERE / "policy.json").read_bytes())
        if owner != "app":
            key = prefix + ("app.js" if i < 2 else "index.js")
            reads[key] = files[key]
    assert len(reads) == 26
    return stamp([dict(key=k, present=bool(v), digest=v) for k, v in sorted(reads.items())])


def layout():
    rows = {"app": ["binding", "lib", "spare"], "spare": ["spare/native-darwin"], "spare/native-darwin": []}
    for name, shell in (("typescript", "lib"), ("report", "binding")):
        rows[shell] = [name, shell + "/provider", shell + "/reader"]
        rows[shell + "/provider"] = []
        rows[shell + "/reader"] = [shell + "/provider"]
        prefix = name + "/"
        packages = expected(MAC) - (EXTRA if name == "report" else set())
        rows[name] = [prefix + p for p in packages]
        deps = {"get-tsconfig": ["resolve-pkg-maps"], "@types/node": ["undici-types"],
                "esbuild": ["@esbuild/darwin-arm64"], "tsx": ["esbuild", "fsevents", "get-tsconfig"],
                "@restatedev/restate-sdk": ["@restatedev/restate-sdk-core"]}
        for package in packages:
            rows[prefix + package] = [prefix + d for d in deps.get(package, [])]
    assert len(rows) == 32
    return rows


def edits(versions):
    affected = set()
    for version, owner, shell in zip(versions, OWNERS[:2], OWNERS[2:4], strict=True):
        if version != BASE:
            affected.update(("app", owner, shell, owner + "/get-tsconfig", owner + "/tsx"))
    return affected


class Registry(NamedTuple):
    payloads: dict
    pins: dict


def packages():
    docs = json.loads((ROOT / "docs/portable/proofs.json").read_bytes())
    original = docs["targets"][MAC]["public"]["npm"]["packages"]
    assert original.keys() == expected(MAC)
    leaves = json.loads((DATA / "payloads.json").read_bytes())
    releases = json.loads((HERE / "test/ts_releases.json").read_bytes())
    assert leaves.keys() == releases.keys() and BASE not in releases
    leaves[BASE] = original["get-tsconfig"]
    assert len(leaves) == len({h for _, h in leaves.values()}) == 11
    owners = {"typescript": original.keys(), "report": original.keys() - EXTRA}
    payloads = {name: {v: {**{k: original[k] for k in included}, "get-tsconfig": files}
                       for v, files in leaves.items()} for name, included in owners.items()}
    selected = load("unified-" + MAC)["base"]["selected"]
    base = {pkg: selected["typescript/node_modules/" + pkg] for pkg in original}
    pins = {v: {**base, "get-tsconfig": sri} for v, sri in releases.items()}
    return Registry(payloads, {BASE: base, **pins})


def check_slots(paths, registry, versions):
    for owner, version in zip(OWNERS[:2], versions, strict=True):
        for package in registry.payloads[owner][version]:
            identity = ["node_modules/" + package, registry.pins[version][package]]
            slot = sha(json.dumps(identity, separators=(",", ":")).encode())
            assert paths[owner + "/" + package].endswith(f"-clot-slot-{owner}-{slot}")


def same_machine(data, sample):
    for when in ("start", "end"):
        instant = sample[when]
        assert len(instant["load"]) == 3 and all(math.isfinite(x) and x >= 0 for x in instant["load"])
        for key in ("daemon", "cores", "node", "npm"):
            assert instant[key] == data["start"][key]


def qualify(data, size, registry):
    assert data["schema"] == 2 and data["source"]["dirty"] is False
    assert data["size"] == size and data["leases"] == size + 1 and duration(data["setupMs"])
    assert re.fullmatch("[a-f0-9]{40}", data["source"]["head"])
    cores = data["start"]["cores"]
    assert data["start"]["daemon"]["url"] == "daemon" and type(cores) is int and cores > 0
    assert re.fullmatch("/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-clot-portable/bin/clot", data["cli"])
    same_machine(data, data)
    git, npm, installed = data["git"], data["npm"], data["clot"]["branches"]
    objects, base = data["clot"]["objects"], data["clot"]["base"]
    edges = layout()
    assert edges.keys() == base.keys()
    for k, v in FILES.items():
        assert git["files"]["typescript/" + k] == v
    names = ["main", *(f"edit-{i:03}" for i in range(1, size+1))]
    assert list(installed) == names == list(git["branches"]) == list(npm)
    versions = registry.payloads["typescript"].keys()
    keys, locks, labels, targets, changes, builds = set(), {}, {}, {}, Counter(), []
    for name in names:
        facts = git["branches"][name]
        combo = tuple(facts["pair"])
        assert len(combo) == 2 and set(combo) <= set(versions) and combo not in keys
        keys.add(combo)
        assert (combo == (BASE, BASE)) == (name == "main")
        parent = None if name == "main" else git["branches"]["main"]["commit"]
        assert commit(facts, parent) == facts["commit"]
        assert len(facts["locks"]) == 2
        for i, pin in enumerate(facts["locks"]):
            assert re.fullmatch("[a-f0-9]{64}", pin)
            assert locks.setdefault((i, combo[i]), pin) == pin
            assert (pin == git["files"][OWNERS[i] + "/package-lock.json"]) == (combo[i] == BASE)
        actual, control = installed[name], npm[name]
        row, delta = actual["target"], actual["outputs"]
        assert actual["observed"] == observations(git["files"], facts["locks"])
        assert row["system"] == MAC and row["inputs_sha256"] == row["plan_sha256"]
        assert re.fullmatch("[0-9a-f]{64}", row["plan_sha256"])
        assert TREE.fullmatch(row["root"]) and row["drv"].endswith(".drv") and TREE.fullmatch(row["drv"][:-4])
        assert actual["direct"] == dict(root=row["root"], drv=row["drv"])
        assert set(delta) == edits(combo) and all(value != base[k] for k, value in delta.items())
        changes[len(delta)] += 1
        paths = base | delta
        check_slots(paths, registry, combo)
        assert len(set(paths.values())) == 32 and paths["app"] == "/nix/store/" + row["root"]
        records = reachable(objects, paths["app"])
        assert {r["path"] for r in records} == set(paths.values()) and digest(records) == row["closure_sha256"]
        for key, path in paths.items():
            entry = objects[path]
            assert path == entry["path"] and path.startswith("/nix/store/")
            assert re.fullmatch("sha256-[A-Za-z0-9+/]{43}=", entry["narHash"])
            assert entry["references"] == sorted(paths[d] for d in edges[key])
            selected = combo if key == "app" else None
            for i, owner in enumerate(OWNERS[:2]):
                if key in (owner, OWNERS[i + 2], owner + "/get-tsconfig", owner + "/tsx"):
                    selected = combo[i]
            assert labels.setdefault((key, selected), path) == path
        targets[row["root"]] = row
        node = dict(lib=[combo[0], "provider@1.0.0", 42], binding=[combo[1], "provider@1.0.1", "2 invoices"],
                    spare="native-darwin@1.0.0")
        assert control["node"] == node
        assert actual["orders"] == control["orders"] == {"lib/binding": node, "binding/lib": node}
        payload = {key: registry.payloads[key][v] for key, v in zip(OWNERS[:2], combo, strict=True)}
        assert actual["oracle"] == control["oracle"] == stamp(dict(payload=payload, result=node))
        assert set(control["ci"]) == set(OWNERS)
        for result in (*control["ci"].values(), actual["install"]):
            assert type(result["code"]) is int and result["code"] == 0
            check_time(result, cores)
            assert type(result["builds"]) is int and result["builds"] == len(result.get("built", []))
        builds.extend(actual["install"]["built"])
    sides = sum(len(set(items)) for items in zip(*keys, strict=True))
    assert len(set(locks.values())) == len(locks) == sides
    assert len(set(labels.values())) == len(labels) == len(objects) == 23 + 4*sides + len(names)
    assert objects.keys() == set(labels.values())
    for key, links in edges.items():
        if key.startswith("report/") and not links:
            twin = "typescript/" + key.removeprefix("report/")
            assert objects[base[key]]["narHash"] == objects[base[twin]]["narHash"]
    if size == 100:
        assert sides == 22 and changes == {0: 1, 5: 20, 9: 80}
    for field in ("tree", "commit"):
        assert len({row[field] for row in git["branches"].values()}) == len(names)
    for field in ("root", "drv", "plan_sha256", "closure_sha256"):
        assert len({r[field] for r in targets.values()}) == len(names)
    return dict(checkouts=len(names), objects=len(objects), nars=len({v["narHash"] for v in objects.values()}),
                references=len(names)*len(edges), ci=sum(len(r["ci"]) for r in npm.values()), builds=len(builds),
                changed=sum(n * count for n, count in changes.items()), changes=dict(changes))
