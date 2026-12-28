"""Check every linked checkout and keep daemon qualification apart from fresh builds."""
import json
import os
from pathlib import Path
from time import perf_counter_ns

from branches import ms
from depth_counts import check_counts
from depth_native import build
from depth_oracle import execute, inspect, observation
from depth_paths import TOOLS, paths, plan, store_audit, verify
from fan_cases import check_objects
from linked import git
from live_checks import call
from ts_cases import check_branch, edit
from ts_checks import compare
from ts_fixture import emitted, identity, sha, unmodified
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
        assert proof["observed"] == [dict(key=k, present=True, digest=sha(v)) for k, v in sorted(files.items())]
        return check_branch(folder, batch.base, files, parent=parent), expected

    checked = dict(zip(projects, parallel(observe, projects), strict=True))
    records = {name: value[0] for name, value in checked.items()}
    assert len({row["head"] for row in records.values()}) == len(projects)
    edges = {k: {"@floating-ui/" + d: d for d in v} for k, v in batch.edges.items()}
    outputs = {name: v[1] for name, v in checked.items()}
    writable = checkout_files(projects, batch.cases, outputs, batch.members, edges=edges)
    check_objects(job.work)
    repo = job.work / "project.git"
    listing = git(repo, "worktree", "list", "--porcelain").decode().splitlines()
    assert {Path(row[9:]) for row in listing if row.startswith("worktree ")} == {repo, *projects.values()}
    return records, writable


def crossed(job, projects, batch, oracle):
    west, east, *_ = projects.values()
    edge = west / "packages/core/node_modules/@floating-ui/utils"
    assert edge.is_symlink() and edge.parent.resolve(strict=True).is_relative_to(job.roots)
    target = os.readlink(edge)
    edge.unlink()
    try:
        edge.symlink_to(east / "packages/utils")
        compare(job, west, reject="wrong workspace route")
        execute(job.work, job.env, [observation(west, batch.cases[west.name][2])], reject="ERR_ASSERTION")
    finally:
        edge.unlink(missing_ok=True)
        edge.symlink_to(target)
    rejected = ["runtime"]
    if batch.kind == "types":
        last = "packages/utils/dist/index.d.ts"
        saved = (west / last).read_bytes()
        other = (east / last).read_bytes()
        assert other != saved and len(other) == len(saved)
        try:
            (west / last).write_bytes(other)
            compare(job, west, reject="stale generated output " + last)
            execute(job.work, job.env, [observation(west, batch.cases[west.name][2])],
                    reject="Assignment diagnostics [positive=TS2322,exact=TS2322,negative=TS2322]")
            rejected.append("declaration")
        finally:
            (west / last).write_bytes(saved)
    assert compare(job, west)["ci"]["artifacts"] == oracle["original"] | oracle["edits"][west.name]
    return rejected


def cohort(batch, cli, home, layered, oracle):
    home.mkdir()
    job = Experiment(cli, home)
    job.env["NIX_CONFIG"] += "\nmax-jobs = 4\ncores = 1"
    projects, parent = batch.link(home)
    first, *others = projects
    anchor = projects[first]
    costs = {}

    def activate(mode, route, changed):
        return install(job, projects, mode, route=route, change=changed, inputs=len(batch.base))

    live, costs["live"] = activate("live", "nix", True)
    pinned, costs["seed"] = activate("frozen", "nix", True)
    selectors = {name: os.readlink(p / "node_modules") for name, p in projects.items()}
    assert len(set(selectors.values())) == batch.size
    assert all(len({identity(r) for r in targets.values()}) == 1 for targets in (live, pinned))
    common = (anchor / ".clot-ci").resolve(strict=True)
    initial = paths(common, batch, layered)
    assert emitted(common, batch.members) == oracle["original"]
    plan(json.loads((common / ".clot-plan.json").read_bytes()), batch, batch.base, layered)
    plan(call(job, "plan", anchor, "--live", fast=True)["product"], batch, batch.base, layered, live=True)

    def baseline(folder):
        build(folder, job.env)
        assert emitted(folder, batch.members) == oracle["original"]

    start = perf_counter_ns()
    parallel(baseline, projects.values())
    costs["seedBuildMs"] = ms(start)
    proof = compare(job, anchor)
    assert proof["target"] == live[first] and proof["ci"]["target"] == pinned[first]
    assert proof["ci"]["outputs"] == initial
    print(home.name, "seed checked", batch.size, "worktrees", costs["seedBuildMs"], "ms local tsc")

    def change(name):
        folder = projects[name]
        files = batch.cases[name][1]
        branch = edit(folder, batch.base, files, parent=parent)
        build(folder, job.env, force=False)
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
    current, costs["unchanged"] = activate("live", "tracked", False)
    assert current == live and emitted(common, batch.members) == oracle["original"]
    print(home.name, len(others), "siblings isolated. Stale admissions rejected", batch.size)
    frozen, costs["edits"] = activate("frozen", "nix", True)
    outputs, stats, _ = verify(batch, layered, projects, initial, oracle)
    check_counts(batch, "layered" if layered else "direct", stats["new"])
    print(home.name, stats["files"], "outputs matched, new compilations", stats["new"])
    checked, writable = attest(batch, job, projects, oracle, live, frozen, outputs, parent)
    assert records == checked
    rows = [observation(p, batch.cases[k][2], uneven=batch.uneven)
            for k, folder in projects.items() for p in (folder, folder / ".clot-ci")]
    probes = inspect(home, job.env, rows)
    assert probes["typed"] == probes["count"] == 2 * len(projects)
    refused = crossed(job, projects, batch, oracle)
    assert call(job, "prune", fast=True)["unregistered"] == [pinned[first]["root"]]
    assert {p.name for p in job.roots.iterdir() if p.is_symlink()} == {
        row["root"] for row in [*live.values(), *frozen.values()]}
    held = store_audit(batch, layered, live[first], frozen, outputs)
    print(home.name, probes["typed"], "checks across live and CI.", held["paths"], "verified Nix paths.")
    data = dict(parent=parent, git=identity(records), live=live[first], initial=initial, targets=frozen,
                outputs=outputs, costs=costs, stats=stats, held=held, probes=probes, writable=writable,
                rejected=dict(stale=len(records), crossed=refused))
    return data, (job, projects, selectors), records


def qualify(batch, tools, oracle, work, trials):
    arms, groups, manifests = {}, {}, []
    for arm, cli in tools.items():
        data, group, records = cohort(batch, cli, work / arm, arm == "layered", oracle)
        arms[arm], groups[arm] = data, group
        manifests.append(records)
    direct, layered = arms.values()
    assert manifests[0] == manifests[1]
    for key in ("git", "parent", "live", "writable", "probes"):
        assert direct[key] == layered[key]
    for name in batch.cases:
        old, new = (r["outputs"][name] for r in (direct, layered))
        assert all(old[k] == new[k] for k in (*TOOLS, "utils")) and old["root"] != new["root"]
    replay = []
    for trial in range(1, trials + 1):
        for mode in ("live", "frozen"):
            for route in (("tracked", "nix") if trial % 2 else ("nix", "tracked")):
                for arm in (groups if trial % 2 else reversed(groups)):
                    job, projects, _ = groups[arm]
                    wanted = arms[arm]["targets"] if mode == "frozen" else dict.fromkeys(projects, arms[arm]["live"])
                    rows, cost = install(job, projects, mode, route=route, change=False, inputs=len(batch.base))
                    assert rows == wanted and cost["builds"] == 0
                    replay.append(dict(mode=mode, trial=trial, arm=arm, **cost))
        print(batch.name, "warm pair", trial, "verified")
    for job, projects, selectors in groups.values():
        assert all(os.readlink(p / "node_modules") == selectors[k] for k, p in projects.items())
        assert all(emitted(p, batch.members) == emitted(p / ".clot-ci", batch.members)
                   == oracle["original"] | oracle["edits"][k] for k, p in projects.items())
    return dict(arms=arms, branches=manifests[0], replay=replay)
