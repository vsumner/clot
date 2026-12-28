"""Check preflight, partial progress and retry through the shipped activation commands."""
import os
from pathlib import Path
import sys

from fixture import FILES
from harness import POLICY, experiment
from interruption import paused
from linked import Linked
from reference import observe


def check(run):
    source = run.checkout("source")
    row = run.local(source)["target"]
    full = run.proof(source, "--local")
    expected = observe(run.fixture, run.work, source)
    repo = Linked(source, list(FILES))
    a, b, c = (repo.create(run.work / k) for k in "abc")
    activate = ("activate-many", POLICY, a, b, c, "--local")

    def empty(*folders):
        assert all(not os.path.lexists(p / "node_modules") for p in folders)

    def refused(reason):
        run.call(*activate, fast=True, reject=reason)
        empty(a, b, c)

    stale = c / "package-lock.json"
    original = stale.read_bytes()
    stale.write_bytes(original + b"\n")
    refused("identical frozen worktrees")
    stale.write_bytes(original)
    (b / "clot.lock").write_text("{}")
    refused("identical frozen worktrees")
    (b / "clot.lock").unlink()
    (b / "node_modules").mkdir()
    run.call(*activate, fast=True, reject="foreign node_modules")
    empty(a, c)
    (b / "node_modules").rmdir()
    run.call("activate-many", POLICY, a, a, "--local", fast=True, reject="separate")
    alias = run.work / "alias"
    alias.symlink_to(a)
    run.call("activate-many", POLICY, alias, b, "--local", fast=True, reject="direct project")
    empty(a, b, c)

    with paused(run, "publish", 'require(owned(directory, staged) == tree and owned(directory, link) == old, "lease changed")',
                *activate) as process:
        moved = a.rename(run.work / "moved")
        run.checkout("a")
        stdout, stderr = process.communicate(b"x", timeout=10)
        assert process.returncode == 2 and not stdout and b"project changed" in stderr
        empty(moved, a, b, c)
        for name in FILES:
            (a / name).unlink()
        a.rmdir()
        moved.rename(a)
    with paused(run, "publish", "return True", *activate):
        assert (a / "node_modules").resolve(strict=True).name == row["root"]
        run.call("prune", reject="another writer")
        empty(b, c)
    assert run.proof(a, "--local") == full
    (a / "node_modules").unlink()
    with paused(run, "publish", "return True", *activate) as process:
        saved = b.rename(run.work / "saved-b")
        run.checkout("b")
        stdout, stderr = process.communicate(b"x", timeout=15)
        assert process.returncode == 2 and not stdout and b"project changed" in stderr, (stdout, stderr)
        empty(saved, b, c)
        for name in FILES:
            (b / name).unlink()
        b.rmdir()
        saved.rename(b)
    assert run.proof(a, "--local") == full
    inode = (a / "node_modules").lstat()
    for changed in (2, 0):
        assert run.call(*activate, fast=True) == dict(action="activate-many", total=3, changed=changed, target=row)
        assert os.path.samestat((a / "node_modules").lstat(), inode)
    run.lock(source)
    for folder in (a, b, c):
        repo.check(folder)
        assert not (folder / "clot.lock").exists()
        assert run.proof(folder, "--local") == full
        assert observe(run.fixture, run.work, folder) == expected
        (folder / "node_modules").unlink()
        (folder / "clot.lock").write_bytes((source / "clot.lock").read_bytes())
    refused("without clot.lock")
    assert run.call(*activate[:-1], fast=True) == dict(action="activate-many", total=3, changed=3, target=row)
    for folder in (a, b, c):
        assert os.path.samestat((folder / "node_modules").lstat(), inode)
        assert run.proof(folder) == full
        repo.check(folder)
    assert (run.roots / row["root"]).lstat().st_nlink == 5
    print("Three linked worktrees passed with both input modes, stopped writer, retry and same-path replacement")


if __name__ == "__main__":
    with experiment(*map(Path, sys.argv[1:])) as runner:
        check(runner)
