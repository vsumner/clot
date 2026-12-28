"""Alternate full and declaration-based installs in fresh private stores at the same path."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory

from branch_builds import produced
from branches import revision
from fixture import ROOT, host
from isolated import Scratch
from trials import BLOCK, measure
from ts_cases import edit, forwarding, linked, variants
from ts_fixture import MIRROR, REV, TOOLS, emitted, identity, prepare
from ts_results import read, validate
from ts_worktrees import CACHE, parallel


def install(store, run, projects, before, *, profile=False):
    args = [run.cli, "install-many", "--frozen", "--nix", "--mirror", MIRROR, *projects.values()]
    if profile:
        from branch_profile import TRACE
        args = [sys.executable, "-ISB", "-c", TRACE, *args]
    load = os.getloadavg()
    out, cost = measure(args, run.work, run.env, derivations=True)
    cost.update(load=load, endLoad=os.getloadavg())
    current = produced(store)
    assert before.items() <= current.items()
    added = set(current) - set(before)
    logged = cost.pop("built")
    assert sorted(logged) == sorted(Path(current[p]).name for p in added), (len(logged), len(added))
    result = json.loads(out)
    if profile:
        cost["spans"] = result["spans"]
        result = result["result"]
        assert cost["spans"]["publish"]["calls"] == len(projects)
    targets = {}
    for (name, project), row in zip(projects.items(), result["installs"], strict=True):
        assert row["mode"] == "frozen" and row["route"] == "nix" and row["changed"] is True
        target = targets[name] = row["target"]
        lease = project / ".clot-ci"
        assert os.path.samestat(lease.lstat(), (run.roots / target["root"]).lstat())
        tree = lease.resolve(strict=True)
        assert str(tree) == row["app"] and tree == run.work / "store" / target["root"]
        assert str(tree) in added and current[str(tree)] == str(tree.parent / target["drv"])
    cost.update(checked=len(targets), targets=identity(targets), derivations=identity(sorted(logged)))
    return current, cost


def binding(tree, split):
    a = (tree / "packages/package-a").resolve(strict=True)
    b = (tree / "packages/package-b").resolve(strict=True)
    link = b / "node_modules/package-a"
    assert link.is_symlink() and link.resolve(strict=True) == a
    assert a == a.parents[1] / "packages/package-a" and a.parents[1].name.endswith("-clot-zone-package-a")
    if split:
        compile_link = tree / ".clot-compile/package-b"
        assert b == tree / "packages/package-b" and compile_link.is_symlink()
        compilation = compile_link.resolve(strict=True)
        assert compilation.name.endswith("-clot-ts-compile-package-b")
    else:
        compilation = b.parents[1]
        assert b == compilation / "packages/package-b" and compilation.name.endswith("-clot-zone-package-b")
    assert compilation.parent == a.parents[1].parent == tree.parent
    return str(a.parents[1]), str(compilation)


def trial(root, cli, split, upstream, base, cases, oracle, trace):
    store = Scratch(root)
    run = store.driver(cli, baseline=not split)
    run.env["NIX_CONFIG"] += "\nmax-jobs = 4\ncores = 1"
    assert not produced(store)
    projects = linked(root, cases)
    parent = oracle.get("forwardingParent", REV)
    if parent != REV:
        def seed(path):
            return edit(path, upstream, base, message="Forward the producer return type")["head"]

        assert set(parallel(seed, projects.values())) == {parent}
    seeded, initial = install(store, run, projects, {})
    common, = {(p / ".clot-ci").resolve(strict=True) for p in projects.values()}
    assert emitted(common) == oracle["initial"]["artifacts"]
    old_a, old_b = binding(common, split)

    def apply(name):
        row = oracle["records"][name]
        change = edit(projects[name], base, cases[name][1], parent=parent)
        assert change == {field: row[field] for field in change}

    parallel(apply, projects)
    current, cost = install(store, run, projects, seeded, profile=trace)
    roots, producers, compiles, rows = set(), set(), set(), []
    files = 0
    for name, path in projects.items():
        tree = (path / ".clot-ci").resolve(strict=True)
        profile, _, probe = cases[name]
        record = oracle["records"][name]
        assert record["probe"] == probe
        actual = emitted(tree)
        assert actual == oracle["initial"]["artifacts"] | record["changedOutputs"]
        assert identity(actual) == record["hashes"]["pnpm"]
        files += len(actual)
        a, b = binding(tree, split)
        assert (a == old_a) == (profile == "consumer")
        assert (b == old_b) == (split and profile == "implementation")
        roots.add(str(tree))
        producers.add(a)
        compiles.add(b)
        rows.append(dict(root=str(tree), probe=probe))
    assert len(roots) == len(cases)
    new_a = producers - {old_a}
    new_b = compiles - {old_b}
    assert len(new_a) == sum(profile != "consumer" for profile, _, _ in cases.values())
    assert len(new_b) == sum(not split or profile != "implementation" for profile, _, _ in cases.values())
    added = set(current) - set(seeded)
    bound = roots | new_a | new_b
    assert bound <= added and len(added - bound) == int(split)
    assert all(p.endswith("-clot-zones-tree") for p in added - bound)
    result = subprocess.run([*BLOCK, TOOLS / "node", CACHE], input=json.dumps(rows).encode(),
                            cwd=root, env=run.env, capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr[-1500:]
    assert json.loads(result.stdout) == dict(consumers=len(cases), producers=len(producers), loads=2 * len(cases))
    store.validate()
    return dict(seed=initial, edits=cost, files=files, roots=len(roots), newA=len(new_a), newB=len(new_b),
                indexes=len(added - bound), runtimeLoads=2 * len(cases), producerPaths=identity(sorted(producers)))


def compare(args):
    source = revision()
    assert host() == "aarch64-darwin" and (args.trials == 1 or not (source["dirty"] or args.profile))
    oracle = read("types" if args.type_edits else "ts", args.size)
    validate(oracle, args.size, args.type_edits)
    upstream, _ = prepare()
    base = forwarding(upstream)[0] if args.type_edits else upstream
    cases = variants(upstream, args.size, args.type_edits)
    tools = {"direct": args.baseline.resolve(strict=True), "split": args.cli.resolve(strict=True)}
    assert str(tools["direct"]) == oracle["cli"] and tools["direct"] != tools["split"]
    samples, signatures = [], {}
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as temp:
        root = Path(temp)
        for i in range(args.trials):
            for arm in (reversed(tools) if i % 2 else tools):
                row = trial(root, tools[arm], arm == "split", upstream, base, cases, oracle, args.profile)
                signature = tuple((row[k]["targets"], row[k]["derivations"]) for k in ("seed", "edits"))
                assert signatures.setdefault(arm, signature) == signature
                samples.append(dict(pair=i + 1, arm=arm, **row))
                print(i + 1, arm, row["edits"]["ms"], "ms", row["newA"], "A", row["newB"], "B",
                      file=sys.stderr, flush=True)
                with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as retired:
                    root.rename(Path(retired) / "used")
                    root.mkdir(mode=0o700)
            assert samples[-1]["producerPaths"] == samples[-2]["producerPaths"]
    assert revision() == source
    times = {}
    for arm in tools:
        values = [row["edits"]["ms"] for row in samples if row["arm"] == arm]
        times[arm] = dict(n=len(values), median=median(values), low=min(values), high=max(values))
    pairs = [dict((row["arm"], row["edits"]["ms"]) for row in samples if row["pair"] == pair)
             for pair in range(1, args.trials + 1)]
    diffs = [round(pair["split"] - pair["direct"], 3) for pair in pairs]
    return dict(source=source, tools={k: str(v) for k, v in tools.items()}, oracle=identity(oracle),
                size=args.size, typeEdits=args.type_edits, jobs=4, coresPerJob=1, cores=os.cpu_count(),
                store="fresh local", profiled=args.profile, samples=samples, editedMs=times, splitMinusDirectMs=diffs)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--size", type=int, choices=(2, 16, 100), required=True)
    parser.add_argument("--trials", type=int, choices=(1, 5), required=True)
    parser.add_argument("--type-edits", action="store_true")
    parser.add_argument("--profile", action="store_true", help="trace the edited CLI in a separate one-pair run")
    args = parser.parse_args()
    data = compare(args)
    base = ROOT / ".lab/portable/split"
    base.mkdir(exist_ok=True)
    label = "profile" if args.profile else "pairs"
    out = base / f"{label}-{'types' if args.type_edits else 'ts'}-{args.size}-{args.trials}.json"
    out.write_text(json.dumps(data, indent=2) + "\n")
    print("PASS", out.name, identity(data))
