import argparse
import itertools
import json
import os
from pathlib import Path
import statistics
import tempfile

from bench import linked_worktree, measure
from evaluation import check_control, check_release
from install import paths
from recovery import command, prepare
from reference import ROOT, check_tree, run

FILES = ["package.json", "package-lock.json", "npm.plan.json"]
STEPS = ["unchanged", "near", "linked"]


def compare(folder, releases, runs):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    main = folder / "project"
    prepare(main, "npm", "base")
    raw = (main / FILES[1]).read_bytes()
    locks = [raw, raw + b"\n"]
    git = ["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "-q", "--detach"]
    projects = {key: folder / key for key in releases}
    linked_worktree(main, next(iter(projects.values())), FILES, env)
    roots = []
    for i, (key, binary) in enumerate(releases.items()):
        project = projects[key]
        if i:
            run([*git, project, "HEAD"], main, env)
        check_control(list(releases.values())[i-1], binary)
        for j in [1, 0]:
            (project / FILES[1]).write_bytes(locks[j])
            run(command(binary, project, "npm"), project, env)
            root = (project / "node_modules").resolve(strict=True).parent
            if not i:
                roots.insert(0, root)
            elif root != roots[j]:
                raise AssertionError("different installer result")
            check_release(list(releases.values())[i-1], project, ROOT / "fixtures/archives")
    if len(set(roots)) != 2 or paths(roots[0]) != paths(roots[1]):
        raise AssertionError("lock bytes must affect only the root")
    orders = list(itertools.permutations(releases))
    print(json.dumps(dict(releases={k: v.parents[1].name for k, v in releases.items()},
                          roots=[p.name for p in roots], load=os.getloadavg())))
    rows = []
    for i in range(runs):
        for position, step in enumerate(STEPS):
            for key in orders[(i + position) % len(orders)]:
                project = projects[key]
                expected = i % 2
                if step == "near":
                    expected = 1 - expected
                    (project / FILES[1]).write_bytes(locks[expected])
                if step == "linked":
                    expected = 0
                    project = folder / f"linked-{key}-{i}"
                    run([*git, project, "HEAD"], main, env)
                live = project / "node_modules"
                if live.is_symlink() != (step != "linked"):
                    raise AssertionError("incorrect starting state")
                previous = live.lstat().st_ino if step == "unchanged" else None
                before = [(project / name).read_bytes() for name in FILES]
                row = measure(command(releases[key], project, "npm"), project, env)
                if (row["builds"] or live.resolve(strict=True).parent != roots[expected]
                        or before != [(project / name).read_bytes() for name in FILES]
                        or before[1] != locks[expected] or (previous and previous != live.lstat().st_ino)):
                    raise AssertionError(("outcome differs", key, i, step))
                if step == "near" and (project / ".clot/roots" / roots[1-expected].name).resolve(strict=True) != roots[1-expected]:
                    raise AssertionError("prior generation lost")
                observed = check_tree(project, "base", env)
                rows.append(dict(round=i, tool=key, step=step, root=roots[expected].name,
                                 observed=json.loads(observed), **row))
                print(json.dumps(rows[-1]), flush=True)
    for key in releases:
        for step in STEPS:
            times = [r["ms"] for r in rows if (r["tool"], r["step"]) == (key, step)]
            if len(times) != runs:
                raise AssertionError("missing measurements")
            print(json.dumps(dict(summary=key, step=step, median=statistics.median(times),
                                  low=min(times), high=max(times))))
    print(json.dumps(dict(passed=len(rows), errors=0, load=os.getloadavg())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare three installed releases with identical hot store inputs.")
    for name in ["before", "refresh", "observed"]:
        parser.add_argument(name, type=Path)
    parser.add_argument("--runs", type=int, default=12)
    args = parser.parse_args()
    releases = {k: getattr(args, k).resolve(strict=True) for k in ["before", "refresh", "observed"]}
    if args.runs < 1 or len(set(releases.values())) != 3:
        parser.error("choose three distinct releases and at least one round")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="observations-") as tmp:
        compare(Path(tmp), releases, args.runs)
