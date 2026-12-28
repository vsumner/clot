"""Warm declared imports in fresh worktrees. Native managers never need the Clot plan."""

import argparse
import contextlib
import csv
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from bench import linked_worktree, measure
from checkout import linked
from daemon import Daemon
from install import DENY
from layers import fixture, LOCAL
from plans import POLICY
from proof import inspect
from recovery import command as install
from reference import (FIXTURES, LOCKS, ROOT, check_tree, command, environment, registry,
                       registry_data, run, seed)
from retention import lease, pin

ROUTES = ("manager", "retained", "activate")
ORDERS = tuple(itertools.permutations(ROUTES))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def graph(project, env):
    observed = json.loads(run([*DENY, "node", str(ROOT / "tests/imports.cjs"), project], project, env))
    paths = [Path(p) for p in observed.pop("paths")]
    assert len(set(paths)) == len(paths) == len(observed["instances"])
    return observed, paths


def same_value_control(directory, env, expected, paths):
    # Replace a directory entry without modifying an inode shared with any package cache.
    original = paths[0]
    assert original.is_relative_to(directory / "node_modules")
    saved = directory / "held.js"
    alternate = directory / "changed.js"
    value = check_tree(directory, "layers", env)
    alternate.write_bytes(original.read_bytes() + b"\n")
    original.rename(saved)
    try:
        alternate.rename(original)
        assert check_tree(directory, "layers", env) == value
        changed, _ = graph(directory, env)
        assert changed != expected and changed["roots"] == expected["roots"]
        assert sum(p != q for p, q in zip(changed["instances"], expected["instances"])) == 1
    finally:
        saved.replace(original)
    assert graph(directory, env)[0] == expected
    print("payload check caught one changed byte with identical exported values", flush=True)


def index_cache(manager, source, env):
    home = Path(env["HOME"])
    if manager == "bun":
        root = Path(env["BUN_INSTALL_CACHE_DIR"])
    else:
        query = ["npm", "config", "get", "cache"] if manager == "npm" else ["pnpm", "store", "path"]
        root = Path(run([*DENY, *query], source, env))
    root = root.resolve(strict=True)
    assert root.is_relative_to(home) and root.stat().st_dev == source.stat().st_dev
    # A different inode may still share APFS blocks. Do not infer copying from this test.
    seen = {p.stat().st_ino for p in root.rglob("*") if not p.is_symlink() and p.is_file()}
    assert seen
    return str(root.relative_to(home)), seen


def peers(folder):
    manager = "pnpm"
    env = environment(folder / "home")
    source = folder / "generated"
    source.mkdir()
    original = FIXTURES / "peers"
    shutil.copyfile(original / "package.json", source / "package.json")
    with registry(registry_data(0)):
        run([*LOCAL, *command(manager, False)], source, env)
    for file in ("package.json", LOCKS[manager]):
        assert (source / file).read_bytes() == (original / file).read_bytes()
        shutil.copyfile(source / file, folder / file)
    offline = folder / "offline" / manager
    seed(offline, manager, "peers")
    run([*DENY, *command(manager, True)], offline, env)
    assert check_tree(offline, "peers", env) == check_tree(source, "peers", env)
    return FIXTURES / "archives"


class Case:
    def __init__(self, store, folder, mirror, label, count, adapter, inventory):
        self.store, self.mirror, self.label = store, mirror, label
        self.adapter, self.count = adapter, count
        self.key = f"{count}-{adapter}"
        self.source = source = folder / "reference" / adapter
        source.mkdir(parents=True)
        self.names = ("package.json", LOCKS[adapter], "clot.lock")
        for file in self.names[:2]:
            shutil.copyfile(folder / file, source / file)
        self.roots = roots = source.parent / f"{adapter}-roots"
        roots.mkdir(mode=0o700)
        self.env = dict(store.env, **environment(folder / "home"))
        self.retained = dict(self.env, CLOT_ROOTS=str(roots))
        offline = folder / "offline" / adapter
        self.value = check_tree(offline, label, self.env)
        self.graph, initial = graph(offline, self.env)
        if self.key == "17-npm":
            same_value_control(offline, self.env, self.graph, initial)
        nodes = self.graph["instances"]
        assert len(nodes) == count and len(self.graph["roots"]) == (2 if count == 6 else count - 5)
        assert sum(len(p["links"]) for p in nodes) == (6 if count == 6 else 2 * count - 7)
        if count == 6:
            a, b = [p for p in nodes if p["name"] == "clot-adapter"]
            assert a["bytes"] == b["bytes"] and a["links"] != b["links"]
        cache, self.files = index_cache(adapter, source, self.env)
        self.setup = measure([store.binary, "lock", adapter, source, mirror, POLICY], source, self.retained)
        self.frozen = self.inputs(source)
        assert self.frozen[:2] == [(folder / name).read_bytes() for name in self.names[:2]]
        assert not (source / "node_modules").is_symlink()
        self.tree = store.store / json.loads(self.frozen[2])["root"]
        self.anchor = pin(roots, self.tree)
        assert self.anchor.lstat().st_nlink == 1
        control = source.parent / f"{adapter}-check"
        linked_worktree(source, control, self.names, store.env)
        run([*DENY, *install(store.binary, control, adapter, mirror), "--locked"], control, self.retained)
        self.proof = inspect(control, binary=store.binary, env=store.env)
        assert self.tree.name == json.loads(self.proof)["root"]
        self.check(control, "retained")
        proof = digest(self.proof.encode())
        if count != 6:
            expected = inventory["cases"][self.key]
            assert expected["proof"] == proof and expected["root"] == str(self.tree)
        self.receipt = dict(root=self.tree.name, proof=proof,
                            upstream=digest(self.frozen[1]), companion=digest(self.frozen[2]),
                            imports=digest(json.dumps(self.graph, sort_keys=True).encode()),
                            value=digest(self.value.encode()))
        self.info = dict(**self.receipt, cache=cache, setup=self.setup)
        print("ready", self.key, cache, self.setup, flush=True)

    def inputs(self, project):
        assert not (project / f"{self.adapter}.plan.json").exists()
        return [(project / name).read_bytes() for name in self.names] + [POLICY.read_bytes()]

    def check(self, work, route):
        assert self.inputs(work) == self.frozen
        live = work / "node_modules"
        assert check_tree(work, self.label, self.env) == self.value
        observed, entries = graph(work, self.env)
        assert self.graph == observed, (self.key, route, "declared imports differ")
        if route == "manager":
            assert not live.is_symlink() and not (work / ".clot").exists()
            assert all(p.is_relative_to(live) and p.stat().st_dev == work.stat().st_dev for p in entries)
            return sum(p.stat().st_ino in self.files for p in entries)
        assert live.is_symlink() and live.resolve(strict=True).parent == self.tree
        assert lease(work, self.tree).lstat().st_ino == self.anchor.lstat().st_ino
        assert inspect(work, env=self.store.env, binary=self.store.binary) == self.proof
        return ""

    def one(self, i, slot, order):
        binary = self.store.binary
        folder = self.source.parent / f"{self.adapter}-{i}"
        folder.mkdir()
        args, rows = [], []
        for route in order:
            work = folder / route
            linked(self.source, work, self.store.env)
            assert self.inputs(work) == self.frozen and not os.path.lexists(work / "node_modules")
            if route == "manager":
                cmd = command(self.adapter, True)
            elif route == "retained":
                cmd = [*install(binary, work, self.adapter, self.mirror), "--locked"]
            else:
                cmd = [binary, "activate", self.adapter, work, POLICY]
            args.append((work, self.env if route == "manager" else self.retained, cmd))
        # No proof, Node import, Git checkout or shell in between these timed commands.
        for work, env, cmd in args:
            rows.append(measure([*DENY, *cmd], work, env))
        result = []
        for position, (row, (work, _, _)) in enumerate(zip(rows, args)):
            assert row["builds"] == 0
            shared = self.check(work, work.name)
            evidence = self.receipt if work.name != "manager" else dict(self.receipt, root="", proof="")
            result.append(dict(packages=self.count, adapter=self.adapter, round=i, group_position=slot,
                               position=position, route=work.name, **row, hardlinks=shared, **evidence))
        return result


def benchmark(store, rounds):
    inventory = json.loads((ROOT / "docs/daemon.json").read_bytes())
    assert inventory["daemon"] == store.inventory["daemon"]
    versions = {tool: run([*DENY, tool, "--version"], store.root, environment(store.root / "toolhome"))
                for tool in ("node", *LOCKS)}
    cases = []
    for count, label in ((17, "layers"), (128, "layers-limit")):
        folder = store.root / label
        mirror = fixture(folder, binary=store.binary, limit=count == 128)
        for adapter in LOCKS:
            cases.append(Case(store, folder, mirror, label, count, adapter, inventory))
    folder = store.root / "peers"
    mirror = peers(folder)
    cases.append(Case(store, folder, mirror, "peers", 6, "pnpm", inventory))
    assert len(cases) == 7
    graphs = {}
    for case in cases:
        assert graphs.setdefault(str(case.count), case.graph) == case.graph
    details = dict(versions=versions, graphs=graphs, cli=str(store.binary), daemon=store.inventory["daemon"],
                   client=store.inventory["client"], revision=store.revision,
                   cases={c.key: c.info for c in cases}, controls=[], start=os.getloadavg())
    data = []
    for i in range(rounds):
        controls = (("bare", []), ("sandbox", DENY))
        details["controls"].append({name: measure([*prefix, "/usr/bin/true"], store.root, store.env)["ms"]
                                    for name, prefix in (controls[::-1] if i % 2 else controls)})
        shift = i // 2 % len(cases)
        positions = list(range(len(cases)))
        positions = positions[shift:] + positions[:shift]
        for slot, index in enumerate(positions[::-1] if i % 2 else positions):
            order = ORDERS[(i + index) % len(ORDERS)]
            data.extend(cases[index].one(i, slot, order))
        print("completed round", i + 1, len(data), "fresh worktrees", flush=True)
    details["end"] = os.getloadavg()
    for case in cases:
        assert case.anchor.lstat().st_nlink == 2 + 2 * rounds
    assert len(data) == rounds * len(ROUTES) * len(cases)
    return data, details


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--inventory", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 1 or args.inventory.exists():
        parser.error("use a new inventory, positive rounds and run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="daemon-test-") as folder:
        with contextlib.redirect_stdout(sys.stderr):
            samples, inventory = benchmark(Daemon(Path(folder), args.binary, "HEAD"), args.rounds)
    with args.inventory.open("x") as out:
        json.dump(inventory, out, sort_keys=True, indent=2)
        out.write("\n")
    writer = csv.DictWriter(sys.stdout, list(samples[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(samples)
    print("passed", len(samples), "fresh worktrees, errors 0", file=sys.stderr)
