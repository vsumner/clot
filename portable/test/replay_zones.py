"""Replay both archived zone series on the measured and peer-aware Mac CLIs."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from linked import Linked, zone_files
from results import digest, read
from trials import inventory, invoke, variant
from zones import Experiment, behavior, independent_eval


def compare(work, commands, patch, change, target, order):
    source, expected = variant(work, "edit" if change else "base", patch, "darwin", "linux")
    repo = Linked(source, zone_files(source))
    baseline, measures = None, {}
    for arm in order:
        side = work / arm
        side.mkdir()
        run = Experiment(commands[arm], side)
        measures[arm] = {}
        for mode in ("nix", "tracked"):
            project = repo.create(side / mode)
            app = project / "app"
            assert not os.path.lexists(app / "node_modules")
            row, cost = invoke(run, app, ("install", app, "--" + mode), fast=mode == "tracked")
            assert row["target"] == target and row["changed"] and row["route"] == mode
            assert cost["builds"] == 0, "requires the warm archived outputs"
            assert os.path.samestat((app / "node_modules").lstat(), (run.roots / target["root"]).lstat())
            proof = run.proof(project, row)
            if baseline is None:
                baseline = proof
            assert proof == baseline
            behavior(project, expected)
            repo.check(project)
            measures[arm][mode] = cost
        assert (run.roots / target["root"]).lstat().st_nlink == 3
    independent_eval(run, project, row)
    return dict(patch=patch, change=change, order=order, target=digest(target), proof=digest(baseline),
                actual=expected, measures=measures)


def replay(previous, candidate):
    commands = {"measured": previous.resolve(strict=True), "candidate": candidate.resolve(strict=True)}
    assert str(commands["measured"]) == read("combined/zones.json")["cli"]
    assert len(set(commands.values())) == 2
    result = dict(start=inventory(), commands={k: str(p) for k, p in commands.items()}, pairs=[])
    for index, name in enumerate(("zones.json", "combined/zones.json")):
        study = read(name)
        for i, targets in enumerate(study["targets"]):
            patch = study["firstPatch"] + 2 * i
            for change in (False, True):
                order = list(commands)
                if (i + index + change) % 2:
                    order.reverse()
                with TemporaryDirectory() as tmp:
                    target = targets["edit" if change else "admit"]
                    pair = compare(Path(tmp).resolve(), commands, patch, change, target, order)
                    result["pairs"].append(pair)
            print(f"{i + 1} pairs of {name} matched", file=sys.stderr, flush=True)
    assert len({p["target"] for p in result["pairs"]}) == 48
    return dict(result, end=inventory(), errors=0)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit("run replay_zones.py MEASURED_ZONES CANDIDATE_ZONES without -O")
    print(json.dumps(replay(*map(Path, sys.argv[1:])), indent=2))
