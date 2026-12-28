"""Vary compressed mirror bytes at fixed tar contents. Activation accepts no mirror."""

import argparse
import contextlib
import csv
import gzip
import hashlib
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from bench import linked_worktree, measure
from checkout import linked
from daemon import Daemon
from layers import FRONT, fixture, inputs
from plans import POLICY
from proof import inspect
from recovery import command
from reference import ROOT, archive, check_tree
from retention import activate, deny_nix, lease, pin
from store import STORE

COUNTS = (0, 3, 12)
METHODS = ("locked", "retained", "activate")


class Trial:
    def __init__(self, store, count):
        self.store = store
        self.count = count

        def pack(manifest, module, stamp):
            name = manifest["name"]
            if name not in FRONT:
                return archive(manifest, module, stamp)
            extra = [("padding.bin", bytes(1024 * 1024))]
            return archive(manifest, module, stamp, extra=extra, compression=0 if FRONT.index(name) < count else 9)

        self.mirror = fixture(store.root / "fixture", binary=store.binary, stamp=1, pack=pack)
        self.source = store.root / "source"
        files = inputs(self.source, self.mirror.parent, "npm")
        plan = (self.source / files[-1]).read_bytes()
        self.digest = hashlib.sha256(plan).hexdigest()
        self.tars = {}
        self.compressed = 0
        for row in json.loads(plan)["archives"]:
            name = f"{row['name']}-{row['version']}.tgz"
            data = (self.mirror / name).read_bytes()
            self.compressed += len(data)
            self.tars[name] = hashlib.sha256(gzip.decompress(data)).hexdigest()
        assert len(self.tars) == 17
        self.native = check_tree(self.mirror.parent / "offline/npm", "layers", store.env)
        args = command(store.binary, self.source, "npm", self.mirror)
        prep = measure(args, self.source, store.env)
        self.tree = (self.source / "node_modules").resolve(strict=True).parent
        self.proof = inspect(self.source, binary=store.binary, env=store.env)
        self.recipe = store.call(STORE, "--query", "--deriver", self.tree)
        store.record(self.source, "npm", self.mirror, self.tree, self.recipe, self.proof, 17, prep)
        self.identity = store.inventory["cases"]["17-npm"]
        self.roots = store.root / "pins"
        self.roots.mkdir(mode=0o700)
        self.env = dict(store.env, CLOT_ROOTS=str(self.roots))
        args[1] = "lock"
        self.setup = measure(args, self.source, self.env)
        assert not self.setup["builds"]
        self.anchor = pin(self.roots, self.tree)
        self.files = files[:2] + ["clot.lock"]
        self.frozen = self.read(self.source)
        assert json.loads(self.frozen[2])["root"] == self.tree.name
        linked_worktree(self.source, store.root / "control", self.files, store.env)

    def read(self, project):
        return [(project / name).read_bytes() for name in self.files] + [POLICY.read_bytes()]

    def controls(self):
        store = self.store
        project = store.root / "control"
        live = project / "node_modules"
        changed = self.mirror / "clot-entry-00-1.0.0.tgz"
        original = changed.read_bytes()
        changed.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        args = [*command(store.binary, project, "npm", self.mirror), "--locked"]
        denied, trace = deny_nix(store.root, store.env)
        trapped = dict(denied, CLOT_ROOTS=str(self.roots))
        try:
            for env in (denied, trapped):
                p = subprocess.run(args, cwd=project, env=env, text=True, capture_output=True, timeout=20)
                assert p.returncode == 2 and "integrity mismatch" in p.stderr and not live.is_symlink(), p
            activate(store.binary, project, trapped)
            assert live.resolve(strict=True).parent == self.tree and not trace.exists()
            assert inspect(project, binary=store.binary, env=self.env) == self.proof
            assert check_tree(project, "layers", self.env) == self.native
        finally:
            changed.write_bytes(original)

    def install(self, method, i, slot, position, *, meter=measure):
        store = self.store
        project = store.root / f"w-{i}-{method}"
        linked(self.source, project, store.env)
        live = project / "node_modules"
        assert self.read(project) == self.frozen and not live.is_symlink() and not live.exists()
        assert not (project / "npm.plan.json").exists()
        args = [*command(store.binary, project, "npm", self.mirror), "--locked"]
        if method == "activate":
            args = [store.binary, "activate", "npm", project, POLICY]
        env = store.env if method == "locked" else self.env
        sample = meter(args, project, env)
        assert not sample["builds"] and self.read(project) == self.frozen
        assert live.resolve(strict=True).parent == self.tree
        assert str(live.readlink()) == f".clot/roots/{self.tree.name}/node_modules"
        token = lease(project, self.tree).lstat()
        assert (token.st_ino == self.anchor.lstat().st_ino) == (method != "locked")
        assert check_tree(project, "layers", store.env) == self.native
        assert inspect(project, binary=store.binary, env=store.env) == self.proof
        return dict(round=i, group_position=slot, position=position, variant=method, stored=self.count,
                    archive_bytes=self.compressed, **sample, root=self.tree.name, recipe=Path(self.recipe).name,
                    proof=self.identity["proof"], plan=self.digest)


def benchmark(folder, args):
    trials = {}
    for count in COUNTS:
        base = folder / str(count)
        base.mkdir()
        trials[count] = Trial(Daemon(base, args.binary, "HEAD"), count)
        trials[count].controls()
    assert all(t.tars == trials[0].tars and t.native == trials[0].native for t in trials.values())
    assert len({t.tree for t in trials.values()}) == len(COUNTS)
    assert trials[0].compressed < trials[3].compressed < trials[12].compressed
    orders = list(itertools.permutations(METHODS))
    sizes = list(itertools.permutations(COUNTS))
    data = []
    for i in range(args.rounds):
        for slot, count in enumerate(sizes[i % 6]):
            trial = trials[count]
            # Across three six-round blocks, each method visits every slot for each fixed size order.
            methods = orders[(i + COUNTS.index(count) * 2) % 6]
            shift = (i // 6) % len(methods)
            for position, method in enumerate(methods[shift:] + methods[:shift]):
                data.append(trial.install(method, i, slot, position))
        print("round", i, "passed", flush=True)
    for t in trials.values():
        assert t.anchor.lstat().st_nlink == 2 + args.rounds * 2
    return data, {n: dict(**t.store.inventory, tar_sha256=t.tars, seed=t.setup, plan=t.digest,
                          archive_bytes=t.compressed) for n, t in trials.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--rounds", type=int, default=18)
    parser.add_argument("--inventory", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 1 or (args.rounds != 1 and args.rounds % 18) or args.inventory.exists():
        parser.error("use a fresh inventory, 18-round blocks or 1 pilot and no -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="daemon-test-") as temp:
        with contextlib.redirect_stdout(sys.stderr):
            rows, inventory = benchmark(Path(temp), args)
    with args.inventory.open("x") as stream:
        json.dump(inventory, stream, sort_keys=True, indent=2)
        stream.write("\n")
    writer = csv.DictWriter(sys.stdout, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    print("passed", len(rows), "fresh worktrees, errors 0", file=sys.stderr)
