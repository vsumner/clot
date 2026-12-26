"""Compare releases with new private state, identical warm objects and no network transfer."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from fixture import FILES
from harness import POLICY, Run
from linked import Linked, zone_files
import reference as npm
from trials import inventory, invoke
import zones_reference
from zones import Experiment, behavior


def compare(kind, programs, root, rounds, fixture):
    source = root / "source"
    if kind == "public":
        oracle = npm.reference(fixture, root)
        npm.project(fixture, source)
        repo = Linked(source, list(FILES))
    else:
        zones_reference.generate(source)
        repo = Linked(source, zone_files(source))
        zones_reference.npm_ci(source)
        oracle = zones_reference.observe(source)
    expected = None
    rows = []
    for j in range(-1, rounds):
        for order, mode in enumerate(("serial", "combined")[::-1 if j % 2 else 1]):
            work = root / (str(j) + "-" + mode)
            work.mkdir()
            sample = repo.create(work / "tree")
            if kind == "public":
                run = Run(programs[mode], fixture, work)
                target = sample
                args = ("install", target, run.mirror, POLICY, "--local")
            else:
                run = Experiment(programs[mode], work)
                target = sample / "app"
                args = ("install", target, "--nix")
            assert not list(run.roots.iterdir()) and not os.path.lexists(target / "node_modules")
            result, cost = invoke(run, target, args)
            assert not cost["builds"] and result["changed"]
            assert os.path.samestat((target / "node_modules").lstat(), (run.roots / result["target"]["root"]).lstat())
            if kind == "public":
                proof = run.proof(target, "--local")
                assert npm.observe(fixture, root, sample) == oracle
            else:
                proof = run.proof(sample, result)
                behavior(sample, oracle)
            if expected is None:
                expected = proof
            assert result["target"] == proof["target"] and expected == proof
            assert not os.path.lexists(target / "clot.lock")
            repo.check(sample)
            if j >= 0:
                rows.append(dict(round=j, arm=mode, order=order, **cost))
        print(kind, "verified pair", j, file=sys.stderr, flush=True)
    assert len(rows) == 2 * rounds
    return dict(samples=rows, cli={k: str(v) for k, v in programs.items()}, target=expected["target"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    for side in ("serial", "combined"):
        parser.add_argument("--" + side, nargs=2, type=Path, required=True, metavar=("CLOT", "ZONES"))
    parser.add_argument("--rounds", type=int, default=12)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 6 or args.rounds % 2:
        parser.error("require even rounds >= 6, without -O")
    report = dict(start=inventory(), errors=0)
    for i, kind in enumerate(("public", "zones")):
        programs = {side: getattr(args, side)[i].resolve(strict=True) for side in ("serial", "combined")}
        assert len(set(programs.values())) == 2
        with TemporaryDirectory() as tmp:
            report[kind] = compare(kind, programs, Path(tmp).resolve(), args.rounds,
                                   args.fixture.resolve(strict=True))
    report["end"] = inventory()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
