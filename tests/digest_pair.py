"""Compare a frozen serial Clot package to a bounded digest implementation."""

import argparse
import collections
import contextlib
import csv
import hashlib
import itertools
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import tempfile

from bench import measure
from checkout import linked
from daemon import Daemon
from proof import inspect
from recovery import command
from reference import ROOT, check_tree
from retention import deny_nix
from volume import COUNTS, Trial

RELEASES = ("serial", "candidate")
ARMS = tuple(itertools.product(RELEASES, ("locked", "retained")))
BLOCKS = 24


def schedule():
    # A four-treatment Williams design, crossed with every permutation of the sizes.
    orders = list(itertools.permutations(COUNTS))
    for i in range(BLOCKS):
        for slot, count in enumerate(orders[i % 6]):
            shift = (i % 6 + i // 6 + COUNTS.index(count)) % len(ARMS)
            for position, term in enumerate((0, 1, 3, 2)):
                release, mode = ARMS[(term + shift) % len(ARMS)]
                yield i, slot, count, position, release, mode


def check_order():
    for count in COUNTS:
        samples = [x for x in schedule() if x[2] == count]
        assert len(samples) == BLOCKS * len(ARMS)
        frequency = collections.Counter((x[1], x[3], x[4:]) for x in samples)
        assert len(frequency) == 48 and set(frequency.values()) == {2}
        neighbors = collections.Counter((a[4:], b[4:]) for a, b in zip(samples, samples[1:]) if a[0] == b[0])
        assert len(neighbors) == 12 and set(neighbors.values()) == {6}


def timed(args, cwd, env):
    # This cumulative measure excludes the already-running daemon.
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    row = measure(args, cwd, env)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cost = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    return dict(**row, child_cpu_ms=round(cost * 1000, 3))


def corrupt_last(trial):
    store = trial.store
    project = store.root / "last"
    linked(trial.source, project, store.env)
    graph = json.loads((trial.source / "npm.plan.json").read_bytes())
    paths = [trial.mirror / f"{a['name']}-{a['version']}.tgz" for a in graph["archives"]]
    large = [p for p in paths if p.stat().st_size >= 1024 * 1024]
    assert len(large) == 12 and paths.index(large[-1]) > paths.index(large[0])
    changed = large[-1]
    original, info = changed.read_bytes(), changed.stat()
    wrong = original[:-1] + bytes([original[-1] ^ 1])

    def write(path, data):
        path.write_bytes(data)
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        assert path.stat().st_size == info.st_size and path.stat().st_mtime_ns == info.st_mtime_ns

    def reject(work, env):
        args = [*command(store.binary, work, "npm", trial.mirror), "--locked"]
        p = subprocess.run(args, cwd=work, env=env, capture_output=True, text=True, timeout=90)
        assert p.returncode == 2 and not p.stdout and "integrity mismatch" in p.stderr, p
        assert not (work / ".clot/next").is_symlink()

    gate = store.root / "gate"
    gate.mkdir()
    denied, trace = deny_nix(gate, store.env)
    try:
        write(changed, wrong)
        for env in (denied, dict(denied, CLOT_ROOTS=str(trial.roots))):
            reject(project, env)
            assert not trace.exists() and not (project / "node_modules").is_symlink()
        write(changed, original)
        # Change the tarball only after the real offline Nix call, before publication.
        wrapper = gate / "nix"
        wrapper.write_text('#!/bin/sh\nset -eu\n"$ACTUAL" "$@"\n/bin/mv "$ALTERNATE" "$TARGET"\n')
        wrapper.chmod(0o700)
        other = gate / "swap"
        write(other, wrong)
        launch = dict(store.env, ACTUAL=shutil.which("nix", path=store.env["PATH"]),
                      ALTERNATE=str(other), TARGET=str(changed), PATH=str(gate) + os.pathsep + store.env["PATH"])
        live = trial.source / "node_modules"
        inode = live.lstat().st_ino
        reject(trial.source, launch)
        assert changed.read_bytes() == wrong and changed.stat().st_mtime_ns == info.st_mtime_ns
        assert live.lstat().st_ino == inode and live.resolve(strict=True).parent == trial.tree
        assert inspect(trial.source, binary=store.binary, env=store.env) == trial.proof
        assert check_tree(trial.source, "layers", store.env) == trial.native
    finally:
        write(changed, original)
    print("last large archive rejected before and after the Nix call, previous checkout intact", flush=True)


def benchmark(folder, args):
    check_order()
    saved = json.loads((ROOT / "docs/verified/volume.json").read_bytes())
    hosts = {}
    for release in RELEASES:
        binary = getattr(args, release).resolve(strict=True)
        host = binary.parents[1] / "share/clot/host"
        hosts[release] = dict(binary=str(binary), observer=str(host), sha256=hashlib.sha256(host.read_bytes()).hexdigest())
    assert hosts["serial"]["sha256"] != hosts["candidate"]["sha256"]
    print(json.dumps(dict(hosts=hosts), sort_keys=True), flush=True)
    trials = {}
    for count, release in itertools.product(COUNTS, RELEASES):
        root = folder / f"{count}-{RELEASES.index(release)}"
        root.mkdir()
        store = Daemon(root, getattr(args, release), "HEAD")
        trial = Trial(store, count)
        reference = saved[str(count)]
        assert reference["daemon"] == store.inventory["daemon"] and reference["client"] == store.inventory["client"]
        assert reference["cases"]["17-npm"] == trial.identity and reference["plan"] == trial.digest
        assert reference["tar_sha256"] == trial.tars and reference["archive_bytes"] == trial.compressed
        assert (reference["cli"] == str(store.binary)) == (release == "serial")
        trial.controls()
        if count == max(COUNTS):
            corrupt_last(trial)
        trials[count, release] = trial
    for count in COUNTS:
        a, b = (trials[count, r] for r in RELEASES)
        assert (a.frozen, a.proof, a.native) == (b.frozen, b.proof, b.native)
        assert a.anchor.lstat().st_ino != b.anchor.lstat().st_ino
        assert a.store.binary.read_bytes() == b.store.binary.read_bytes()
        assert all((a.mirror / k).read_bytes() == (b.mirror / k).read_bytes() for k in a.tars)
    print("load before timing", os.getloadavg(), flush=True)
    data = []
    for i, slot, count, position, release, mode in schedule():
        t = trials[count, release]
        row = t.install(mode, i, slot, position, meter=timed)
        data.append(dict(release=release, **row))
        if slot == 2 and position == 3:
            print("completed block", i + 1, flush=True)
    print("load after timing", os.getloadavg(), flush=True)
    for trial in trials.values():
        assert trial.anchor.lstat().st_nlink == 2 + BLOCKS
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="daemon-test-") as temp:
        with contextlib.redirect_stdout(sys.stderr):
            samples = benchmark(Path(temp), args)
    writer = csv.DictWriter(sys.stdout, list(samples[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(samples)
    print("passed", len(samples), "installs, errors 0", file=sys.stderr)
