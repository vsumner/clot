import argparse
import contextlib
import csv
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

from bench import measure
from evaluation import expression
from install import DENY
from isolated import release
from layers import fixture, inputs
from plans import POLICY, invoke
from proof import inspect
from recovery import command
from reference import LOCKS, ROOT, check_tree, command as native, encode, environment, run, seed
from store import LocalStore, NIX, STORE

STEPS = ("warm", "manifest", "lock")
SCENARIO = "layers-limit"


def edit(project, case, adapter, step, index):
    if step == "manifest":
        data = json.loads((case / "package.json").read_bytes())
        data["description"] = f"metadata {index:04}"
        (project / "package.json").write_bytes(encode(data))
    elif step == "lock":
        lock = LOCKS[adapter]
        (project / lock).write_bytes((case / lock).read_bytes() + b"\n" * (1 + index))


def upstream(case, adapter, step):
    project = case / "reference" / step / adapter
    seed(project, adapter, ".", fixtures=case)
    files = ("package.json", LOCKS[adapter])
    edit(project, case, adapter, step, 0)
    frozen = [(project / name).read_bytes() for name in files]
    env = environment(case / "home")
    run([*DENY, *native(adapter, True)], project, env)
    assert frozen == [(project / name).read_bytes() for name in files]
    return check_tree(project, SCENARIO, env)


def observe(store, trace, project, adapter, mirror, binary, expected, builds, warm):
    files = [project / name for name in ("package.json", LOCKS[adapter], adapter + ".plan.json")] + [POLICY]
    frozen = [p.read_bytes() for p in files]
    plan = invoke(binary, adapter, project)
    assert plan.returncode == 0 and plan.stdout == frozen[2]
    trace.write_bytes(b"")
    sample = measure(command(binary, project, adapter, mirror), project, store.env)
    calls = trace.read_text().splitlines()
    assert calls == (["nix"] if warm else ["nix", "nix-store"]), calls
    assert sample["builds"] == builds and frozen == [p.read_bytes() for p in files], (sample, builds)
    tree = (project / "node_modules").resolve(strict=True).parent
    assert tree.parent == store.store and (tree / "package.json").read_bytes() == frozen[0]
    assert (tree / "clot-plan.json").read_bytes() == frozen[2]
    recipe = store.call(STORE, "--query", "--deriver", tree)
    query = expression(project, adapter, binary, mirror)
    if warm:
        query.extend(["--argstr", "expected", tree])
    start = time.perf_counter_ns()
    declared = store.call(NIX, "--offline", "eval", "--raw", *query, "drvPath")
    elapsed = round((time.perf_counter_ns() - start) / 1e6, 3)
    assert recipe == declared and recipe.endswith(".drv")
    assert expected == check_tree(project, SCENARIO, store.env)
    proof = inspect(project, env=store.env, binary=binary)
    receipt = json.loads(proof)
    assert receipt["root"] == tree.name and receipt["adapter"] == adapter
    assert len(receipt["instances"]) == 128 and len(receipt["roots"]) == 123
    assert all(item["entry"] == "index.js" for item in receipt["instances"])
    paths = sorted(item["path"] for item in receipt["instances"])
    assert len(set(paths)) == 128
    assert {store.store / p for p in paths} == store.closure(tree) - {tree}
    sample.update(calls=len(calls), eval_ms=elapsed, root=tree.name, recipe=Path(recipe).name,
                  nar_hash=receipt["nar_hash"], packages=hashlib.sha256(encode(paths)).hexdigest(),
                  proof=hashlib.sha256(proof.encode()).hexdigest())
    return receipt, sample


def benchmark(store, rounds):
    trace = store.root / "trace"
    binary = release(store, trace) / "bin/clot"
    case = store.root / "fixture"
    mirror = fixture(case, binary=binary, limit=True)
    reference = check_tree(case / "offline/npm", SCENARIO, store.env)
    jobs = [(adapter, step) for adapter in LOCKS for step in STEPS]
    baseline, last, outputs, recipes = {}, {}, set(), {}
    for adapter, step in jobs:
        if step != "warm":
            assert upstream(case, adapter, step) == reference
        project = store.root / adapter / step
        inputs(project, case, adapter)
        builds = 0 if adapter in baseline else 1 if baseline else 129
        receipt, sample = observe(store, trace, project, adapter, mirror, binary, reference, builds, False)
        assert baseline.setdefault(adapter, receipt) == receipt
        last[adapter, step] = receipt
        assert recipes.setdefault(receipt["root"], sample["recipe"]) == sample["recipe"]
        outputs.add(sample["packages"])
        print("setup", adapter, step, builds, sample["root"], file=sys.stderr)
    assert len(outputs) == 1
    samples = []
    for i in range(rounds):
        offset = i % len(jobs)
        for job in jobs[offset:] + jobs[:offset]:
            adapter, step = job
            project = store.root / adapter / step
            live = project / "node_modules"
            inode = live.lstat().st_ino
            edit(project, case, adapter, step, i)
            warm = step == "warm"
            prior = last[job]
            receipt, sample = observe(store, trace, project, adapter, mirror, binary, reference, int(not warm), warm)
            assert (live.lstat().st_ino == inode) == warm
            assert (receipt["root"] == prior["root"]) == warm
            assert (receipt["nar_hash"] != prior["nar_hash"]) == (step == "manifest")
            assert receipt["roots"] == prior["roots"] and receipt["instances"] == prior["instances"]
            assert sample["packages"] in outputs
            assert (sample["root"] in recipes) == warm
            assert recipes.setdefault(sample["root"], sample["recipe"]) == sample["recipe"]
            diff = json.loads(inspect(project, "diff", prior["root"], env=store.env, binary=binary))
            assert diff["root_bytes_changed"] == (step == "manifest")
            assert not any(diff[key] for key in ("added", "removed", "bindings", "replaced"))
            assert len(diff["reused"]) == len(diff["reused_paths"]) == 128
            last[job] = receipt
            samples.append(dict(round=i, adapter=adapter, step=step, **sample))
    for adapter, step in jobs:
        group = [s for s in samples if (s["adapter"], s["step"]) == (adapter, step)]
        times = [s["ms"] for s in group]
        assert len(times) == rounds
        print(adapter, step, statistics.median(times), min(times), max(times), file=sys.stderr)
    for adapter in LOCKS:
        project = store.root / adapter / "manifest"
        manifest = project / "package.json"
        data = json.loads(manifest.read_bytes())
        data["dependencies"]["clot-entry-00"] = "1.0.1"
        manifest.write_bytes(encode(data))
        trace.write_bytes(b"")
        result = subprocess.run(command(binary, project, adapter, mirror), cwd=project, env=store.env,
                                capture_output=True, timeout=10)
        assert result.returncode == 2 and b"stale" in result.stderr and not result.stdout
        assert not trace.read_bytes() and manifest.read_bytes() == encode(data)
        assert json.loads(inspect(project, env=store.env, binary=binary)) == last[adapter, "manifest"]
        assert reference == check_tree(project, SCENARIO, store.env)
        print(adapter, "rejected stale manifest without starting Nix", file=sys.stderr)
    assert len(recipes) == 3 + 6 * rounds and len(set(recipes.values())) == len(recipes)
    print("passed", len(samples), "errors 0", file=sys.stderr)
    return samples


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check manifest and lock observations at the supported limit.")
    parser.add_argument("--rounds", type=int, default=9)
    args = parser.parse_args()
    if not __debug__ or not 1 <= args.rounds <= 99:
        parser.error("use 1 to 99 rounds and run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        with contextlib.redirect_stdout(sys.stderr):
            rows = benchmark(LocalStore(Path(folder)), args.rounds)
    writer = csv.DictWriter(sys.stdout, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
