"""Alternate replays of the two installed engines on the normal Mac daemon."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from branches import revision
from trials import BLOCK, inventory
from ts_cases import edit, forwarding, linked, variants
from ts_fixture import LAB, REV, TOOLS, emitted, identity, prepare
from ts_results import DIRECT, read, same_workload, validate
from ts_worktrees import CACHE, install, parallel
from zones import Experiment


def checkout(home, data, upstream, base, cases):
    run = Experiment(Path(data["cli"]), home)
    projects = linked(home, cases)
    parent = data.get("forwardingParent", REV)

    def apply(name):
        folder = projects[name]
        if parent != REV:
            assert edit(folder, upstream, base, message="Forward the producer return type")["head"] == parent
        change = edit(folder, base, cases[name][1], parent=parent)
        assert change == {key: data["records"][name][key] for key in change}

    parallel(apply, cases)
    return run, projects


def replay(cli, kind):
    start, source = inventory(), revision()
    assert source["dirty"] is False
    typed = kind == "types"
    direct, split = read(kind, 100), read(kind, 100, fresh=True, split=True)
    assert direct["cli"] == DIRECT and split["cli"] == str(cli.resolve(strict=True))
    for data in (direct, split):
        validate(data, 100, typed)
    same_workload(split, direct)
    upstream, _ = prepare()
    base = forwarding(upstream)[0] if typed else upstream
    cases = variants(upstream, 100, typed)
    samples = []
    with TemporaryDirectory(dir=LAB, suffix=".noindex") as temp:
        arms = {"direct": direct, "split": split}
        groups = {}
        for arm, data in arms.items():
            home = Path(temp) / arm
            home.mkdir()
            groups[arm] = checkout(home, data, upstream, base, cases)

        def measure(arm, route, trial):
            job, projects = groups[arm]
            targets, sample = install(job, projects, "frozen", route=route, change=trial == 0)
            assert sample["builds"] == 0
            assert targets == {k: r["ci"] for k, r in arms[arm]["records"].items()}
            samples.append(dict(arm=arm, trial=trial, **sample))
            print(kind, trial, arm, route, sample["ms"], file=sys.stderr, flush=True)

        for arm in arms:
            measure(arm, "nix", 0)
        for trial in range(1, 6):
            for route in (("nix", "tracked") if trial % 2 else ("tracked", "nix")):
                for arm in (arms if trial % 2 else reversed(arms)):
                    measure(arm, route, trial)
        for arm, (job, projects) in groups.items():
            rows = []
            for name, folder in projects.items():
                tree = (folder / ".clot-ci").resolve(strict=True)
                assert identity(emitted(tree)) == direct["records"][name]["hashes"]["pnpm"]
                rows.append(dict(root=str(tree), probe=cases[name][2]))
            response = subprocess.check_output([*BLOCK, TOOLS / "node", CACHE], cwd=job.work, env=job.env,
                                               input=json.dumps(rows).encode(), timeout=90)
            assert json.loads(response) == dict(loads=200, consumers=100, producers=100 if typed else 81)
    assert source == revision()
    return dict(source=source, start=start, end=inventory(), reports={k: identity(v) for k, v in arms.items()},
                samples=samples)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    args = parser.parse_args()
    for kind in ("ts", "types"):
        result = replay(args.cli, kind)
        (LAB / "split" / f"replay-{kind}.json").write_text(json.dumps(result, indent=2) + "\n")
        print("PASS", kind, identity(result))
