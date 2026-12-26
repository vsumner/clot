"""100 linked checkouts with one measured full admission per arm, on the normal daemon."""
import argparse
from itertools import permutations
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from fixture import FILES, HERE
from harness import POLICY, Run
from linked import Linked
import reference as npm
from trials import inventory, invoke


def group(args, root, repo, name, row, proof, oracle, companion):
    run = Run(args.cli, args.fixture, root)
    projects = [repo.create(root / str(i)) for i in range(args.size)]
    locked = name == "batch-locked"
    for project in projects:
        if locked:
            (project / "clot.lock").write_bytes(companion)
        assert not os.path.lexists(project / "node_modules")
    first, *others = projects
    command = ("install", first, run.mirror, POLICY, "--locked" if locked else "--local")
    flags = [] if locked else ["--local"]
    started = time.perf_counter_ns()
    result, setup = invoke(run, first, command)
    assert not setup["builds"] and result == dict(action="install", target=row, changed=True)
    warm = time.perf_counter_ns()
    cpu, commands = 0, 0
    if name == "singles":
        for project in others:
            installed, cost = invoke(run, project, ["activate", project, POLICY, *flags], fast=True)
            assert installed == dict(action="activate", target=row, changed=True)
            assert not cost["builds"]
            cpu += cost["cpuMs"]
            commands += 1
    else:
        installed, cost = invoke(run, root, ["activate-many", POLICY, *others, *flags], fast=True)
        assert installed == dict(action="activate-many", total=len(others), changed=len(others), target=row)
        assert not cost["builds"]
        cpu, commands = cost["cpuMs"], 1
    end = time.perf_counter_ns()
    anchor = (run.roots / row["root"]).lstat()
    assert anchor.st_nlink == args.size + 1
    # Verify payloads once per shared immutable generation and execute Node in every checkout.
    assert npm.payloads(run.fixture, first) == oracle["packages"]
    probe = (HERE / "test/oracle.cjs").read_text()
    expected = {k: v for k, v in oracle.items() if k not in ("packages", "system")}
    for project in projects:
        link = project / "node_modules"
        assert os.path.samestat(anchor, link.lstat())
        assert link.resolve(strict=True) == Path("/nix/store") / row["root"]
        repo.check(project)
        if locked:
            assert (project / "clot.lock").read_bytes() == companion
        else:
            assert not os.path.lexists(project / "clot.lock")
        assert json.loads(npm.execute(root, project, "node", "-e", probe)) == expected
    for project in (first, projects[-1]):
        assert run.proof(project, *flags) == proof
    for project in projects:
        (project / "node_modules").unlink()
    assert run.call("prune") == {"unregistered": [row["root"]]}
    return dict(ms=round((end - started) / 1e6, 3), warmMs=round((end - warm) / 1e6, 3),
                warmCpuMs=round(cpu, 3), warmCommands=commands, setup=setup,
                transforms=len(projects), links=anchor.st_nlink, builds=0)


def trial(args, root):
    oracle = npm.reference(args.fixture, root)
    repo_path = root / "source"
    npm.project(args.fixture, repo_path)
    repo = Linked(repo_path, list(FILES))
    control = Run(args.cli, args.fixture, root)
    row = control.lock(repo_path)["target"]
    frozen = (repo_path / "clot.lock").read_bytes()
    control.install(repo_path)
    proof = control.proof(repo_path)
    assert npm.observe(args.fixture, root, repo_path) == oracle and proof["target"] == row
    samples = []
    for i, names in enumerate(permutations(("singles", "batch-local", "batch-locked"))):
        for order, name in enumerate(names):
            directory = root / f"pair-{i}-{order}"
            directory.mkdir()
            sample = group(args, directory, repo, name, row, proof, oracle, frozen)
            samples.append(dict(round=i, order=order, arm=name, **sample))
            print("verified", i, name, sample["ms"], file=sys.stderr, flush=True)
    assert len(samples) == 18
    return dict(size=args.size, samples=samples, target=row, companionBytes=len(frozen))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--size", type=int, default=100)
    args = parser.parse_args()
    if not __debug__ or args.size < 3:
        parser.error("use at least three checkouts and run without -O")
    args.cli = args.cli.resolve(strict=True)
    args.fixture = args.fixture.resolve(strict=True)
    start = inventory()
    with tempfile.TemporaryDirectory() as work:
        data = trial(args, Path(work).resolve())
    print(json.dumps(dict(start=start, end=inventory(), cli=str(args.cli), errors=0, **data), indent=2))
