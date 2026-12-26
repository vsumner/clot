"""Prove isolation in two, sixteen or one hundred distinct Mac Git worktrees."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from time import perf_counter_ns

from branches import ms, revision
from fixture import ROOT
from linked import Linked, git, zone_files
from live_checks import call
import live_native as native
from live_observe import profile, stamp, verify
from live_pair import save, switch
from reference import sha
from trials import BLOCK, DAEMON, inventory, measure
from zones import Experiment

PHASES = ("base", "write", "replace", "refresh")


def report(message):
    print(message, file=sys.stderr, flush=True)


def parallel(fn, rows):
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(fn, rows))


def prepare(work, scratch, options):
    store = scratch / "store"
    base = work / "main"
    native.seed(base, store)
    (base / ".gitignore").write_text("node_modules\n/.clot-ci\n")
    repo = Linked(base, zone_files(base))
    parent = git(base, "rev-parse", "HEAD").decode()
    projects = {key: repo.create(work / key, branch=key) for key in options}
    oracles = {key: scratch / key for key in options}

    def create(key):
        path = projects[key]
        lock = native.seed(oracles[key], store, **options[key])
        switch(path, oracles[key])
        git(path, "commit", "-qam", "Pin " + key)
        head, base_id, branch = git(path, "rev-parse", "HEAD", "HEAD^", "HEAD^{tree}").decode().splitlines()
        assert base_id == parent and git(path, "branch", "--show-current").decode() == key
        assert not git(path, "status", "--porcelain")
        assert git(path, "rev-parse", "--path-format=absolute", "--git-common-dir") == os.fsencode(base / ".git")
        assert (path / native.LOCK).read_bytes() == lock
        return dict(head=head, tree=branch, lock=sha(lock), **options[key])

    rows = dict(zip(options, parallel(create, options), strict=True))
    registered = git(base, "worktree", "list", "--porcelain").decode().splitlines()
    assert {Path(line[9:]) for line in registered if line.startswith("worktree ")} == {base, *projects.values()}
    for field in ("head", "tree", "lock", "patch"):
        assert len({row[field] for row in rows.values()}) == len(rows)
    report(f"Verified {len(projects)} distinct branches, Git trees and independently generated pnpm locks.")
    return projects, oracles, rows


def edit(projects, phase):
    for key, root in projects.items():
        path = root / "reader/index.js"
        if phase == "write":
            native.edit(path, key + "-write")
        elif phase == "replace":
            save(path, key + "-save")


def reference(oracles, options, store):
    controls = {}
    apps = {key: path / "app" for key, path in oracles.items()}
    for phase in PHASES:
        if phase in ("base", "refresh"):
            parallel(lambda path: native.install(path, store), oracles.values())
        else:
            edit(oracles, phase)
        controls[phase] = verify(apps, options, phase)
        report(f"pnpm {phase}: {controls[phase]['readers']} readers, both orders.")
    return controls


def install(run, projects, mode, *, force=False, tracked=False, changes=None, targets=None):
    prefix = BLOCK if tracked else DAEMON
    env = dict(run.env, PATH="/no-programs") if tracked else run.env
    flags = ["--nix"] if force else []
    if len(projects) == 1:
        args = ["install", *projects.values(), mode, *flags]
    else:
        args = ["install-many", mode, *flags, *projects.values()]
    out, cost = measure([*prefix, run.cli, *args], run.work, env, derivations=True)
    reply = json.loads(out)
    receipts = [reply] if len(projects) == 1 else reply["installs"]
    rows, changed = {}, set()
    for key, row in zip(projects, receipts, strict=True):
        assert row["mode"] == mode[2:] and row["observations"] == 11
        assert row["route"] == ("tracked" if tracked else "nix")
        if row["changed"]:
            changed.add(key)
        rows[key] = row["target"]
        link = projects[key] / ("node_modules" if mode == "--live" else ".clot-ci")
        lease = link.resolve().parent / "lease" if mode == "--live" else link
        anchor = run.roots / row["target"]["root"]
        assert os.path.samestat(lease.lstat(), anchor.lstat()) and anchor.lstat().st_nlink == 2
    assert changed == (set(projects) if changes is None else changes)
    if targets is not None:
        assert rows == targets
    assert not tracked or not cost["builds"]
    return rows, dict(**cost, changed=len(changed), routes=len(rows), targets=stamp(rows))


def proofs(run, projects, rows, live, frozen):
    def inspect(key):
        root = projects[key]
        backing, ci = (call(run, "proof", root, mode) for mode in ("--live", "--frozen"))
        assert backing["target"] == live[key] and ci["target"] == frozen[key]
        assert len(backing["paths"]) == 3 and len(ci["paths"]) == 8
        assert backing["bindings"] == ci["bindings"] and ci["observed"] == backing["observed"]
        assert ci["bindings"][rows[key]["anchor"]]["reader"] == "reader"
        pins = {name: ci["outputs"]["pin-" + name] for name in native.CONSUMERS}
        assert set(ci["outputs"].values()) & set(backing["outputs"].values()) == set(pins.values())
        return pins, ci["outputs"], stamp(ci["observed"])

    pins, outputs = {}, {}
    for key, (pair, paths, evidence) in zip(projects, parallel(inspect, projects), strict=True):
        pins[key], outputs[key] = pair, paths
        rows[key].update(observed=evidence, live=live[key], frozen=frozen[key], outputs=paths)
    for targets in (live, frozen):
        for field in ("root", "drv", "plan_sha256", "closure_sha256"):
            assert len({row[field] for row in targets.values()}) == len(projects)
    counts = {stage: len({obs[stage] for obs in outputs.values() if stage in obs})
              for stage in sorted(set.union(*(set(obs) for obs in outputs.values())))}
    unique = {path for item in outputs.values() for path in item.values()}
    assert len(unique) == sum(counts.values())
    assert len({v for item in pins.values() for v in item.values()}) == sum(counts["pin-" + k] for k in native.CONSUMERS)
    report(f"Verified {2 * len(projects)} complete live and frozen proofs. Distinct CI outputs by role: {counts}")
    return pins, counts


def study(cli, work, scratch, size):
    source = revision()
    start = inventory()
    options = dict(profile(i) for i in range(size))
    run = Experiment(cli, work)
    started = perf_counter_ns()
    projects, oracles, rows = prepare(work, scratch, options)
    preparation = ms(started)
    controls = reference(oracles, options, scratch / "store")
    live, first = install(run, projects, "--live")
    frozen, snapshot = install(run, projects, "--frozen")
    report(f"Initial live and frozen admissions {first['ms']} / {snapshot['ms']} ms.")
    pins, counts = proofs(run, projects, rows, live, frozen)
    apps = {key: root / "app" for key, root in projects.items()}
    ci = {key: root / ".clot-ci/@zone/app" for key, root in projects.items()}
    pointers = {key: os.readlink(p / "node_modules") for key, p in projects.items()}
    actual = {}
    for phase in PHASES:
        edit(projects, phase)
        if phase == "refresh":
            _, cost = install(run, projects, "--live", tracked=True, targets=live)
        view = verify(apps, options, phase, pins=pins)
        held = verify(ci, options, "base", frozen=True, pins=pins)
        assert held["digest"] == controls["base"]["digest"] and view["digest"] == controls[phase]["digest"]
        assert all((os.readlink(p / "node_modules") != pointers[k]) == (phase == "refresh")
                   for k, p in projects.items())
        actual[phase] = dict(live=view, frozen=held)
        report(f"Clot {phase}: {view['readers']} readers, {view['providers']} provider paths, both orders, CI held.")
        if phase == "replace":
            parallel(lambda p: call(run, "proof", p, "--live", reject="refresh"), projects.values())
    _, warm = install(run, projects, "--live", tracked=True, targets=live, changes=set())

    def final(key):
        root = projects[key]
        fresh = call(run, "proof", root, "--live")
        assert fresh["target"] == live[key] and stamp(fresh["observed"]) != rows[key]["observed"]
        call(run, "proof", root, "--frozen", fast=True, reject="admission")
        assert git(root, "diff", "--name-only", "HEAD").decode() == "reader/index.js"
        assert sha((root / native.LOCK).read_bytes()) == rows[key]["lock"]
        assert (root / ".clot-ci").resolve().name == frozen[key]["root"]
        return stamp(fresh["observed"])

    for key, observed in zip(projects, parallel(final, projects), strict=True):
        rows[key]["edited"] = observed
    assert len({item["edited"] for item in rows.values()}) == size
    assert not call(run, "prune", fast=True)["unregistered"]
    assert {p.name for p in run.roots.iterdir() if p.is_symlink()} == {
        item["root"] for item in [*live.values(), *frozen.values()]}
    assert revision() == source
    return dict(schema=1, source=source, cli=str(run.cli), size=size, start=start, end=inventory(),
                preparationMs=preparation, references=controls, observed=actual, counts=counts, cases=rows,
                costs=dict(live=first, frozen=snapshot, refresh=cost, warm=warm))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--size", type=int, choices=(2, 16, 100), required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--keep", action="store_true")
    modes.add_argument("--shared-lock", action="store_true", help="edit linked copies of one identical upstream resolution")
    args = parser.parse_args()
    with TemporaryDirectory(suffix=".noindex") as temp:
        scratch = Path(temp).resolve()
        if args.keep:
            work = Path(mkdtemp(prefix="live-", suffix=".noindex")).resolve()
            report(f"Keeping {work}")
            subprocess.run(["nix", "build", "--offline", "--no-substitute", "--out-link", work / "review-tools",
                            "-f", ROOT / "portable/tools.nix"], check=True, timeout=90)
            assert (work / "review-tools/clot/bin/clot").samefile(args.cli)
        else:
            work = scratch / "work"
            work.mkdir()
        if args.shared_lock:
            from live_shared import shared
            driver = shared
        else:
            driver = study
        print(json.dumps(driver(args.cli.resolve(strict=True), work, scratch, args.size), indent=2))
