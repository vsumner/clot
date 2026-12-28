"""An activation group shares compilation, while each link has its own publication fence."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from fixture import prepare
from interruption import paused
from linked import Linked, replace_leaf, zone_files
import mixed
import reference as registry
from zones import Experiment, sources


def batch_args(projects):
    return ("activate-many", "--tracked", *(p / "app" for p in projects))


def check(cli, fixture, work):
    prepare(fixture)
    registry.seed_cache(fixture, work)
    source, native = mixed.native(fixture, work)
    change, modified = mixed.native(fixture, work, "lib")
    seed = sources(source, work / "checkout")
    repo = Linked(seed, zone_files(seed))
    run = Experiment(cli, work)
    base = run.call(seed, "install", "--mirror", fixture / "mirror")
    target = base["target"]
    assert base["route"] == "nix" and base["changed"]
    assert run.call(seed, "install", fast=True)["route"] == "tracked"
    proof = run.call(seed, "proof")
    a, b, c = (repo.create(work / name) for name in ("first", "second", "third"))

    def group(*projects, refused=None):
        result = subprocess.run([run.cli, *batch_args(projects)], env=dict(run.env, PATH="/no-nix"),
                                capture_output=True, timeout=20)
        if refused:
            assert result.returncode == 2 and not result.stdout and refused.encode() in result.stderr, result
            return
        assert result.returncode == 0 and not result.stderr, result
        return json.loads(result.stdout)

    def unpublished(*projects):
        for project in projects:
            assert not os.path.lexists(project / "app/node_modules")

    group(a, b, a, refused="separate worktrees")
    replace_leaf(c, change, "lib", "provider")
    assert (a / "app/package-lock.json").read_bytes() == (c / "app/package-lock.json").read_bytes()
    group(a, b, c, refused="changed before publication")
    unpublished(a, b, c)
    edited = run.call(c, "install", "--mirror", fixture / "mirror")
    assert edited["target"] != target and mixed.observe(fixture, c, modified["app"]) == modified
    group(a, b, c, refused="changed before publication")
    assert run.call(c, "proof")["target"] == edited["target"]
    unpublished(a, b)
    (c / "app/node_modules").unlink()
    replace_leaf(c, seed, "lib", "provider")
    vendor = c / "lib/vendor/provider.tgz"
    original = vendor.read_bytes()
    vendor.write_bytes(original + b"x")
    group(a, b, c, refused="stale local archive")
    vendor.write_bytes(original)
    companion = b / "typescript/clot.lock"
    companion.write_text("{}")
    group(a, b, c, refused="changed before publication")
    companion.unlink()
    unpublished(a, b, c)
    with paused(run, "publish", "return True", *batch_args([a, b, c])):
        assert (a / "app/node_modules").is_symlink()
        unpublished(b, c)
        run.call(c, "install", reject="another writer", fast=True)
    assert run.call(a, "proof") == proof
    unpublished(b, c)
    with paused(run, "publish", "return True", *batch_args([a, b, c])) as writer:
        companion = c / "typescript/clot.lock"
        companion.write_text("{}")
        output, error = writer.communicate(b"x", timeout=10)
        assert writer.returncode == 2 and not output and b"changed before publication" in error
        companion.unlink()
    assert run.call(b, "proof") == proof
    unpublished(c)
    for changes in (1, 0):
        assert group(a, b, c) == dict(action="activate-many", target=target, total=3, changed=changes)
    anchor = run.roots / target["root"]
    assert anchor.lstat().st_nlink == 5
    for project in (seed, a, b, c):
        repo.check(project)
        assert mixed.inputs(project) == mixed.inputs(source)
        assert run.call(project, "proof") == proof
        assert os.path.samestat(anchor.lstat(), (project / "app/node_modules").lstat())
        assert mixed.observe(fixture, project, native["app"]) == native
    verification = 'actual, paths, owners = verify(current, STORE / row["drv"], tree, plan)'
    with paused(run, "check_live", verification, "proof", c / "app") as reader:
        (c / "app/node_modules").unlink()
        output, error = reader.communicate(b"x", timeout=10)
        assert reader.returncode == 2 and not output and b"lease changed during proof" in error
    assert group(a, b, c)["changed"] == 1 and run.call(c, "proof") == proof
    print("Removing a lease during proof refused the report. A retry restored the same target.")
    print("A changed final provider, altered archive and unexpected companion stopped the group.")
    print("After a killed writer and a late input change, retry published only the remaining checkout.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit("run workspace_batch.py CLI FIXTURE without -O")
    with TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]), Path(sys.argv[2]).resolve(), Path(tmp).resolve())
