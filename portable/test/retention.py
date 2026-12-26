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
    return exercise(run, sweep, repo, change, expected, new, behavior, 5, 3)


def exercise(run, sweep, repo, change, expected, new, observe, count, delta, mirror=None, *, inspect=None):
    source = repo.source
    extra = ("--mirror", mirror) if mirror is not None else ()

    def proof(project, result):
        data = run.call(project, "proof")
        assert data["target"] == result["target"] and len(data["paths"]) == count
        return data

    a, b = (repo.create(run.work / x) for x in ("one", "two"))
    initial = run.call(a, "install", "--nix", *extra)
    base = proof(a, initial)
    old = {item["path"] for item in base["paths"]}
    assert run.install(b, fast=True)["target"] == initial["target"]
    assert proof(b, initial) == base
    replace_leaf(b, change, name="leaf" if mirror is None else "provider")
    first = a / "app/node_modules"
    second = b / "app/node_modules"
    with paused(run, "publish", "staged.replace(link)", "install", b / "app", "--tracked", *extra):
        run.install(b, reject="another writer")
        blocked = subprocess.run([run.cli, "prune"], env=run.env, capture_output=True, timeout=10)
        assert blocked.returncode == 2 and not blocked.stdout and b"another writer" in blocked.stderr
        assert os.path.samestat(first.lstat(), second.lstat())
        stage, = run.roots.glob(".stage-*")
        staged = stage.resolve(strict=True)
        assert staged != first.resolve(strict=True)
    assert stage.is_symlink() and os.path.samestat(first.lstat(), second.lstat())
    pending = set(subprocess.check_output(["nix-store", "--query", "--requisites", staged],
                                          env=run.env, text=True, timeout=60).splitlines())
    shared = pending & old
    assert len(shared) == count - delta and len(pending) == len(old) == count

    def checkpoint(live, released):
        if inspect:
            inspect(live, released)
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
    assert proof(a, initial) == base
    observe(a, expected)
    observe(b, expected)
    run.call(b, "proof", reject="project does not hold the locked tree")
    if mirror is not None:
        absent = b / "typescript/clot.lock"
        fence = 'require(owned(directory, staged) == tree and owned(directory, link) == old, "lease changed")'
        with paused(run, "publish", fence, "install", b / "app", "--tracked") as writer:
            absent.write_text("{}")
            output, error = writer.communicate(b"x", timeout=10)
            assert writer.returncode == 2 and not output and b"changed" in error
            assert os.path.samestat(first.lstat(), second.lstat())
            absent.unlink()
    retried = run.install(b, fast=True)
    assert retried["changed"] and second.resolve(strict=True) == staged
    edited = proof(b, retried)
    assert {row["path"] for row in edited["paths"]} == pending

    def prune():
        return json.loads(subprocess.check_output([run.cli, "prune"], env=run.env, timeout=30))

    assert prune() == dict(unregistered=[]) and not os.path.lexists(stage)
    moved = run.work / "moved"
    git(source, "worktree", "move", a, moved)
    records["both"] = checkpoint(old | pending, set())
    assert proof(moved, initial) == base and proof(b, retried) == edited
    observe(moved, expected)
    observe(b, new)
    second.unlink()
    assert prune() == dict(unregistered=[retried["target"]["root"]])
    records["one"] = checkpoint(old, pending - shared)
    assert proof(moved, initial) == base
    observe(moved, expected)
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
