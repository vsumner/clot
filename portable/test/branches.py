"""Real Git worktrees with unique npm resolutions on one Apple Silicon Nix daemon."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory, mkdtemp
from time import perf_counter_ns

from fixture import ROOT
from linked import Linked, git, zone_files
import mixed
import reference as npm
from trials import BLOCK, DAEMON, inventory, measure
from twin_checks import changes, proof_of
import two_apps as apps
from zones import Experiment, independent_eval, sources


def pairs(size):
    changes = []
    releases = list(apps.PINS)
    for i, version in enumerate(releases):
        changes.extend([(version, apps.BASE), (apps.BASE, version)])
        changes.extend((version, releases[(i + offset) % len(releases)]) for offset in range(8))
    assert len(changes) == len(set(changes)) == 100 and apps.DEFAULT not in changes
    return changes[:size]


def ms(start):
    return round((perf_counter_ns() - start) / 1e6, 3)


def sha(value):
    return npm.sha(json.dumps(value, sort_keys=True).encode())


def frozen(project):
    return {name: npm.sha(data) for name, data in mixed.inputs(project).items()}


def branch_set(work, fixture, scratch, size):
    main = work / "main"
    apps.projects(fixture, main)
    locks = apps.variants(main, scratch)
    repo = Linked(main, zone_files(main))
    if git(main, "branch", "--show-current") != b"main":
        git(main, "branch", "-m", "main")
    projects = {"main": (main, apps.DEFAULT)}
    for i, pair in enumerate(pairs(size), 1):
        name = f"edit-{i:03}"
        project = repo.create(work / name, branch=name)
        apps.apply(project, locks, pair)
        git(project, "commit", "-qam", "Select get-tsconfig " + " and ".join(pair))
        projects[name] = (project, pair)
    return projects, locks


def verify_git(projects):
    main, _ = projects["main"]
    base = frozen(main)
    parent = git(main, "rev-parse", "HEAD")
    common = git(main, "rev-parse", "--path-format=absolute", "--git-common-dir")
    rows = {}
    for name, (project, pair) in projects.items():
        assert git(project, "branch", "--show-current").decode() == name
        assert git(project, "rev-parse", "--path-format=absolute", "--git-common-dir") == common
        assert not git(project, "status", "--porcelain", "--untracked-files=no")
        if name != "main":
            assert git(project, "rev-parse", "HEAD^") == parent
        revision, tree = git(project, "rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines()
        stamps = frozen(project)
        allowed = {k + "/package-lock.json" for k, v in zip(apps.SIDES, pair, strict=True) if v != apps.BASE}
        assert set(stamps) == set(base) and {k for k in stamps if stamps[k] != base[k]} == allowed
        assert set(git(project, "diff", "--name-only", "main", "HEAD").decode().splitlines()) == allowed
        rows[name] = dict(pair=pair, commit=revision, tree=tree,
                          locks=[stamps[key + "/package-lock.json"] for key in apps.SIDES])
    for key in ("pair", "commit", "tree", "locks"):
        assert len({tuple(row[key]) for row in rows.values()}) == len(projects), key
    listing = git(main, "worktree", "list", "--porcelain").decode().splitlines()
    assert {line[9:] for line in listing if line.startswith("worktree ")} == {str(p) for p, _ in projects.values()}
    return dict(files=base, branches=rows)


def references(fixture, projects, locks, scratch, extras):
    npm.seed_cache(fixture, scratch, extras)
    native = sources(projects["main"][0], scratch / "npm")
    command, env = npm.invocation(scratch, *npm.NPM_CI)
    results = {}
    for i, (name, (project, pair)) in enumerate(projects.items()):
        apps.apply(native, locks, pair)
        expected = frozen(project)
        assert frozen(native) == expected
        samples = {}
        for owner in apps.PROJECTS:
            _, samples[owner] = measure(command, native / owner, env)
        assert frozen(native) == expected
        orders = {}
        oracle = apps.observe(fixture, native, locks, pair, orders=orders)
        assert frozen(native) == expected
        results[name] = dict(node=oracle["result"], orders=orders, oracle=sha(oracle), ci=samples)
        if i % 10 == 0 or i == len(projects) - 1:
            print(f"npm {i}/{len(projects)-1}   {name}   {pair}", file=sys.stderr, flush=True)
    return results


def single(run, fixture, project, mode):
    args = [*DAEMON, run.cli, "install", project / "app", mode, "--mirror", fixture / "mirror"]
    data, sample = measure(args, project, run.env, derivations=True)
    return json.loads(data), sample


def qualify(run, fixture, projects, locks, controls):
    rows, objects, seen = {}, {}, {}
    for i, (name, (project, pair)) in enumerate(projects.items()):
        assert not os.path.lexists(project / "app/node_modules")
        record, cost = single(run, fixture, project, "--tracked")
        assert record["changed"] and record["route"] == "nix"
        proof, paths = proof_of(run, project, record)
        direct = independent_eval(run, project, record, fixture / "mirror")
        orders = {}
        observed = apps.observe(fixture, project, locks, pair, orders=orders)
        assert sha(observed) == controls[name]["oracle"] and orders == controls[name]["orders"]
        link = (project / "app/node_modules").lstat()
        assert link.st_nlink == 2 and os.path.samestat(link, (run.roots / record["target"]["root"]).lstat())
        if i == 0:
            base = paths
        delta = {k: v for k, v in paths.items() if v != base[k]}
        assert delta.keys() == changes(pair)
        for k, v in paths.items():
            version = tuple(pair) if k == "app" else apps.BASE
            for key, value in zip(apps.SIDES, pair, strict=True):
                if k in (key, key + "/get-tsconfig", key + "/tsx", apps.SIDES[key][0]):
                    version = value
            assert seen.setdefault((k, version), v) == v
        for node in proof["paths"]:
            assert objects.setdefault(node["path"], node) == node
        rows[name] = dict(target=proof["target"], direct=direct, outputs=delta, observed=sha(proof["observed"]),
                          oracle=sha(observed), orders=orders, install=cost)
        if i % 10 == 0 or i == len(projects) - 1:
            print(f"Clot {i}/{len(projects)-1}   {len(delta)} changed   {len(objects)} distinct objects",
                  file=sys.stderr, flush=True)
    assert len(seen) == len(objects)
    for key in ("root", "drv", "plan_sha256", "closure_sha256"):
        assert len({v["target"][key] for v in rows.values()}) == len(projects)
    return dict(base=base, objects=objects, branches=rows)


def held_together(run, projects, records):
    names = list(projects)
    for offset in range(0, len(names), 64):
        group = names[offset:offset+64]
        paths = [projects[k][0] / "app" for k in group]
        raw, sample = measure([*BLOCK, run.cli, "install-many", *paths], paths[0], dict(run.env, PATH="/no-nix"))
        items = json.loads(raw)["installs"]
        assert not sample["builds"] and len(items) == len(group)
        for name, item in zip(group, items, strict=True):
            assert item["target"] == records[name]["target"] and not item["changed"] and item["route"] == "tracked"
    for name in names:
        tree = records[name]["target"]["root"]
        link = projects[name][0] / "app/node_modules"
        anchor = run.roots / tree
        assert link.lstat().st_nlink == 2 and os.path.samestat(link.lstat(), anchor.lstat())
        assert link.resolve(strict=True) == Path("/nix/store") / tree
    assert {entry.name for entry in run.roots.iterdir() if entry.is_symlink()} == {records[k]["target"]["root"] for k in names}
    return len(names)


def revision():
    return dict(head=git(ROOT, "rev-parse", "HEAD").decode(),
                dirty=bool(git(ROOT, "status", "--porcelain", "--untracked-files=normal")))


def study(cli, fixture, work, scratch, size):
    extras = apps.prepare(fixture)
    start = inventory()
    source = revision()
    began = perf_counter_ns()
    projects, locks = branch_set(work, fixture, scratch, size)
    setup = ms(began)
    git_inputs = verify_git(projects)
    print(f"Verified main and {size} distinct local Git branches.", file=sys.stderr, flush=True)
    controls = references(fixture, projects, locks, scratch, extras)
    run = Experiment(cli, work)
    results = qualify(run, fixture, projects, locks, controls)
    leases = held_together(run, projects, results["branches"])
    assert verify_git(projects) == git_inputs
    assert source == revision()
    return dict(schema=2, source=source, leases=leases, size=size, cli=str(run.cli), setupMs=setup, start=start, end=inventory(),
                git=git_inputs, npm=controls, clot=results)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--size", type=int, choices=(2, 16, 100), required=True)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(suffix=".noindex") as temp:
        scratch = Path(temp).resolve()
        if args.keep:
            work = Path(mkdtemp(prefix="branches-", suffix=".noindex")).resolve()
            print("Keeping", work, file=sys.stderr, flush=True)
        else:
            work = scratch / "work"
            work.mkdir()
        result = study(args.cli.resolve(strict=True), args.fixture.resolve(strict=True), work, scratch, args.size)
        print(json.dumps(result, indent=2))
