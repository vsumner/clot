"""Alternate retained workspace checks and forced Nix verification on the same inputs."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from branch_profile import TRACE
from branches import revision
from live_native import CONSUMERS
from live_observe import profile, stamp, verify
from live_pair import save
from live_worktrees import install, prepare, report
from trials import BLOCK, DAEMON, inventory
from zones import Experiment

PHASES = ("unchanged", "single", "one", "all")
ARMS = ("tracked", "nix")


def selectors(projects):
    return {key: os.readlink(path / "node_modules") for key, path in projects.items()}


def replace(projects, options, names):
    for key in names:
        path = projects[key]
        source = path / "reader/index.js"
        before = source.read_bytes()
        save(source, "base")
        assert source.read_bytes() == before
        for owner in CONSUMERS:
            assert source.samefile(path / owner / "node_modules/reader/index.js") == (owner == options[key]["anchor"])


def instrument(run, projects, targets, mode):
    if mode == "tracked":
        prefix, env, flags = BLOCK, dict(run.env, PATH="/no-programs"), []
    else:
        prefix, env, flags = DAEMON, run.env, ["--nix"]
    args = [*prefix, sys.executable, "-ISB", "-c", TRACE, run.cli, "install-many", "--live", *flags,
            *projects.values()]
    out = subprocess.check_output(args, env=env, cwd=run.work, timeout=240)
    data = json.loads(out)
    for key, row in zip(projects, data["result"]["installs"], strict=True):
        assert row["target"] == targets[key] and row["route"] == mode and row["changed"]
    spans = data["spans"]
    assert spans["select compile-many"]["calls"] == 1
    assert all(spans[key]["calls"] == len(projects) for key in ("prepare", "stage", "install", "confirm"))
    assert {k: v["calls"] for k, v in spans.items() if k.startswith("nix")} == (
        {} if mode == "tracked" else {"nix build": 1, "nix path-info": 1, "nix store": 1})
    return spans


def study(cli, work, scratch, size, rounds):
    source, start = revision(), inventory()
    run = Experiment(cli, work)
    options = dict(profile(i) for i in range(size))
    projects, _, inputs = prepare(work, scratch, options)
    targets, setup = install(run, projects, "--live")
    apps = {key: project / "app" for key, project in projects.items()}
    pins = {}
    for key, project in projects.items():
        lease = (project / "node_modules").resolve(strict=True).parent / "lease"
        pins[key] = {owner: str((lease / ("pin-" + owner)).resolve(strict=True)) for owner in CONSUMERS}
    base = verify(apps, options, "base", pins=pins)
    traces = {}
    for arm in ARMS:
        replace(projects, options, projects)
        traces[arm] = instrument(run, projects, targets, arm)
        assert verify(apps, options, "base", pins=pins) == base
    report("Profiled full refresh separately. Starting uninstrumented CLI trials.")
    samples = []
    for i in range(rounds):
        key = list(projects)[i * 17 % size]
        pos = i % len(PHASES)
        for j, phase in enumerate(PHASES[pos:] + PHASES[:pos]):
            selected = {key: projects[key]} if phase == "single" else projects
            expected = {k: targets[k] for k in selected}
            changes = {"single": {key}, "one": {key}, "all": set(projects), "unchanged": set()}[phase]
            arms = ARMS[::-1] if (i + PHASES.index(phase)) % 2 else ARMS
            for order, arm in enumerate(arms):
                replace(projects, options, sorted(changes))
                before = selectors(projects)
                _, cost = install(run, selected, "--live", tracked=arm == "tracked", force=arm == "nix",
                                  changes=changes, targets=expected)
                assert not cost["builds"]
                assert {k for k, path in selectors(projects).items() if before[k] != path} == changes
                assert verify(apps, options, "base", pins=pins) == base
                samples.append(dict(round=i, position=j, phase=phase, order=order, arm=arm, **cost))
        report(f"Verified round {i + 1}/{rounds} on {size} worktrees. All peers and selectors match.")
    assert revision() == source
    return dict(schema=1, source=source, cli=str(run.cli), start=start, end=inventory(), size=size, rounds=rounds,
                inputs=stamp(inputs), pins=stamp(pins), setup=setup, observed=base, traces=traces, samples=samples)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--size", type=int, choices=(2, 16, 100), required=True)
    parser.add_argument("--rounds", type=int, default=8)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 32:
        parser.error("choose 1 to 32 paired rounds")
    with TemporaryDirectory(suffix=".noindex") as temp:
        scratch = Path(temp).resolve()
        work = scratch / "work"
        work.mkdir()
        print(json.dumps(study(args.cli, work, scratch, args.size, args.rounds), indent=2))
