"""Alternate fresh-store trials at a fixed physical path after verifying the native build."""
from pathlib import Path
from tempfile import TemporaryDirectory

from fan_cases import apply, check_objects
from fan_counts import check_counts
from fan_oracle import inspect
from fan_paths import paths, verify
from fixture import ROOT
from isolated import Scratch
from ts_fixture import emitted, identity
from ts_pairs import install


def trial(home, cli, batch, arm, oracle, profile, jobs):
    split = arm != "direct"
    source_key = arm == "source"
    store = Scratch(home)
    run = store.driver(cli, baseline=not split)
    if source_key:
        from fan_control import key_by_source
        key_by_source(store)
    run.env["NIX_CONFIG"] += f"\nmax-jobs = {jobs}\ncores = 1"
    assert not store.command("nix", "path-info", "--offline", "--all")
    projects, parent = batch.link(home)
    seeded, seed = install(store, run, projects, {})
    common, = {(p / ".clot-ci").resolve(strict=True) for p in projects.values()}
    initial = paths(common, batch.readers, split)
    assert emitted(common, batch.members) == oracle["original"]
    assert len(seeded) == batch.width + 3 + int(split) and set(initial.values()) <= seeded.keys()
    branches = apply(projects, batch.base, batch.cases, parent)
    current, edits = install(store, run, projects, seeded, profile=profile)
    locations, stats, bound = verify(batch, split, projects, initial, oracle, source_key=source_key)
    check_counts(batch, stats, arm == "split")
    if source_key:
        from fan_control import verify_keys
        verify_keys(batch, initial, locations, current)
    added = current.keys() - seeded.keys()
    indexes = added - bound
    assert bound <= added and len(indexes) == int(split) and all(p.endswith("-clot-zones-tree") for p in indexes)
    roots = {name: (path / ".clot-ci").resolve(strict=True) for name, path in projects.items()}
    probe = inspect(home, run.env, batch, [roots], types=profile)
    assert probe["producers"] == stats["producers"]
    assert probe["consumers"] == (batch.width * batch.size if split else stats["slots"])
    check_objects(home)
    store.validate()
    return dict(stats=stats, seed=seed, edits=edits, probe=probe, git=identity(branches), parent=parent)


def paired(batch, tools, oracle, *, profile, trials, reverse, jobs):
    samples, signatures = [], {}
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as temp:
        root = Path(temp)
        for i in range(trials):
            for arm in (reversed(tools) if i % 2 != reverse else tools):
                row = trial(root, tools[arm], batch, arm, oracle, profile, jobs)
                stamps = [row[label][key] for label in ("seed", "edits") for key in ("targets", "derivations")]
                signature = (row["stats"], stamps)
                assert signatures.setdefault(arm, signature) == signature
                samples.append(dict(pair=i + 1, arm=arm, **row))
                print(batch.name, i + 1, arm, row["edits"]["ms"], "ms", row["edits"]["builds"], "builds")
                with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as retired:
                    root.rename(Path(retired) / "used")
                    root.mkdir(mode=0o700)
            assert samples[-1]["stats"]["producerPaths"] == samples[-2]["stats"]["producerPaths"]
    for field in ("git", "parent"):
        assert len({r[field] for r in samples}) == 1
    assert len({r["stats"]["compiler"] for r in samples}) == 1
    return dict(jobs=jobs, cores=1, store="fresh local", samples=samples, reverse=reverse, profiled=profile)
