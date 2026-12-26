"""Interrupt a real install, restart, move a linked worktree and release two roots independently."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from interruption import paused
from linked import Linked, git, replace_leaf, zone_files
from zones import Experiment, behavior
import zones_reference as npm


def check(run, sweep=None):
    source = run.work / "base"
    npm.generate(source, leaf=11)
    repo = Linked(source, zone_files(source))
    npm.npm_ci(source)
    expected = npm.observe(source)
    change = run.work / "edit"
    npm.generate(change, leaf=12)
    npm.npm_ci(change)
    new = npm.observe(change)
    assert new["lib"] != expected["lib"] and new["binding"] == expected["binding"]
    a, b = (repo.create(run.work / x) for x in ("one", "two"))
    initial = run.install(a, "--nix")
    base = run.proof(a, initial)
    old = {item["path"] for item in base["paths"]}
    assert run.install(b, fast=True)["target"] == initial["target"]
    assert run.proof(b, initial) == base
    replace_leaf(b, change)
    first = a / "app/node_modules"
    second = b / "app/node_modules"
    with paused(run, "publish", "staged.replace(link)", "install", b / "app", "--tracked"):
        assert os.path.samestat(first.lstat(), second.lstat())
        stage, = run.roots.glob(".stage-*")
        staged = stage.resolve(strict=True)
        assert staged != first.resolve(strict=True)
    assert stage.is_symlink() and os.path.samestat(first.lstat(), second.lstat())
    pending = set(subprocess.check_output(["nix-store", "--query", "--requisites", staged],
                                          env=run.env, text=True, timeout=60).splitlines())
    shared = pending & old
    assert len(shared) == 2 and len(pending) == 5 and len(old) == 5
    def checkpoint(live, released):
        if sweep:
            sweep(live, released)
        assert all(Path(p).is_dir() for p in live)
        for p in live | released:
            if p.endswith("-clot-zones-tree"):
                anchor = run.roots / Path(p).name
                assert os.path.lexists(anchor) == (p in live)
                if p in live:
                    assert anchor.resolve(strict=True) == Path(p)
        return dict(live=sorted(live), released=sorted(released))

    records = {"afterKill": checkpoint(old | pending, set())}
    assert run.proof(a, initial) == base
    behavior(a, expected)
    behavior(b, expected)
    run.call(b, "proof", reject="project does not hold the locked tree")
    retried = run.install(b, fast=True)
    assert retried["changed"] and second.resolve(strict=True) == staged
    edited = run.proof(b, retried)
    assert {row["path"] for row in edited["paths"]} == pending

    def prune():
        return json.loads(subprocess.check_output([run.cli, "prune"], env=run.env, timeout=30))

    assert prune() == dict(unregistered=[]) and not os.path.lexists(stage)
    moved = run.work / "moved"
    git(source, "worktree", "move", a, moved)
    records["both"] = checkpoint(old | pending, set())
    assert run.proof(moved, initial) == base and run.proof(b, retried) == edited
    behavior(moved, expected)
    behavior(b, new)
    second.unlink()
    assert prune() == dict(unregistered=[retried["target"]["root"]])
    records["one"] = checkpoint(old, pending - shared)
    assert run.proof(moved, initial) == base
    behavior(moved, expected)
    (moved / "app/node_modules").unlink()
    assert prune() == dict(unregistered=[initial["target"]["root"]])
    records["none"] = checkpoint(set(), old)
    assert not list(run.roots.iterdir())
    return dict(before=initial["target"], after=retried["target"], old=expected, new=new,
                shared=sorted(shared), collected=sweep is not None, checkpoints=records)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run retention.py CLOT_ZONES without -O")
    with tempfile.TemporaryDirectory() as temp:
        print(json.dumps(check(Experiment(Path(sys.argv[1]), Path(temp).resolve())), indent=2))
