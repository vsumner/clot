"""Paired fresh git worktrees on the normal local daemon. No collection or timed PATH wrappers."""

import argparse
import contextlib
import csv
import hashlib
import json
from pathlib import Path
import shutil
import statistics
import sys
import tempfile

from bench import linked_worktree, measure
from daemon import Daemon
from evaluation import expression
from layers import fixture, inputs
from plans import POLICY, invoke
from proof import inspect
from recovery import command
from reference import LOCKS, ROOT, check_tree, run
from retention import deny_nix, lease, pin
from store import NIX, STORE
from worktrees import timed

VARIANTS = ("ordinary", "pinned", "locked", "retained")


def order(i):
    k = i // 2 % len(VARIANTS)
    seq = VARIANTS[k:] + VARIANTS[:k]
    return seq[::-1] if i % 2 else seq


def linked(source, project, env):
    run(["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "-q", "--detach", project, "HEAD"], source, env)
    assert (project / ".git").is_file() and not (project / ".clot").exists()


def trial(store, case, count, adapter, mirror, rounds, baseline):
    folder = store.root / case / adapter
    source = folder / "source"
    binary = store.binary
    files = inputs(source, mirror.parent, adapter)
    base = [(source / name).read_bytes() for name in files]
    policy = POLICY.read_bytes()
    native = check_tree(mirror.parent / "offline" / adapter, case, store.env)
    prep = measure(command(binary, source, adapter, mirror), source, store.env)
    assert base == [(source / name).read_bytes() for name in files] and policy == POLICY.read_bytes()
    reference = inspect(source, env=store.env, binary=binary)
    name = json.loads(reference)["root"]
    tree = store.store / name
    recipe = store.call(STORE, "--query", "--deriver", tree)
    assert lease(source, tree) and check_tree(source, case, store.env) == native
    store.record(source, adapter, mirror, tree, recipe, reference, count, prep)
    key = f"{count}-{adapter}"
    identity = store.inventory["cases"][key]
    assert identity == baseline["cases"][key], ("prior daemon identity drift", key)
    samples = []
    for i in range(rounds):
        bucket = folder / str(i)
        roots = bucket / "pins"
        roots.mkdir(mode=0o700, parents=True)
        retained = dict(store.env, CLOT_ROOTS=str(roots))
        fresh = bucket / "seed"
        fresh.mkdir()
        for filename in files[:2]:
            shutil.copyfile(source / filename, fresh / filename)
        create = command(binary, fresh, adapter, mirror)
        create[1] = "lock"
        setup = measure(create, fresh, retained)
        assert setup["builds"] == 0 and not (fresh / "node_modules").is_symlink()
        lock = (fresh / "clot.lock").read_bytes()
        assert json.loads(lock)["root"] == name
        assert base[:2] == [(fresh / f).read_bytes() for f in files[:2]] and policy == POLICY.read_bytes()
        anchor = pin(roots, tree)
        assert anchor.lstat().st_nlink == 1
        if i == 0:
            (source / "clot.lock").write_bytes(lock)
            frozen = [*base, lock, policy]
            control = bucket / "no-nix"
            linked_worktree(source, control, files + ["clot.lock"], store.env)
            (control / files[2]).unlink()
            denied, trace = deny_nix(bucket, retained)
            cmd = command(binary, control, adapter, mirror)
            run([*cmd, "--locked"], control, denied)
            assert not trace.exists() and lease(control, tree).lstat().st_ino == anchor.lstat().st_ino
            assert inspect(control, env=store.env, binary=binary) == reference and check_tree(control, case, store.env) == native
            (control / "node_modules").unlink()
            lease(control, tree).unlink()
            assert anchor.lstat().st_nlink == 1
        assert frozen[3] == lock
        for position, variant in enumerate(order(i)):
            work = bucket / variant
            linked(source, work, store.env)
            live = work / "node_modules"
            assert not live.is_symlink() and not live.exists()
            paths = [work / f for f in files + ["clot.lock"]] + [POLICY]
            assert frozen == [f.read_bytes() for f in paths]
            plan = invoke(binary, adapter, work)
            assert plan.returncode == 0 and plan.stdout == base[2]
            args = command(binary, work, adapter, mirror)
            env = retained if variant == "retained" else store.env
            query = expression(work, adapter, binary, mirror)
            if variant == "pinned":
                args.extend(["--expect-root", name])
            if variant in ("locked", "retained"):
                args.append("--locked")
            if variant != "ordinary":
                query.extend(["--argstr", "expected", tree])
            sample = measure(args, work, env)
            assert sample["builds"] == 0 and frozen == [f.read_bytes() for f in paths]
            assert live.resolve(strict=True).parent == tree and str(live.readlink()) == f".clot/roots/{name}/node_modules"
            token = lease(work, tree).lstat()
            assert (token.st_ino == anchor.lstat().st_ino) == (variant == "retained")
            assert check_tree(work, case, store.env) == native
            observed, proof_ms = timed(lambda: inspect(work, env=store.env, binary=binary))
            assert reference == observed
            declared, eval_ms = timed(lambda: store.call(NIX, "--offline", "eval", "--raw", *query, "drvPath"))
            assert declared == recipe
            inode = live.lstat().st_ino
            repeat = measure(args, work, env)
            assert repeat["builds"] == 0 and live.lstat().st_ino == inode
            assert live.resolve(strict=True).parent == tree and frozen == [f.read_bytes() for f in paths]
            assert check_tree(work, case, store.env) == native and inspect(work, env=store.env, binary=binary) == reference
            if variant == "retained":
                assert lease(work, tree).lstat().st_ino == token.st_ino
            samples.append(dict(packages=count, adapter=adapter, round=i, position=position, variant=variant,
                                **sample, repeat_ms=repeat["ms"], setup_ms=setup["ms"] if variant == "retained" else "",
                                eval_ms=eval_ms, proof_ms=proof_ms, lock_bytes=len(lock), root=name, recipe=Path(recipe).name,
                                proof=hashlib.sha256(observed.encode()).hexdigest()))
        assert anchor.lstat().st_nlink == 2
        print(key, "round", i, {r["variant"]: r["ms"] for r in samples[-4:]}, file=sys.stderr, flush=True)
    print("medians", key, {v: statistics.median(r["ms"] for r in samples if r["variant"] == v) for v in VARIANTS},
          file=sys.stderr, flush=True)
    return samples


def benchmark(store, rounds, baseline):
    rows = []
    for case, count in (("layers", 17), ("layers-limit", 128)):
        mirror = fixture(store.root / case / "fixture", binary=store.binary, limit=count == 128)
        for adapter in LOCKS:
            rows.extend(trial(store, case, count, adapter, mirror, rounds, baseline))
        store.finish(count)
    assert len(rows) == len(VARIANTS) * 6 * rounds and store.inventory["cases"] == baseline["cases"]
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--baseline", type=Path, default=ROOT / "docs/daemon.json")
    parser.add_argument("--inventory", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 2 or args.rounds % 2 or args.inventory.exists():
        parser.error("use even rounds >= 2, a new inventory path and run without -O")
    baseline = json.loads(args.baseline.read_bytes())
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="daemon-test-") as temp:
        with contextlib.redirect_stdout(sys.stderr):
            store = Daemon(Path(temp), args.binary, baseline["revision"])
            store.inventory["measured"] = store.call("git", "rev-parse", "HEAD")
            rows = benchmark(store, args.rounds, baseline)
        with args.inventory.open("x") as out:
            json.dump(store.inventory, out, sort_keys=True, indent=2)
            out.write("\n")
    writer = csv.DictWriter(sys.stdout, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    print("passed", len(rows), "fresh plus", len(rows), "repeat, errors 0", file=sys.stderr)
