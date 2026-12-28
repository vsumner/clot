import argparse
import contextlib
import csv
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

from bench import linked_worktree, measure
from evaluation import expression
from isolated import release
from layers import fixture, inputs
from plans import POLICY, invoke
from proof import inspect
from recovery import command
from reference import LOCKS, ROOT, check_tree, run
from store import LocalStore, NIX, STORE


def timed(call):
    start = time.perf_counter_ns()
    result = call()
    return result, round((time.perf_counter_ns() - start) / 1e6, 3)


def trial(store, binary, trace, case, adapter, mirror, rounds, record=None):
    folder = store.root / case / adapter
    original = folder / "original"
    files = inputs(original, mirror.parent, adapter)
    frozen = [(original / name).read_bytes() for name in files] + [POLICY.read_bytes()]
    linked_worktree(original, folder / "0-ordinary", files, store.env)
    prepared = measure(command(binary, original, adapter, mirror), original, store.env)
    reference = inspect(original, binary=binary, env=store.env)
    name = json.loads(reference)["root"]
    tree = store.store / name
    assert (original / "node_modules").resolve(strict=True).parent == tree
    assert check_tree(original, case, store.env) == check_tree(mirror.parent / "offline" / adapter, case, store.env)
    recipe = store.call(STORE, "--query", "--deriver", tree)
    assert recipe.endswith(".drv")
    count = len(store.closure(tree)) - 1
    assert count == (17 if case == "layers" else 128)
    if record is not None:
        record(original, adapter, mirror, tree, recipe, reference, count, prepared)
    samples = []
    for i in range(rounds):
        receipt, proof_ms = timed(lambda: inspect(original, binary=binary, env=store.env))
        link, link_ms = timed(lambda: run(["/usr/bin/readlink", original / "node_modules"], original, store.env))
        assert receipt == reference and link == f".clot/roots/{name}/node_modules"
        for variant in ("ordinary", "pinned")[::(-1 if i % 2 else 1)]:
            pinned = variant == "pinned"
            work = folder / f"{i}-{variant}"
            if not work.exists():
                run(["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "-q", "--detach", work, "HEAD"],
                    original, store.env)
            live = work / "node_modules"
            assert (work / ".git").is_file() and not (work / ".clot").exists() and not live.is_symlink()
            args = command(binary, work, adapter, mirror)
            query = expression(work, adapter, binary, mirror)
            if pinned:
                args.extend(["--expect-root", name])
                query.extend(["--argstr", "expected", tree])
            inputs_at = [work / filename for filename in files] + [POLICY]
            assert frozen == [p.read_bytes() for p in inputs_at]
            plan = invoke(binary, adapter, work)
            assert not plan.returncode and plan.stdout == frozen[2]
            if trace is not None:
                trace.write_bytes(b"")
            sample = measure(args, work, store.env)
            calls = None
            if trace is not None:
                calls = trace.read_text().splitlines()
                assert calls == (["nix"] if pinned else ["nix", "nix-store"])
            assert not sample["builds"]
            assert live.resolve(strict=True).parent == tree and str(live.readlink()) == link
            assert (work / ".clot/roots" / name).resolve(strict=True) == tree
            assert frozen == [p.read_bytes() for p in inputs_at]
            declared, eval_ms = timed(lambda: store.call(NIX, "--offline", "eval", "--raw", *query, "drvPath"))
            assert declared == recipe
            check_tree(work, case, store.env)
            observed = inspect(work, binary=binary, env=store.env)
            assert observed == reference
            samples.append(dict(packages=count, adapter=adapter, round=i, variant=variant, **sample,
                                calls=len(calls) if calls is not None else None, eval_ms=eval_ms, proof_ms=proof_ms, readlink_ms=link_ms,
                                root=name, recipe=Path(recipe).name, proof=hashlib.sha256(observed.encode()).hexdigest()))
    ordinary, pinned = [[row["ms"] for row in samples if row["variant"] == key] for key in ("ordinary", "pinned")]
    print(count, adapter, "median", statistics.median(ordinary), statistics.median(pinned),
          "pinned wins", sum(a > b for a, b in zip(ordinary, pinned)), file=sys.stderr, flush=True)
    return samples


def benchmark(store, rounds):
    trace = store.root / "trace"
    binary = release(store, trace) / "bin/clot"
    samples = []
    for case in ("layers", "layers-limit"):
        mirror = fixture(store.root / case / "fixture", binary=binary, limit=case == "layers-limit")
        for adapter in LOCKS:
            samples.extend(trial(store, binary, trace, case, adapter, mirror, rounds))
    assert len(samples) == 12 * rounds
    print("passed", len(samples), "errors 0", file=sys.stderr)
    return samples


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare linked worktree installs with or without an expected root.")
    parser.add_argument("--rounds", type=int, default=10)
    args = parser.parse_args()
    if not __debug__ or args.rounds <= 0 or args.rounds % 2:
        parser.error("use positive even rounds and run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        with contextlib.redirect_stdout(sys.stderr):
            rows = benchmark(LocalStore(Path(folder)), args.rounds)
    writer = csv.DictWriter(sys.stdout, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
