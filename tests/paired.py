import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import tempfile
import time

from bench import linked_worktree, measure
from boundary import BLOOD
from evaluation import expression
from isolated import install_tools, release
from layers import fixture, inputs
from plans import POLICY, invoke
from proof import inspect
from recovery import command
from reference import ROOT, check_tree, run
from retention import pin, lease
from store import LocalStore, NIX, STORE

BUILDS = {"fresh": 18, "warm": 0, "change": 9, "linked": 0, "near": 1}


def control(store):
    source = store.root / "source"
    work = store.root / "without-refresh"
    work.mkdir()
    for name in ("src", "pkg"):
        shutil.copytree(source / name, work / name)
    shutil.copyfile(source / "workspace.blood", work / "workspace.blood")
    installer = work / "src/cli/install.blood"
    text = installer.read_text()
    proposal = "    matching_root(session, snapshot)?\n"
    assert text.count(proposal) == 1
    installer.write_text(text.replace(proposal, "    .None\n"))
    cli = work / "clot"
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="clot-control-") as cache:
        env = dict(store.env, BLOOD_OFFLINE="1", BLOOD_NO_VERDICT_CACHE="1", BLOOD_CACHE_DIR=cache)
        run([BLOOD, "load", "--stage-only", "."], work, env)
        run([BLOOD, "check", "src"], work, env)
        run([BLOOD, "build", "--release", "clot.main", "-o", cli], work, env)
    return install_tools(store, cli, store.root / "verifier", "control", source / "tests/isolated.nix") / "bin/clot"


def run_trial(store, binary, label, trace, work, fixtures, index, expected, companions=None):
    project = work / "work"
    prior = None
    outputs = set()
    env = store.env
    if companions:
        roots = work / "pins"
        roots.mkdir(mode=0o700)
        env = dict(env, CLOT_ROOTS=str(roots))
    for step, count in BUILDS.items():
        if step in ("fresh", "change"):
            scenario, mirror = fixtures[step]
            files = inputs(project, mirror.parent, "npm")
        elif step == "linked":
            other = work / "linked"
            linked_worktree(project, other, files + (["clot.lock"] if companions else []), store.env)
            project = other
        elif step == "near":
            lock = project / "package-lock.json"
            lock.write_bytes(lock.read_bytes() + b"\n")
        live = project / "node_modules"
        assert live.is_symlink() == (step not in ("fresh", "linked"))
        inode = live.lstat().st_ino if step == "warm" else None
        frozen = [(project / name).read_bytes() for name in files] + [POLICY.read_bytes()]
        plan = invoke(binary, "npm", project)
        assert not plan.returncode and plan.stdout == frozen[2]
        trace.write_bytes(b"")
        args = command(binary, project, "npm", mirror)
        if companions:
            args.append("--locked")
            if step in companions:
                lock_bytes = companions[step]
                (project / "clot.lock").write_bytes(lock_bytes)
            assert (project / "clot.lock").read_bytes() == lock_bytes
        sample = measure(args, project, env)
        calls = trace.read_text().splitlines()
        wanted = ["nix"] if label == "refresh" and step == "warm" else ["nix", "nix-store"]
        if companions:
            assert (project / "clot.lock").read_bytes() == lock_bytes
            wanted = ["nix"] if step in companions else []
        assert calls == wanted and sample["builds"] == count, (step, sample, calls, wanted, count)
        assert frozen == [(project / name).read_bytes() for name in files] + [POLICY.read_bytes()]
        assert not inode or live.lstat().st_ino == inode
        tree = live.resolve(strict=True).parent
        assert tree.parent == store.store
        outputs.update(store.closure(tree))
        if companions:
            assert tree.name == json.loads(lock_bytes)["root"]
            assert lease(project, tree).lstat().st_ino == pin(roots, tree).lstat().st_ino
        drv = store.call(STORE, "--query", "--deriver", tree)
        query = expression(project, "npm", binary, mirror)
        if companions or (label == "refresh" and step == "warm"):
            query.extend(["--argstr", "expected", tree])
        start = time.perf_counter_ns()
        recipe = store.call(NIX, "--offline", "eval", "--raw", *query, "drvPath")
        eval_ms = round((time.perf_counter_ns() - start) / 1e6, 3)
        assert drv == recipe and drv.endswith(".drv")
        entries = check_tree(project, scenario, store.env)
        receipt = inspect(project, env=store.env, binary=binary)
        identity = (frozen, receipt, drv, entries)
        assert expected.setdefault(step, identity) == identity, (label, index, step, "different outcome")
        result = json.loads(receipt)
        assert result["root"] == tree.name and len(result["instances"]) == 17
        current = {row["path"] for row in result["instances"]}
        if prior:
            assert (tree.name == prior["root"]) == (step in ("warm", "linked"))
            assert len(current.intersection(x["path"] for x in prior["instances"])) == (9 if step == "change" else 17)
            if step == "near":
                assert result["nar_hash"] == prior["nar_hash"]
        prior = result
        sample.update(round=index, tool=label, step=step, calls=len(calls), eval_ms=eval_ms, root=tree.name,
                      recipe=Path(drv).name, proof=hashlib.sha256(receipt.encode()).hexdigest())
        print(json.dumps(sample), flush=True)
        yield sample, outputs


def prepare_locks(store, binary, fixtures):
    locks, outputs = {}, set()
    with tempfile.TemporaryDirectory(dir=store.root, prefix="mint-") as tmp:
        for step in ("fresh", "change", "near"):
            work = Path(tmp) / step
            scenario, mirror = fixtures["change" if step == "near" else step]
            files = inputs(work, mirror.parent, "npm")
            if step == "near":
                path = work / "package-lock.json"
                path.write_bytes(path.read_bytes() + b"\n")
            frozen = [(work / name).read_bytes() for name in files]
            args = command(binary, work, "npm", mirror)
            args[1] = "lock"
            cost = measure(args, work, store.env)
            locks[step] = (work / "clot.lock").read_bytes()
            assert frozen == [(work / name).read_bytes() for name in files] and cost["builds"] == BUILDS[step]
            tree = store.store / json.loads(locks[step])["root"]
            assert tree.parent == store.store
            assert check_tree(tree, scenario, store.env) == check_tree(mirror.parent / "offline/npm", scenario, store.env)
            outputs.update(store.closure(tree))
            print(json.dumps(dict(mint=step, **cost, root=tree.name)), flush=True)
    store.collect()
    assert outputs and all(not path.exists() for path in outputs)
    return locks


def benchmark(store, rounds, compare_locks=False):
    trace = store.root / "commands"
    refresh = release(store, trace) / "bin/clot"
    ordinary = refresh if compare_locks else control(store)
    assert compare_locks or ordinary.read_bytes() != refresh.read_bytes()
    entries = [(cli.parents[1] / "share/clot/nix/project.nix").read_bytes() for cli in (ordinary, refresh)]
    assert entries[0] == entries[1]
    cases = {step: (name, fixture(store.root / name, step == "change", binary=refresh))
             for step, name in (("fresh", "layers"), ("change", "layers-change"))}
    print(json.dumps(dict(ordinary=ordinary.parents[1].name, refresh=refresh.parents[1].name,
                          entry=entries[0].decode().strip(), rounds=rounds, load=os.getloadavg())), flush=True)
    pair = [("ordinary", ordinary), ("refresh", refresh)]
    locks = None
    if compare_locks:
        locks = prepare_locks(store, refresh, cases)
        pair = [("refresh", refresh), ("retained", refresh)]
    expected, samples = {}, []
    for i in range(rounds):
        for label, binary in pair[::(-1 if i % 2 else 1)]:
            with tempfile.TemporaryDirectory(dir=store.root, prefix="trial-") as temp:
                use = locks if label == "retained" else None
                for row, outputs in run_trial(store, binary, label, trace, Path(temp), cases, i, expected, use):
                    samples.append(row)
            store.collect()
            assert all(not path.exists() for path in outputs), "next cold trial would reuse package results"
            assert ordinary.exists() and refresh.exists()
    for step in BUILDS:
        for label, _ in pair:
            group = [row for row in samples if row["step"] == step and row["tool"] == label]
            assert len(group) == rounds
            times = [row["ms"] for row in group]
            print(json.dumps(dict(summary=step, tool=label, median=statistics.median(times), low=min(times),
                                  high=max(times), eval_ms=statistics.median(row["eval_ms"] for row in group))))
    print(json.dumps(dict(passed=len(samples), errors=0, load=os.getloadavg())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare warm refresh against full registration in an isolated store.")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--companions", action="store_true", help="compare the same release with precomputed companion locks")
    args = parser.parse_args()
    if not __debug__ or args.rounds <= 0 or args.rounds % 2:
        parser.error("use an even number of positive rounds and run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        benchmark(LocalStore(Path(folder)), args.rounds, args.companions)
