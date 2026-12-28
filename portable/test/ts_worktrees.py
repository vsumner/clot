"""Hold all linked public-project branches through native, live and frozen verification."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, mkdtemp
from time import perf_counter_ns

from branches import ms, revision
from fixture import ROOT
from linked import git
from live_checks import call
from trials import BLOCK, DAEMON, inventory, measure
from ts_cases import BAR_DECLARATION, FORWARD_OUTPUT, check_branch, edit, forwarding, linked, variants
from ts_checks import compare
from ts_fixture import (BASE_OUTPUT, LAB, LOCK, MEMBERS, MIRROR, Native, PROBE, REV, TOOLS, emitted, expected,
                        identity, invoke, prepare, sha, unmodified, write)
from zones import Experiment

CACHE = Path(__file__).with_name("ts_cache.mjs").resolve()


def parallel(fn, items):
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(fn, items))


def install(run, projects, mode, *, route, change, width=1, inputs=None):
    reads = 5 + 4 * (1 + width)
    tracked = route == "tracked"
    flags = [] if tracked else ["--nix", "--mirror", MIRROR]
    env = dict(run.env, PATH="/no-programs") if tracked else run.env
    args = [*(BLOCK if tracked else DAEMON), run.cli, "install-many", "--" + mode, *flags, *projects.values()]
    out, cost = measure(args, run.work, env, derivations=True)
    results = json.loads(out)["installs"]
    targets = {}
    for (name, root), row in zip(projects.items(), results, strict=True):
        app = root if mode == "live" else (root / ".clot-ci").resolve(strict=True)
        assert row["mode"] == mode and Path(row["app"]) == app and row["route"] == route
        assert row["changed"] is change
        assert row["observations"] in ((inputs,) if inputs is not None else (reads, reads + 1))
        targets[name] = row["target"]
        anchor = run.roots / row["target"]["root"]
        lease = (root / "node_modules").resolve(strict=True).parent / "lease" if mode == "live" else root / ".clot-ci"
        assert os.path.samestat(anchor.lstat(), lease.lstat())
        assert lease.resolve(strict=True) == Path("/nix/store") / anchor.name
    for tree, count in Counter(t["root"] for t in targets.values()).items():
        assert (run.roots / tree).lstat().st_nlink == count + 1
    cost.update(checked=len(targets), changed=sum(r["changed"] for r in results), route=route,
                targets=identity(targets))
    return targets, cost


def cache_probe(work, native, cases, projects):
    rows = [dict(root=str(p), probe=cases[name][2])
            for name, folder in projects.items() for p in (folder, folder / ".clot-ci")]
    result = subprocess.run([*BLOCK, TOOLS / "node", CACHE], cwd=work, env=native.env,
                            input=json.dumps(rows).encode(), capture_output=True, timeout=90)
    if result.returncode:
        raise AssertionError(result.stderr.decode()[-1500:])
    return json.loads(result.stdout)


def checkout_files(projects, cases, outputs, members=MEMBERS, *, edges=None):
    seen = set()
    for name, folder in projects.items():
        for member in members:
            local = folder / "packages" / member
            assert local.resolve(strict=True) == local
            assert (local / "src").resolve(strict=True) == local / "src"
            if edges is None:
                if member != "package-a":
                    assert (local / "node_modules/package-a").resolve(strict=True) == folder / "packages/package-a"
            else:
                for dependency, target in edges[member].items():
                    assert (local / "node_modules" / dependency).resolve(strict=True) == folder / "packages" / target
        files = [k for k in cases[name][1] if k.endswith(".ts")]
        files.extend(outputs[name])
        files.extend("packages/" + m + "/tsconfig.tsbuildinfo" for m in members)
        for key in files:
            path = folder / key
            assert path.resolve(strict=True) == path
            stat = path.lstat()
            token = stat.st_dev, stat.st_ino
            assert stat.st_nlink == 1 and token not in seen
            seen.add(token)
    return len(seen)


def crossed_declaration(run, native, projects, outputs, baseline):
    javascript = {k: v for k, v in baseline.items() if k.endswith(".js")}
    assert len(javascript) == 4
    assert all({k: v for k, v in dist.items() if k.endswith(".js")} == javascript for dist in outputs.values())
    assert len({dist[BAR_DECLARATION] for dist in outputs.values()}) == len(outputs)
    left, right = list(projects.values())[:2]
    file = left / BAR_DECLARATION
    saved = file.read_bytes()
    other = (right / BAR_DECLARATION).read_bytes()
    assert saved != other and len(saved) == len(other)
    try:
        file.write_bytes(other)
        compare(run, left, reject="stale generated output " + BAR_DECLARATION)
        invoke(left, [TOOLS / "node", PROBE, left], native.env, failure="expected TS2322 only")
    finally:
        file.write_bytes(saved)
    assert compare(run, left)["ci"]["artifacts"] == outputs[left.name]
    assert compare(run, right)["ci"]["artifacts"] == outputs[right.name]
    print("Identical JS, distinct downstream declarations. The byte and type checks both rejected a swap.")


def study(cli, work, scratch, size, type_edits):
    clock = perf_counter_ns()
    start, source = inventory(), revision()
    costs = {}
    upstream, archive = prepare()
    base, initial_probe = forwarding(upstream) if type_edits else (upstream, expected())
    native = Native(scratch, upstream, archive)
    reference = write(scratch / "baseline", base)
    native.install(reference, base)
    native.build(reference)
    native.probe(reference, initial_probe)
    original = emitted(reference)
    assert identity(original) == (FORWARD_OUTPUT if type_edits else BASE_OUTPUT)
    cases = variants(upstream, size, type_edits)
    run = Experiment(cli, work)
    projects = linked(work, cases)
    parent = REV
    if type_edits:
        def seed(folder):
            return edit(folder, upstream, base, message="Forward the producer return type")["head"]

        parent, = set(parallel(seed, projects.values()))
    for folder in projects.values():
        unmodified(folder, base)
    first = next(iter(projects.values()))
    first_lease = first / ".clot-ci"
    live, costs["initialLive"] = install(run, projects, "live", route="nix", change=True)
    pinned, costs["initialFrozen"] = install(run, projects, "frozen", route="nix", change=True)
    selectors = {name: os.readlink(p / "node_modules") for name, p in projects.items()}
    assert len(set(selectors.values())) == size
    for rows in (live, pinned):
        assert len({identity(r) for r in rows.values()}) == 1

    def initial(folder):
        native.build(folder)
        assert emitted(folder) == original == emitted(folder / ".clot-ci")

    start_build = perf_counter_ns()
    parallel(initial, projects.values())
    costs["baselineBuildMs"] = ms(start_build)
    initial_proof = compare(run, first)
    assert initial_proof["ci"]["target"] == pinned[first.name] and initial_proof["target"] == live[first.name]
    assert first_lease.resolve().name == pinned[first.name]["root"]
    assert initial_proof["ci"]["artifacts"] == original
    baseline = initial_proof["ci"]["outputs"]
    assert initial_proof["outputs"]["compiler"] == baseline["compiler"]
    print(f"{size} fresh linked worktrees, one lock, one compiler, one initial CI image, {16 * size} matching files.")

    def edited(name):
        folder = projects[name]
        record = edit(folder, base, cases[name][1], parent=parent)
        native.build(folder, force=False)
        call(run, "proof", folder, "--frozen", reject="admission", fast=True)
        assert emitted(folder / ".clot-ci") == original
        assert os.readlink(folder / "node_modules") == selectors[name]
        return record

    names = list(projects)
    rows = {first.name: edited(first.name)}
    native.probe(first, cases[first.name][2])
    assert emitted(first) != original
    for folder in list(projects.values())[1:]:
        unmodified(folder, base)
        assert emitted(folder) == original == emitted(folder / ".clot-ci")
    print(f"First edit changed one live build. Unchanged siblings {size - 1}, unchanged CI images {size}.")
    began = perf_counter_ns()
    rows.update(zip(names[1:], parallel(edited, names[1:]), strict=True))
    costs["otherEditsMs"] = ms(began)
    same, costs["editedLive"] = install(run, projects, "live", route="tracked", change=False)
    assert live == same
    assert all(os.readlink(p / "node_modules") == selectors[k] for k, p in projects.items())

    def control(name):
        _, files, probe = cases[name]
        root = write(scratch / name, files)
        native.install(root, files)
        native.build(root)
        observed = native.probe(root, probe)
        unmodified(root, files)
        dist = emitted(root)
        assert dist == emitted(projects[name])
        return dist, observed

    began = perf_counter_ns()
    controls = dict(zip(names, parallel(control, names), strict=True))
    costs["freshNativeMs"] = ms(began)
    print(f"All {size} fresh pnpm builds and independent declaration probes passed. Live emitted bytes match.")
    frozen, costs["editedFrozen"] = install(run, projects, "frozen", route="nix", change=True)
    assert len({t["root"] for t in frozen.values()}) == size
    print(f"Published {size} distinct frozen roots. Nix logged {costs['editedFrozen']['builds']} builds.")

    def observe(name):
        folder = projects[name]
        profile, files, want = cases[name]
        dist, expected_probe = controls[name]
        proof = compare(run, folder)
        ci = proof["ci"]
        assert proof["target"] == live[name] and ci["target"] == frozen[name]
        assert proof["outputs"] == initial_proof["outputs"]
        assert ci["outputs"]["compiler"] == baseline["compiler"]
        assert (ci["outputs"]["package-a"] == baseline["package-a"]) == (profile == "consumer")
        assert ci["outputs"]["package-b"] == ci["outputs"]["root"] != baseline["package-b"]
        slot = "compile:package-b"
        assert (ci["outputs"][slot] == baseline[slot]) == (profile == "implementation")
        observations = {item["key"]: item["digest"] for item in proof["observed"] if item["present"]}
        assert observations == {k: sha(v) for k, v in files.items() if k not in ("README.md", ".gitignore")}
        assert observations["pnpm-lock.yaml"] == LOCK
        assert check_branch(folder, base, files, parent=parent) == rows[name]
        artifact_hashes = {"pnpm": identity(dist)}
        for key, path in (("live", folder), ("ci", folder / ".clot-ci")):
            output = emitted(path)
            assert output == ci["artifacts"] == dist
            assert native.probe(path, want) == expected_probe
            artifact_hashes[key] = identity(output)
        deltas = {k: v for k, v in dist.items() if original.get(k) != v}
        return dict(**rows[name], profile=profile, observed=identity(proof["observed"]), hashes=artifact_hashes,
                    changedOutputs=deltas, probe=expected_probe, ci=ci["target"], outputs=ci["outputs"])

    began = perf_counter_ns()
    records = dict(zip(names, parallel(observe, names), strict=True))
    costs["allProofsMs"] = ms(began)
    for field in ("head", "tree", "observed"):
        assert len({row[field] for row in records.values()}) == size
    assert len({row["hashes"]["ci"] for row in records.values()}) == size
    assert len({row["outputs"]["package-b"] for row in records.values()}) == size
    outputs = {k: v[0] for k, v in controls.items()}
    if type_edits:
        crossed_declaration(run, native, projects, outputs, original)
    writable = checkout_files(projects, cases, outputs)
    cache = cache_probe(work, native, cases, projects)
    assert cache["loads"] == 4 * size and cache["consumers"] == 2 * size
    assert cache["producers"] == size + len({r["outputs"]["package-a"] for r in records.values()})
    print(f"All comparisons passed. {writable} isolated writable files, {cache['loads']} shared-process loads.")

    replay = []
    for i in range(5):
        for mode, wanted in (("live", live), ("frozen", frozen)):
            for route in (("tracked", "nix") if i % 2 == 0 else ("nix", "tracked")):
                result, cost = install(run, projects, mode, route=route, change=False)
                assert result == wanted and cost["builds"] == 0
                replay.append(dict(mode=mode, trial=i + 1, **cost))
    assert all(os.readlink(p / "node_modules") == selectors[k] for k, p in projects.items())
    assert all(emitted(p) == emitted(p / ".clot-ci") == outputs[k] for k, p in projects.items())
    assert call(run, "prune", fast=True)["unregistered"] == [pinned[first.name]["root"]]
    assert {p.name for p in run.roots.iterdir() if p.is_symlink()} == {
        row["root"] for row in [*live.values(), *frozen.values()]}
    listing = git(work / "project.git", "worktree", "list", "--porcelain").decode().splitlines()
    assert {Path(line[9:]) for line in listing if line.startswith("worktree ")} == {
        work / "project.git", *projects.values()}
    assert revision() == source
    costs["qualificationMs"] = ms(clock)
    print(f"{size} branches still present. Five alternating replays per mode and route preserved every target.")
    return dict(schema=2, size=size, source=source, cli=str(cli), upstream=REV, lock=LOCK, start=start, end=inventory(),
                **(dict(forwardingParent=parent, crossedDeclarationRejected=True) if type_edits else {}),
                pnpm=native.pnpm, node=native.node, workers=4, live=initial_proof["target"],
                initial=initial_proof["ci"], writable=writable, cache=cache, records=records, costs=costs, replay=replay)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--size", type=int, choices=(2, 16, 100), required=True)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--type-edits", action="store_true", help="hold JS constant and vary downstream declarations")
    args = parser.parse_args()
    prefix = "types" if args.type_edits else "ts"
    with TemporaryDirectory(dir=LAB, suffix=".noindex") as temp:
        scratch = Path(temp).resolve()
        if args.keep:
            work = Path(mkdtemp(dir=LAB, prefix=f"{prefix}-{args.size}-", suffix=".noindex")).resolve()
            print(f"Keeping {work}")
            subprocess.run(["nix", "build", "--offline", "--no-substitute", "--out-link", work / "review-tools",
                            "-f", ROOT / "portable/tools.nix"], check=True, timeout=90)
            assert (work / "review-tools/clot/bin/clot").samefile(args.cli)
        else:
            work = scratch / "work"
            work.mkdir()
        result = study(args.cli.resolve(strict=True), work, scratch, args.size, args.type_edits)
        from ts_results import read, same_workload, validate
        same_workload(result, read(prefix, args.size))
        if not result["source"]["dirty"]:
            counts = validate(result, args.size, args.type_edits)
            print(f"{counts['compilations']} active consumer compilation paths, {counts['reused']} reused the seed.")
        raw = json.dumps(result, indent=2) + "\n"
        if args.keep:
            (work / "result.json").write_text(raw)
        (LAB / "split").mkdir(exist_ok=True)
        (LAB / "split" / f"{prefix}-{args.size}.json").write_text(raw)
        print(f"PASS  {args.size} branches  {identity(result)}")
