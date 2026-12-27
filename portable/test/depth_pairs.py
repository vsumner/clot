"""Run a trace or six alternating pairs in fresh private Nix stores at one path."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from depth_control import confirm_keys, force_source, timings, trace_compiler
from depth_counts import ARMS, FORCE, check_counts
from depth_oracle import inspect, observation
from depth_paths import paths, slot, verify
from fan_cases import apply, check_objects
from fixture import ROOT
from isolated import Scratch
from ts_fixture import emitted, identity
from ts_pairs import install


def indexes(extra, rows, layered, uneven):
    names = (["utils", "core", "dom"] if uneven else ["utils", "core"]) if layered else []
    assert len(extra) == len(names)
    expected = {identity([{m: r[slot(m, True)]} for r in rows]) for m in names}
    assert all(p.endswith("-clot-zones-tree") for p in extra)
    assert {identity(json.loads((Path(p) / "index.json").read_bytes())) for p in extra} == expected
    return len(extra)


def trial(home, cli, batch, arm, oracle, profile, jobs):
    layered = arm != "direct"
    force = FORCE[arm]
    store = Scratch(home)
    run = store.driver(cli)
    run.env["NIX_CONFIG"] += f"\nmax-jobs = {jobs}\ncores = 1"
    if force:
        force_source(store, force)
    if profile:
        trace_compiler(store)
        run.env["NIX_CONFIG"] += "\nkeep-build-log = true\ncompress-build-log = false"
    assert not store.command("nix", "path-info", "--offline", "--all")
    projects, parent = batch.link(home)
    seeded, seed = install(store, run, projects, {})
    common, = {(p / ".clot-ci").resolve(strict=True) for p in projects.values()}
    initial = paths(common, batch, layered)
    assert emitted(common, batch.members) == oracle["original"] and set(initial.values()) <= seeded.keys()
    holds = indexes(seeded.keys() - set(initial.values()), [initial], layered, batch.uneven)
    branches = apply(projects, batch.base, batch.cases, parent)
    current, edits = install(store, run, projects, seeded, profile=profile)
    locations, stats, bound = verify(batch, layered, projects, initial, oracle, force=force)
    check_counts(batch, arm, stats["new"])
    added = current.keys() - seeded.keys()
    assert bound <= added
    assert indexes(added - bound, locations.values(), layered, batch.uneven) == holds
    assert len(added) == sum(stats["new"].values()) + batch.size + holds
    checked = confirm_keys(batch, initial, locations, current, force) if layered else 0
    assert checked == sum(1 + n for m, n in stats["new"].items() if m != "utils" and force in (m, "all"))
    rows = [observation((folder / ".clot-ci").resolve(strict=True), batch.cases[name][2],
                        types=profile, uneven=batch.uneven) for name, folder in projects.items()]
    probe = inspect(home, run.env, rows)
    check_objects(home)
    result = dict(stats=stats, seed=seed, edits=edits, probe=probe, git=identity(branches),
                  parent=parent, providerKeys=checked, indexes=holds)
    if profile:
        observed = timings(store, {p: drv for p, drv in current.items()
                                    if "-clot-zone-" in Path(p).name or "-clot-ts-compile-" in Path(p).name})
        for row in observed:
            row["phase"] = "seed" if str(home / "store" / row["output"]) in seeded else "edits"
        assert len(observed) == len(batch.members) + sum(stats["new"].values())
        result["compiles"] = sorted(observed, key=lambda r: r["start"])
    store.validate()
    return result


def paired(batch, tools, oracle, daemon, *, profile, control, reverse, jobs):
    samples, signatures = [], {}
    arms = ARMS[control]
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-depth-", suffix=".noindex") as temp:
        root = Path(temp)
        for i in range(1 if profile else 6):
            for arm in (reversed(arms) if i % 2 != reverse else arms):
                engine = "direct" if arm == "direct" else "layered"
                row = trial(root, tools[engine], batch, arm, oracle, profile, jobs)
                qualified = daemon["arms"][engine]
                assert row["git"] == qualified["git"] and row["parent"] == qualified["parent"]
                assert row["stats"]["outputs"] == qualified["stats"]["outputs"]
                stamps = [row[label][key] for label in ("seed", "edits") for key in ("targets", "derivations")]
                signature = (row["stats"], stamps, row["probe"])
                assert signatures.setdefault(arm, signature) == signature
                samples.append(dict(pair=i + 1, arm=arm, **row))
                print(batch.name, i + 1, arm, row["edits"]["ms"], "ms", row["edits"]["builds"], "builds", flush=True)
                with TemporaryDirectory(dir=ROOT, prefix="zone-gc-depth-", suffix=".noindex") as retired:
                    root.rename(Path(retired) / "used")
                    root.mkdir(mode=0o700)
            for field in ("producers", "tools", "outputs"):
                assert samples[-1]["stats"][field] == samples[-2]["stats"][field]
            assert samples[-1]["probe"] == samples[-2]["probe"]
            if control == "cost":
                assert samples[-1]["edits"]["builds"] == samples[-2]["edits"]["builds"]
    return dict(jobs=jobs, cores=1, store="fresh local", samples=samples, reverse=reverse,
                profiled=profile, control=control)
