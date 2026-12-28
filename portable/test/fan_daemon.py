"""Qualify two cohorts of linked worktrees against the same native builds on the Mac daemon."""
import os
from pathlib import Path
from time import perf_counter_ns

from branches import ms
from fan_cases import check_objects
from fan_counts import check_counts
from fan_oracle import inspect
from fan_paths import closure, paths, verify
from linked import git
from live_checks import call
from ts_cases import check_branch, edit
from ts_checks import compare
from ts_fixture import Native, emitted, identity, sha, unmodified, write
from ts_worktrees import checkout_files, install, parallel
from zones import Experiment


def attest(batch, job, projects, oracle, live, frozen, outputs, parent):
    def observe(name):
        folder = projects[name]
        _, files, _ = batch.cases[name]
        proof = compare(job, folder)
        assert proof["target"] == live[name] and proof["ci"]["target"] == frozen[name]
        assert proof["ci"]["outputs"] == outputs[name]
        expected = oracle["original"] | oracle["edits"][name]
        assert proof["ci"]["artifacts"] == emitted(folder, batch.members) == expected
        reads = [dict(key=k, present=True, digest=sha(v)) for k, v in sorted(files.items())
                 if k not in (".gitignore", "README.md")]
        assert proof["observed"] == reads
        return check_branch(folder, batch.base, files, parent=parent), expected

    checked = dict(zip(projects, parallel(observe, projects), strict=True))
    records = {name: value[0] for name, value in checked.items()}
    assert len({row["head"] for row in records.values()}) == len(projects)
    writable = checkout_files(projects, batch.cases, {name: v[1] for name, v in checked.items()}, batch.members)
    check_objects(job.work)
    listing = git(job.work / "project.git", "worktree", "list", "--porcelain").decode().splitlines()
    assert {Path(row[9:]) for row in listing if row.startswith("worktree ")} == {
        job.work / "project.git", *projects.values()}
    return records, writable


def cohort(batch, cli, home, split, native, oracle):
    home.mkdir()
    job = Experiment(cli, home)
    job.env["NIX_CONFIG"] += "\nmax-jobs = 4\ncores = 1"
    projects, parent = batch.link(home)
    first, *others = projects
    anchor = projects[first]
    costs = {}
    live, costs["live"] = install(job, projects, "live", route="nix", change=True, width=batch.width)
    pinned, costs["seed"] = install(job, projects, "frozen", route="nix", change=True, width=batch.width)
    selectors = {name: os.readlink(p / "node_modules") for name, p in projects.items()}
    assert len(set(selectors.values())) == batch.size
    assert all(len({identity(r) for r in targets.values()}) == 1 for targets in (live, pinned))
    common = (anchor / ".clot-ci").resolve(strict=True)
    initial = paths(common, batch.readers, split)
    assert emitted(common, batch.members) == oracle["original"]

    def build(folder):
        native.build(folder)
        assert emitted(folder, batch.members) == oracle["original"]

    start = perf_counter_ns()
    parallel(build, projects.values())
    costs["seedBuildMs"] = ms(start)
    proof = compare(job, anchor)
    assert proof["target"] == live[first] and proof["ci"]["target"] == pinned[first]
    assert proof["ci"]["outputs"] == initial

    def change(name):
        folder = projects[name]
        files = batch.cases[name][1]
        branch = edit(folder, batch.base, files, parent=parent)
        native.build(folder, force=False)
        assert emitted(folder, batch.members) == oracle["original"] | oracle["edits"][name]
        call(job, "proof", folder, "--frozen", reject="admission", fast=True)
        assert (folder / ".clot-ci").resolve(strict=True) == common
        return branch

    records = {first: change(first)}
    for name in others:
        unmodified(projects[name], batch.base)
        assert emitted(projects[name], batch.members) == oracle["original"]
        assert (projects[name] / ".clot-ci").resolve(strict=True) == common
    start = perf_counter_ns()
    records.update(zip(others, parallel(change, others), strict=True))
    costs["otherEditsMs"] = ms(start)
    current, costs["unchanged"] = install(job, projects, "live", route="tracked", change=False, width=batch.width)
    assert current == live and emitted(common, batch.members) == oracle["original"]
    print(home.name, len(others), "siblings isolated. Stale admission rejected on", batch.size, "edits.")
    frozen, costs["edits"] = install(job, projects, "frozen", route="nix", change=True, width=batch.width)
    outputs, stats, _ = verify(batch, split, projects, initial, oracle)
    check_counts(batch, stats, split)
    print(home.name, stats["files"], "files matched.", stats["newConsumers"], "new consumer paths.")
    checked, writable = attest(batch, job, projects, oracle, live, frozen, outputs, parent)
    assert records == checked
    roots = {name: (folder / ".clot-ci").resolve(strict=True) for name, folder in projects.items()}
    probes = inspect(home, native.env, batch, [projects, roots], types=True)
    assert probes["producers"] == batch.size + stats["producers"]
    assert probes["consumers"] == batch.size * batch.width + (batch.size * batch.width if split else stats["slots"])
    if batch.kind == "types":
        reader = "packages/" + batch.readers[-1]
        edge = anchor / reader / "node_modules/package-a"
        assert edge.is_symlink() and edge.parent.resolve(strict=True).is_relative_to(job.roots)
        target = os.readlink(edge)
        edge.unlink()
        try:
            edge.symlink_to(projects[others[0]] / "packages/package-a")
            compare(job, anchor, reject="wrong workspace route")
        finally:
            edge.unlink(missing_ok=True)
            edge.symlink_to(target)
        last = reader + "/dist/lib/bar.d.ts"
        saved_file = anchor / last
        saved = saved_file.read_bytes()
        try:
            saved_file.write_bytes((projects[others[0]] / last).read_bytes())
            compare(job, anchor, reject="stale generated output " + last)
        finally:
            saved_file.write_bytes(saved)
        assert compare(job, anchor)["ci"]["artifacts"] == oracle["original"] | oracle["edits"][first]
    assert call(job, "prune", fast=True)["unregistered"] == [pinned[first]["root"]]
    assert {p.name for p in job.roots.iterdir() if p.is_symlink()} == {
        row["root"] for row in [*live.values(), *frozen.values()]}
    held = closure(batch, split, live[first], frozen, outputs)
    assert held["paths"] == 2 + stats["producers"] + stats["slots"] + batch.size
    print(home.name, probes["typed"], "type checks across live and CI.", held["paths"], "verified Nix paths.")
    data = dict(parent=parent, git=identity(records), live=live[first], initial=initial, targets=frozen,
                crossedLinkAndTypeRejected=batch.kind == "types",
                outputs=outputs, costs=costs, stats=stats, held=held, probes=probes, writable=writable)
    return data, (job, projects, selectors), records


def qualify(batch, tools, oracle, scratch, work):
    native = Native(scratch, batch.original, batch.archive)
    assert (native.node, native.pnpm) == (oracle["node"], oracle["pnpm"])
    if batch.width == 7:
        folder = write(scratch / "unsupported", batch.base)
        (folder / "packages/package-i").mkdir()
        task = Experiment(tools["split"], scratch)
        for mode in ("live", "frozen"):
            call(task, "plan", folder, "--" + mode, fast=True, reject="too many entries under packages")
    arms, groups = {}, {}
    manifests = []
    for arm, cli in tools.items():
        result, group, records = cohort(batch, cli, work / arm, arm == "split", native, oracle)
        arms[arm], groups[arm] = result, group
        manifests.append(records)
    direct, split = arms.values()
    assert manifests[0] == manifests[1]
    for key in ("git", "parent", "live", "writable"):
        assert direct[key] == split[key]
    for name in batch.cases:
        old, new = (r["outputs"][name] for r in (direct, split))
        assert old["compiler"] == new["compiler"] and old["package-a"] == new["package-a"]
        assert old["root"] != new["root"]

    replay = []
    for trial in range(1, 7):
        for mode in ("live", "frozen"):
            for route in (("tracked", "nix") if trial % 2 else ("nix", "tracked")):
                for arm in (groups if trial % 2 else reversed(groups)):
                    job, projects, _ = groups[arm]
                    wanted = arms[arm]["targets"] if mode == "frozen" else dict.fromkeys(projects, arms[arm]["live"])
                    rows, cost = install(job, projects, mode, route=route, change=False, width=batch.width)
                    assert rows == wanted and cost["builds"] == 0
                    replay.append(dict(mode=mode, trial=trial, arm=arm, **cost))
    for arm, (job, projects, selectors) in groups.items():
        assert all(os.readlink(p / "node_modules") == selectors[k] for k, p in projects.items())
        assert all(emitted(p, batch.members) == emitted(p / ".clot-ci", batch.members)
                   == oracle["original"] | oracle["edits"][k] for k, p in projects.items())
    return dict(arms=arms, branches=manifests[0], replay=replay)
