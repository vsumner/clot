"""End-to-end groups of new linked worktrees, paying for the first admission in each group."""
import argparse
from itertools import permutations
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from fixture import host, prepare
from linked import Linked, zone_files
import mixed
import reference as npm
from trials import DAEMON, inventory, measure
from unified import assert_proof
from workspace_batch import batch_args
from zones import Experiment, sources

MODES = ("nix", "tracked", "batch")


def orders():
    # Even permutations balance every position and ordered pair, with two of each Clot order.
    for order in permutations((*MODES, "npm")):
        inversions = sum(a > b for i, a in enumerate(order) for b in order[i + 1:])
        if inversions % 2 == 0:
            yield order


def group(cli, fixture, work, source, native, proof, size, mode):
    if mode == "npm":
        npm.seed_cache(fixture, work)
        command, env = npm.invocation(work, *npm.NPM_CI)
    else:
        run = Experiment(cli, work)
    root = sources(source, work / "source")
    repo = Linked(root, zone_files(root))
    projects = [repo.create(work / str(i)) for i in range(size)]
    frozen = mixed.inputs(source)
    for project in projects:
        assert mixed.inputs(project) == frozen
        assert all(not os.path.lexists(project / owner / "node_modules") for owner in (*mixed.OWNERS, "app"))
    first, *others = projects
    samples = []

    def install(project):
        if mode == "npm":
            for owner in (*mixed.OWNERS, "app"):
                _, cost = measure(command, project / owner, env)
                samples.append(dict(**cost, owner=owner))
        else:
            args = ["install", project / "app"]
            if mode == "nix":
                args.append("--nix")
            data, cost = measure([*DAEMON, cli, *args, "--mirror", fixture / "mirror"], project, run.env)
            samples.append(dict(**cost, **json.loads(data)))

    start = perf_counter_ns()
    install(first)
    warm = perf_counter_ns()
    if mode == "batch":
        data, cost = measure([*DAEMON, cli, *batch_args(others)], work, run.env)
        samples.append(dict(**cost, **json.loads(data)))
    else:
        for project in others:
            install(project)
    end = perf_counter_ns()
    assert not any(event["builds"] or event["code"] for event in samples)
    links = 0
    if mode != "npm":
        for index, event in enumerate(samples):
            target = event.pop("target")
            assert target == proof["target"]
            event["receipt"] = npm.sha(json.dumps(target, sort_keys=True).encode())
            if mode == "batch" and index:
                assert event["action"] == "activate-many" and event["changed"] == event["total"] == len(others)
            else:
                assert event["changed"] and event["observations"] == len(proof["observed"])
                assert event["route"] == ("nix" if not index or mode == "nix" else "tracked")
        anchor = (run.roots / proof["target"]["root"]).lstat()
        links = anchor.st_nlink
        assert links == size + 1
        for project in (first, projects[-1]):
            assert run.call(project, "proof") == proof
    for project in projects:
        if mode != "npm":
            assert os.path.samestat(anchor, (project / "app/node_modules").lstat())
        assert mixed.observe(fixture, project, native["app"]) == native
        assert mixed.inputs(project) == frozen
        repo.check(project)
    return dict(ms=round((end - start) / 1e6, 3), firstMs=round((warm - start) / 1e6, 3),
                warmMs=round((end - warm) / 1e6, 3), links=links, checked=len(projects), samples=samples)


def benchmark(cli, fixture, rounds, size):
    assert 3 <= size <= 100 and 1 <= rounds <= 12
    prepare(fixture)
    result = dict(system=host(), cli=str(cli), before=inventory(), size=size, rounds=[])
    with TemporaryDirectory(suffix=".noindex") as tmp:
        root = Path(tmp).resolve()
        npm.seed_cache(fixture, root)
        source, native = mixed.native(fixture, root)
        controls = Experiment(cli, root)
        check = sources(source, root / "control")
        record = controls.call(check, "install", "--nix", "--mirror", fixture / "mirror")
        proof, _ = assert_proof(controls, check, record, native, fixture)
        result["target"] = proof["target"]
        for i, order in enumerate(orders()):
            if i >= rounds:
                break
            arms = {}
            for mode in order:
                print("Group", i + 1, mode, file=sys.stderr, flush=True)
                with TemporaryDirectory(dir=root) as groupdir:
                    arms[mode] = group(cli, fixture, Path(groupdir), source, native, proof, size, mode)
            result["rounds"].append(dict(order=order, arms=arms, load=os.getloadavg()))
    return dict(**result, after=inventory())


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--size", type=int, default=16)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.cli.resolve(strict=True), args.fixture.resolve(strict=True),
                               args.rounds, args.size), indent=2))
