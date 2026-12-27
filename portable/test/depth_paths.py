"""Reconstruct compiler input sets from the independent native files and inspect actual outputs."""
import json
from pathlib import Path

from depth_fixture import PINS
from depth_native import check_edges
from ts_fixture import emitted, identity, sha

TOOLS = ("compiler", "compiler:@types/node", "compiler:undici-types")
CLOSURE = {"utils": [], "core": ["utils"], "dom": ["core", "utils"],
           "heavy": ["core", "dom", "utils"], "light": ["core", "dom", "utils"]}


def stages(batch, layered):
    return {name: CLOSURE[name] for name in batch.members if layered and CLOSURE[name]}


def paths(tree, batch, layered):
    def pin(path, label):
        target = path.resolve(strict=True)
        assert target.parent == tree.parent and target.name.partition("-")[2] == "clot-" + label
        return str(target)

    root = tree / "node_modules"
    compiler = pin(root / "typescript", "pkg-typescript-5.6.3")
    types = pin(root / "@types/node", "pkg-types-node-20.10.6")
    undici = pin(Path(types) / "node_modules/undici-types", "pkg-undici-types-5.26.5")
    owners = dict(zip(TOOLS, (compiler, types, undici), strict=True), root=str(tree))
    compiled = stages(batch, layered)
    for name in batch.members:
        location = (tree / "packages" / name).resolve(strict=True)
        if name in compiled:
            owners["compile:" + name] = pin(tree / ".clot-compile" / name, "ts-compile-" + name)
            owners[name] = str(tree)
        else:
            owners[name] = pin(location.parents[1], "zone-" + name)
        assert location == Path(owners[name]) / "packages" / name
    check_edges(tree, batch.edges)
    assert len(set(owners.values())) == 4 + len(batch.members)
    return owners


def reads(name, files, artifacts, layered):
    keys = {k: sha(v) for k, v in files.items() if k.startswith(f"packages/{name}/") or k == "tsconfig.base.json"}
    if not layered or not CLOSURE[name]:
        keys["package.json"] = sha(files["package.json"])
    for dep in CLOSURE[name]:
        prefix = f"packages/{dep}/"
        keys.update({k: sha(v) for k, v in files.items() if k.startswith(prefix)
                     and (not layered or k.endswith(".json"))})
        if layered:
            keys.update({k: v for k, v in artifacts.items() if k.startswith(prefix) and k.endswith(".d.ts")})
    return keys


def plan(product, batch, files, layered, live=False):
    zones = {z["id"]: z for z in product["zones"]}
    assert set(zones) == {"compiler", "root", *batch.members} and len(zones) == len(product["zones"])
    expected = {name: {"@floating-ui/" + dep: dep for dep in deps} for name, deps in batch.edges.items()}
    assert {k: {e["name"]: e["target"] for e in z["imports"]} for k, z in zones.items()} == {
        "compiler": {}, "root": {"typescript": "compiler"}, **expected}
    spec, = product["solution"]
    expected_stages = stages(batch, layered and not live)
    assert spec.get("compilations", []) == [dict(consumer=k, providers=v) for k, v in expected_stages.items()]
    assert spec["mode"] == ("live" if live else "frozen") and spec["upstream"] == sha(files["pnpm-lock.yaml"])
    assert spec["config"] == sha(files["pnpm-workspace.yaml"])
    assert spec["files"] == [dict(key=k, digest=sha(v), present=True) for k, v in sorted(files.items())
                             if not (live and k.endswith(".ts"))]
    assert zones["compiler"]["packages"]["archives"] == [
        dict(name=k, version=v, integrity=i) for k, (v, i) in PINS.items() if k != "pnpm"]


def slot(name, layered):
    return "compile:" + name if layered and CLOSURE[name] else name


def verify(batch, layered, projects, initial, oracle, *, force=None):
    seen, reverse, locations, digests = {}, {}, {}, {}
    compiled = stages(batch, layered)

    def check(keys, files, output):
        for member in batch.members:
            target = keys[slot(member, layered)]
            inputs = reads(member, files, output, layered)
            if member in compiled:
                assert json.loads((Path(target) / "inputs.json").read_bytes()) == inputs
            if member in compiled and force in (member, "all"):
                from depth_control import source_key
                inputs["forced"] = source_key(files, member)
            stamp = identity([member, [keys[k] for k in TOOLS], inputs])
            assert seen.setdefault(stamp, target) == target and reverse.setdefault(target, stamp) == stamp

    check(initial, batch.base, oracle["original"])
    for name, path in projects.items():
        tree = (path / ".clot-ci").resolve(strict=True)
        _, files, _ = batch.cases[name]
        plan(json.loads((tree / ".clot-plan.json").read_bytes()), batch, files, layered)
        output = emitted(tree, batch.members)
        assert output == oracle["original"] | oracle["edits"][name]
        digests[name] = identity(output)
        current = locations[name] = paths(tree, batch, layered)
        assert all(current[k] == initial[k] for k in TOOLS)
        check(current, files, output)

    roots = {v["root"] for v in locations.values()}
    assert len(roots) == batch.size and initial["root"] not in roots
    added = set.union(*(set(r.values()) for r in locations.values())) - set(initial.values())
    counts = {m: len({r[slot(m, layered)] for r in locations.values()} - {initial[slot(m, layered)]})
              for m in batch.members}
    assert len(added) == batch.size + sum(counts.values())
    stats = dict(new=counts, files=len(oracle["original"]) * batch.size, outputs=identity(digests),
                 tools={k: Path(initial[k]).name for k in TOOLS},
                 producers=identity({k: r["utils"] for k, r in locations.items()}),
                 trees=identity({k: v["root"] for k, v in locations.items()}))
    return locations, stats, added


def store_audit(batch, layered, live, frozen, locations):
    from unified_results import check_store

    sizes, definitions = {}, {}

    def inspect(entries, recipes, info):
        sizes.update((k, v["narSize"]) for k, v in info.items())
        for name, places in locations.items():
            tree = entries[places["root"]]
            assert tree["args"][-1] == ("bind" if layered else "solution")
            env = tree["env"]
            assert json.loads(env["projects"]) == {m: places[m] for m in batch.members if m not in stages(batch, layered)}
            if layered:
                assert json.loads(env["compiled"]) == {m: places["compile:" + m] for m in stages(batch, True)}
            tool_inputs = {Path(recipes[places[k]]).name for k in TOOLS}
            for member in batch.members:
                location = places[slot(member, layered)]
                build = entries[location]
                inputs = build["env"]
                assert [inputs[k] for k in ("compiler", "ambient", "undici")] == [places[k] for k in TOOLS]
                drvs = set(build["inputs"]["drvs"])
                expected = set(tool_inputs)
                if member in stages(batch, layered):
                    assert build["args"][-1] == "compile" and not info[location]["references"]
                    assert json.loads(inputs["links"]) == batch.edges[member]
                    packet = json.loads(Path(inputs["packet"]).read_bytes())
                    assert {k: sha(v.encode()) for k, v in packet.items()} == json.loads(
                        (Path(location) / "inputs.json").read_bytes())
                else:
                    assert build["args"][-1] == "member"
                    expected.update(Path(recipes[places[dep]]).name for dep in CLOSURE[member])
                assert expected <= drvs and {k.split("-")[1] for k in drvs - expected} == {"nodejs", "python3"}
                assert len(drvs) == len(expected) + 2
                definitions[location] = Path(recipes[location]).name

    info, covers = check_store({r["root"]: r for r in (live, *frozen.values())}, inspect=inspect)
    sample = next(iter(locations.values()))
    assert covers[live["root"]] == {"/nix/store/" + live["root"], *(sample[k] for k in TOOLS)}
    for name, row in frozen.items():
        assert covers[row["root"]] == set(locations[name].values())
    return dict(paths=len(info), narBytes=sum(sizes.values()), toolsBytes=sum(sizes[sample[k]] for k in TOOLS),
                projects=len(definitions), derivations=identity(definitions), inventory=identity(sizes))
