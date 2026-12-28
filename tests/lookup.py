import argparse
import base64
import contextlib
import csv
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from evaluation import expression, prepare_warm
from isolated import install_tools, release
from plans import POLICY, invoke
from proof import inspect
from recovery import command
from reference import ROOT, archive, check_tree, encode, run
from store import LocalStore, NIX, STORE


def control(store):
    source = store.root / "source"
    work = store.root / "ordinary"
    shutil.copytree(source / "nix", work / "nix")
    for name in ["tests/isolated.nix", "tools/acquire.py", "tools/resolve.cjs"]:
        (work / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(source / name, work / name)
    file = work / "nix/project.nix"
    text = file.read_text()
    line = '    refresh = expected != "";\n'
    assert text.count(line) == 1
    file.write_text(text.replace(line, ""))
    return install_tools(store, store.root / "clot", store.root / "verifier",
                         "control", work / "tests/isolated.nix") / "bin/clot"


def padded(work, mirror, binary):
    lock = work / "package-lock.json"
    doc = json.loads(lock.read_bytes())
    generator = random.Random(483)
    for key, item in doc["packages"].items():
        if not key:
            continue
        name = key.split("/")[-1]
        comment = base64.b64encode(generator.randbytes(1024 * 1024)).decode()
        data = archive(dict(name=name, version="1.0.0"), f'module.exports = "{name}";\n//{comment}\n', 0)
        (mirror / f"{name}-1.0.0.tgz").write_bytes(data)
        item["integrity"] = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    lock.write_bytes(encode(doc))
    plan = invoke(binary, "npm", work)
    plan.check_returncode()
    (work / "npm.plan.json").write_bytes(plan.stdout)


def sample(command, work, env, expected):
    start = time.perf_counter_ns()
    result = subprocess.run(command, cwd=work, env=env, capture_output=True, text=True, timeout=90)
    elapsed = round((time.perf_counter_ns() - start) / 1e6, 3)
    if result.returncode or "building '" in result.stderr or "evaluating pinned flake" in result.stderr:
        raise RuntimeError((result.returncode, result.stderr[-800:]))
    actual = result.stdout.strip()
    if expected is not None and actual != expected:
        raise AssertionError((expected, actual))
    return elapsed, actual


def profile(store, binaries, rounds, width):
    work = store.root / f"work-{width}"
    first = binaries["ordinary"]
    mirror = prepare_warm(work, first, width)
    if width == 16:
        padded(work, mirror, first)
    live = work / "node_modules"
    scene = "wide" if width else "base"
    inputs = [work / name for name in ("package.json", "package-lock.json", "npm.plan.json")] + [POLICY]
    frozen = [file.read_bytes() for file in inputs]
    for binary in binaries.values():
        plan = invoke(binary, "npm", work)
        plan.check_returncode()
        assert plan.stdout == frozen[2]
    phases = {stage: {key: [] for key in binaries} for stage in ["cold-eval", "warm-eval", "warm-install"]}
    count = width or 4
    published = run(command(first, work, "npm", mirror), work, store.env)
    root = live.resolve(strict=True).parent
    inode = live.lstat().st_ino
    assert len(store.closure(root)) == count + 1
    drv = store.call(STORE, "--query", "--deriver", root)
    assert Path(drv).parent == store.store and drv.endswith(".drv")
    receipt = inspect(work, binary=first, env=store.env)
    for stage, times in phases.items():
        for i in range(rounds):
            for key in list(binaries)[::(-1 if i % 2 else 1)]:
                binary = binaries[key]
                if stage == "cold-eval":
                    store.collect()
                    pending = sorted(store.store.glob("*.tgz"))
                    if pending:
                        print("cold setup retained", len(pending), [p.name for p in pending[:3]], file=sys.stderr)
                        store.collect()
                    assert not list(store.store.glob("*.tgz")), "warm inputs left in cold store"
                    assert root.exists() and len(store.closure(root)) == count + 1
                if stage == "warm-install":
                    ms, _ = sample(command(binary, work, "npm", mirror), work, store.env, published)
                    assert live.lstat().st_ino == inode and live.resolve(strict=True).parent == root
                    check_tree(work, scene, store.env)
                    assert receipt == inspect(work, binary=binary, env=store.env)
                else:
                    args = [NIX, "--store", store.uri, "--offline", "eval", "--raw",
                            *expression(work, "npm", binary, mirror), "--argstr", "expected", root, "drvPath"]
                    ms, _ = sample(args, work, store.env, drv)
                    assert len(list(store.store.glob("*.tgz"))) == count
                times[key].append(ms)
                assert frozen == [file.read_bytes() for file in inputs]
                yield (count, stage, i, key, ms, Path(drv).name)
        assert inspect(work, binary=binaries["lookup"], env=store.env) == receipt
        a, b = times.values()
        print(count, stage, "median", statistics.median(a), statistics.median(b),
              "lookup wins", sum(x > y for x, y in zip(a, b)), file=sys.stderr, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare archive lookup with an ordinary flat import.")
    parser.add_argument("--rounds", type=int, default=12)
    args = parser.parse_args()
    if not __debug__ or args.rounds <= 0 or args.rounds % 2:
        parser.error("use positive even rounds and run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        store = LocalStore(Path(folder))
        with contextlib.redirect_stdout(sys.stderr):
            lookup = release(store) / "bin/clot"
        ordinary = control(store)
        assert ordinary.read_bytes() == lookup.read_bytes() and ordinary != lookup
        print("host load", os.getloadavg(), file=sys.stderr)
        rows = csv.writer(sys.stdout, lineterminator="\n")
        rows.writerow(["packages", "step", "round", "variant", "ms", "recipe"])
        for width in (0, 16, 128):
            rows.writerows(profile(store, dict(ordinary=ordinary, lookup=lookup), args.rounds, width))
        print(f"passed={args.rounds * 18} errors=0", "host load", os.getloadavg(), file=sys.stderr)
