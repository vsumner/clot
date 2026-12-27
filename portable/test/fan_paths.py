"""Reconcile actual store links, exact TypeScript inputs and the native output inventory."""
import json
from pathlib import Path

from ts_fixture import emitted, identity, sha


def paths(tree, readers, split):
    def owner(path, suffix):
        real = path.resolve(strict=True)
        assert real.name.partition("-")[2] == "clot-" + suffix and real.parent == tree.parent
        return str(real)

    compiler = owner(tree / "node_modules/typescript", "pkg-typescript-5.8.3")
    producer = (tree / "packages/package-a").resolve(strict=True)
    result = dict(root=str(tree), compiler=compiler)
    result["package-a"] = owner(producer.parents[1], "zone-package-a")
    assert producer == Path(result["package-a"]) / "packages/package-a"
    for name in readers:
        member = (tree / "packages" / name).resolve(strict=True)
        assert (member / "node_modules/package-a").resolve(strict=True) == producer
        if split:
            result[name] = str(tree)
            result["compile:" + name] = owner(tree / ".clot-compile" / name, "ts-compile-" + name)
        else:
            result[name] = owner(member.parents[1], "zone-" + name)
        assert member == Path(result[name]) / "packages" / name
    return result


def inputs(name, files, outputs):
    relevant = {k: sha(v) for k, v in files.items() if k == "tsconfig.base.json"
                or k.startswith("packages/" + name + "/")
                or k in ("packages/package-a/package.json", "packages/package-a/tsconfig.json")}
    relevant.update((k, v) for k, v in outputs.items() if k.startswith("packages/package-a/") and k.endswith(".d.ts"))
    return relevant


def verify(batch, split, projects, initial, oracle, *, source_key=False):
    reuse = split and not source_key
    prefix = "compile:" if split else ""
    previous = {name: initial[prefix + name] for name in batch.readers}
    locations, keys, slots, dist = {}, {}, {}, {}

    def observe(outputs, files, places):
        for member in batch.readers:
            compiled = places[prefix + member]
            reads = inputs(member, files, outputs)
            if split:
                assert json.loads((Path(compiled) / "inputs.json").read_bytes()) == reads
            key = identity([places["compiler"], reads, None if reuse else places["package-a"]])
            assert keys.setdefault(key, compiled) == compiled and slots.setdefault(compiled, key) == key

    observe(oracle["original"], batch.base, initial)
    for name, path in projects.items():
        tree = (path / ".clot-ci").resolve(strict=True)
        profile, files, _ = batch.cases[name]
        output = dist[name] = emitted(tree, batch.members)
        assert output == oracle["original"] | oracle["edits"][name]
        current = locations[name] = paths(tree, batch.readers, split)
        assert current["compiler"] == initial["compiler"] and current["root"] != initial["root"]
        assert (current["package-a"] == initial["package-a"]) == (profile == "consumer")
        for member, old in previous.items():
            reused = (reuse and profile == "implementation") or (profile == "consumer" and member != "package-b")
            assert (current[prefix + member] == old) == reused
        observe(output, files, current)
    assert identity(dist) == oracle["emitted"]
    roots = {row["root"] for row in locations.values()}
    producers = {row["package-a"] for row in locations.values()}
    active = {row[prefix + member] for row in locations.values() for member in batch.readers}
    new_a = producers - {initial["package-a"]}
    new_readers = active - set(previous.values())
    assert len(roots) == batch.size
    stats = dict(roots=len(roots), producerPaths=identity({k: v["package-a"] for k, v in locations.items()}),
                 compiler=Path(initial["compiler"]).name, slots=len(active), producers=len(producers),
                 newA=len(new_a), newConsumers=len(new_readers), files=sum(map(len, dist.values())),
                 declarations=sum(k.endswith(".d.ts") for files in dist.values() for k in files))
    return locations, stats, roots | new_a | new_readers


def closure(batch, split, live, targets, locations):
    from unified_results import check_store
    sizes = {}

    def audit(entries, recipes, info):
        sizes.update((k, row["narSize"]) for k, row in info.items())
        assert min(sizes.values()) > 0
        for name, outputs in locations.items():
            root = Path(outputs["root"])
            solution, = json.loads((root / ".clot-plan.json").read_bytes())["solution"]
            assert solution["mode"] == "frozen" and solution["upstream"] == batch.lock
            reads = {k: sha(v) for k, v in batch.cases[name][1].items() if k not in ("README.md", ".gitignore")}
            assert solution["files"] == [dict(key=k, digest=v, present=True) for k, v in sorted(reads.items())]
            if not split:
                assert not solution.get("compilations")
                continue
            runtime = entries[str(root)]
            assert runtime["args"][-1] == "bind"
            assert json.loads(runtime["env"]["projects"]) == {"package-a": outputs["package-a"]}
            assert json.loads(runtime["env"]["compiled"]) == {m: outputs["compile:" + m] for m in batch.readers}
            drvs = {Path(recipes[path]).name for path in set(outputs.values()) - {str(root)}}
            assert drvs <= runtime["inputs"]["drvs"].keys()
            for member in batch.readers:
                artifact = Path(outputs["compile:" + member])
                build = entries[str(artifact)]
                assert build["args"][-1] == "compile" and not info[str(artifact)]["references"]
                assert build["env"]["compiler"] == outputs["compiler"]
                assert json.loads(build["env"]["links"]) == ["package-a"]
                tool = Path(recipes[outputs["compiler"]]).name
                deps = set(build["inputs"]["drvs"])
                assert tool in deps and len(deps) == 3
                assert {k.split("-")[1] for k in deps - {tool}} == {"nodejs", "python3"}
                packet = Path(build["env"]["packet"])
                assert set(build["inputs"]["srcs"]) == {packet.name, Path(build["args"][1]).name}
                files = json.loads(packet.read_bytes())
                expected = json.loads((artifact / "inputs.json").read_bytes())
                assert {k: sha(v.encode()) for k, v in files.items()} == expected

    info, covers = check_store({r["root"]: r for r in (live, *targets.values())}, inspect=audit)
    compiler, = {v["compiler"] for v in locations.values()}
    assert covers[live["root"]] == {"/nix/store/" + live["root"], compiler}
    for name, row in targets.items():
        assert covers[row["root"]] == set(locations[name].values())
    return dict(paths=len(info), narBytes=sum(sizes.values()), sharedBytes=sum(sizes[p] for p in covers[live["root"]]),
                inventory=identity(sizes))
