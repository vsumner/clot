"""Wall time for a cohort of new linked worktrees. Setup, Git work and verification are separate."""

import argparse
import contextlib
import csv
import hashlib
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from bench import linked_worktree, measure
from checkout import linked
from daemon import Daemon
from layers import fixture, inputs
from plans import POLICY
from proof import inspect
from recovery import command
from reference import ROOT, check_tree
from retention import deny_nix, lease, pin
from store import STORE

METHODS = ("pinned", "retained", "many")


def execute(commands, cwd, env):
    started = time.perf_counter_ns()
    logs = [subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=180) for args in commands]
    duration = (time.perf_counter_ns() - started) / 1e6
    for log in logs:
        if log.returncode or "building '" in log.stderr or "evaluating pinned flake" in log.stderr:
            raise RuntimeError((log.returncode, log.stderr[-900:]))
    return round(duration, 3), "".join(log.stdout for log in logs)


def cohort(store, folder, method, size, mirror, tree, proof, native, control=False):
    binary = store.binary
    source = folder / "input"
    files = inputs(source, mirror.parent, "pnpm")
    roots = folder / "pins"
    roots.mkdir(mode=0o700)
    retained = dict(store.env, CLOT_ROOTS=str(roots))
    create = command(binary, source, "pnpm", mirror)
    create[1] = "lock"
    setup = measure(create, source, retained)
    assert setup["builds"] == 0 and json.loads((source / "clot.lock").read_bytes())["root"] == tree.name
    anchor = pin(roots, tree)
    assert anchor.lstat().st_nlink == 1
    files.append("clot.lock")
    targets = [folder / ("wt-" + str(i)) for i in range(size)]
    linked_worktree(source, targets[0], files, store.env)
    for path in targets[1:]:
        linked(source, path, store.env)
    frozen = [(source / f).read_bytes() for f in files] + [POLICY.read_bytes()]

    def read(work):
        return [(work / f).read_bytes() for f in files] + [POLICY.read_bytes()]

    for path in targets:
        assert (path / ".git").is_file() and read(path) == frozen
        assert not (path / ".clot").exists() and not (path / "node_modules").is_symlink()
    env = store.env if method == "pinned" else retained
    if control:
        env, trap = deny_nix(folder, env)
    if method == "many":
        commands = [[binary, "install-many", "pnpm", mirror, POLICY, *targets]]
    else:
        flags = ["--expect-root", tree.name] if method == "pinned" else ["--locked"]
        commands = [command(binary, path, "pnpm", mirror) + flags for path in targets]
    elapsed, output = execute(commands, folder, env)
    if control:
        assert not trap.exists()
    token = anchor.lstat()
    assert token.st_nlink == (1 if method == "pinned" else 1 + size)
    assert output == "".join(f"{p}/node_modules -> .clot/roots/{tree.name}/node_modules\n" for p in targets)
    inodes = set()
    for path in targets:
        assert read(path) == frozen
        live = path / "node_modules"
        assert live.is_symlink() and live.resolve(strict=True).parent == tree
        assert str(live.readlink()) == f".clot/roots/{tree.name}/node_modules"
        held = lease(path, tree).lstat()
        assert ((held.st_dev, held.st_ino) == (token.st_dev, token.st_ino)) == (method != "pinned")
        inodes.add((held.st_dev, held.st_ino))
        assert check_tree(path, "layers-limit", store.env) == native
    assert len(inodes) == (size if method == "pinned" else 1)
    for path in (targets[0], targets[-1]):
        assert inspect(path, binary=binary, env=store.env) == proof
    return dict(variant=method, worktrees=size, processes=len(commands), ms=elapsed,
                per_tree_ms=round(elapsed / size, 4), setup_ms=setup["ms"], root_inodes=len(inodes),
                lock_bytes=len(frozen[3]), root=tree.name, proof=hashlib.sha256(proof.encode()).hexdigest())


def benchmark(store, rounds, size, baseline):
    mirror = fixture(store.root / "fixture", binary=store.binary, limit=True)
    original = store.root / "original"
    inputs(original, mirror.parent, "pnpm")
    sample = measure(command(store.binary, original, "pnpm", mirror), original, store.env)
    native = check_tree(mirror.parent / "offline/pnpm", "layers-limit", store.env)
    proof = inspect(original, binary=store.binary, env=store.env)
    tree = (original / "node_modules").resolve(strict=True).parent
    recipe = store.call(STORE, "--query", "--deriver", tree)
    store.record(original, "pnpm", mirror, tree, recipe, proof, 128, sample)
    assert store.inventory["cases"]["128-pnpm"] == baseline["cases"]["128-pnpm"]
    orders = list(itertools.permutations(METHODS))
    result = []
    for i in range(rounds):
        for pos, method in enumerate(orders[i % len(orders)]):
            with tempfile.TemporaryDirectory(dir=store.root, prefix="cohort-") as folder:
                row = cohort(store, Path(folder), method, size, mirror, tree, proof, native)
                result.append(dict(round=i, position=pos, **row))
                print("round", i, method, size, row["ms"], "ms", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(dir=store.root, prefix="control-") as folder:
        cohort(store, Path(folder), "many", size, mirror, tree, proof, native, control=True)
    print("no-Nix control passed", size, file=sys.stderr, flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--size", type=int, default=100)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 1 or args.size < 2:
        parser.error("use at least two worktrees, positive rounds and run without -O")
    baseline = json.loads((ROOT / "docs/daemon.json").read_bytes())
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="daemon-test-") as temp:
        with contextlib.redirect_stdout(sys.stderr):
            store = Daemon(Path(temp), args.binary, baseline["revision"])
            rows = benchmark(store, args.rounds, args.size, baseline)
    writer = csv.DictWriter(sys.stdout, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    print("passed", len(rows) * args.size, "timed worktrees, errors 0", file=sys.stderr)
