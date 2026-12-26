"""Start every group empty, pay for the first checkout, then check all live trees."""
import argparse
from itertools import permutations
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from cohort import group
from fixture import FILES
from harness import Run
from linked import Linked
import reference as npm
from trials import BLOCK, DAEMON, inventory, measure


def separate(args, work, directory, repo, oracle):
    projects = [repo.create(directory / str(i)) for i in range(args.size)]
    assert all(not os.path.lexists(p / "node_modules") for p in projects)
    cmd, env = npm.invocation(work, *npm.NPM_CI)
    started = time.perf_counter_ns()
    _, setup = measure(cmd, projects[0], env)
    warm = time.perf_counter_ns()
    rest = [measure(cmd, p, env)[1] for p in projects[1:]]
    end = time.perf_counter_ns()
    assert not setup["builds"] and not any(r["builds"] for r in rest)
    directories = set()
    for project in projects:
        modules = project / "node_modules"
        assert modules.is_dir() and not modules.is_symlink()
        directories.add(modules.stat().st_ino)
        assert not os.path.lexists(project / "clot.lock")
        repo.check(project)
        assert npm.observe(args.fixture, work, project) == oracle
    assert len(directories) == args.size
    return dict(ms=round((end - started) / 1e6, 3), warmMs=round((end - warm) / 1e6, 3), setup=setup,
                warmCpuMs=round(sum(r["cpuMs"] for r in rest), 3), warmCommands=len(rest),
                transforms=len(projects), directories=len(directories), builds=0)


def launch_costs(work):
    # Same wrapper policies as the trials. Keep these controls out of the paired times.
    sandbox, env = npm.invocation(work)
    cli = [sys.executable, "-ISB", "-c", "pass"]
    methods = {"npm": (sandbox, env, ["node", "-e", ""]),
               "admit": (DAEMON, os.environ, cli), "activate": (BLOCK, os.environ, cli)}
    result = []
    for i, names in enumerate(permutations(methods)):
        for order, name in enumerate(names):
            wrapper, environment, interpreter = methods[name]
            item = dict(round=i, order=order, arm=name)
            for key, argv in (("empty", ["/usr/bin/true"]), ("interpreter", interpreter)):
                output, cost = measure([*wrapper, *argv], work, environment)
                assert not output and not cost["builds"]
                item[key] = cost["ms"]
            result.append(item)
    return result


def compare(args, work):
    oracle = npm.reference(args.fixture, work)
    source = work / "source"
    npm.project(args.fixture, source)
    repo = Linked(source, list(FILES))
    control = Run(args.cli, args.fixture, work)
    row = control.local(source)["target"]
    proof = control.proof(source, "--local")
    assert row == proof["target"] and npm.observe(args.fixture, work, source) == oracle
    samples = []
    for i, names in enumerate(permutations(("npm", "singles", "batch-local"))):
        for order, name in enumerate(names):
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                directory = Path(tmp)
                if name == "npm":
                    sample = separate(args, work, directory, repo, oracle)
                else:
                    sample = group(args, directory, repo, name, row, proof, oracle, None)
            samples.append(dict(round=i, order=order, arm=name, **sample))
            print("verified", i, name, sample["ms"], file=sys.stderr, flush=True)
    return dict(size=args.size, samples=samples, target=row)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--size", type=int, default=16)
    args = parser.parse_args()
    if not __debug__ or not 3 <= args.size <= 16:
        parser.error("use 3 to 16 checkouts and run without -O")
    args.cli = args.cli.resolve(strict=True)
    args.fixture = args.fixture.resolve(strict=True)
    start = inventory()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        result = compare(args, work)
        end = inventory()
        result["launch"] = launch_costs(work)
    print(json.dumps(dict(start=start, end=end, cli=str(args.cli), errors=0, **result), indent=2))
