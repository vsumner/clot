import argparse
import base64
import hashlib
import itertools
import json
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import tempfile
import time

from reference import ROOT, archive, run
from store import LocalStore, NIX, STORE

STEPS = ["fresh", "warm", "context", "repack", "changed"]
MODES = ["input", "floating", "named"]
ORDERS = list(itertools.permutations(MODES))
NODE = Path(shutil.which("node")).resolve(strict=True)


def put(mirror, name, module, stamp=0, **extra):
    data = archive(dict(name=name, version="1.0.0", **extra), module, stamp)
    path = mirror / (name + "-1.0.0.tgz")
    path.write_bytes(data)
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


def build(store, mirror, leaf, parent, context, mode):
    args = [NIX, "--store", store.uri, "--offline"]
    if mode != "input":
        args.extend(["--extra-experimental-features", "ca-derivations"])
    args.extend(["build", "--no-link", "--json", "--file", ROOT / "tests/content.nix",
                 "--argstr", "mirror", mirror, "--argstr", "leafHash", leaf,
                 "--argstr", "parentHash", parent, "--argstr", "node", NODE.parents[1],
                 "--argstr", "context", context, "--argstr", "mode", mode,
                 "leaf", "parent"])
    start = time.perf_counter_ns()
    result = subprocess.run(args, env=store.env, cwd=store.root, capture_output=True, timeout=90, text=True)
    elapsed = round((time.perf_counter_ns() - start) / 1e6, 3)
    if result.returncode:
        raise RuntimeError(result.stderr[-1600:])
    paths = {}
    recipes = {}
    for item in json.loads(result.stdout):
        path = Path(item["outputs"]["out"])
        assert path.parent == store.store
        key, = [k for k in ["leaf", "parent"] if path.name.endswith(f"-clot-clot-{k}-1.0.0")]
        paths[key] = path
        recipes[key] = Path(item["drvPath"]).name
    assert len(paths) == 2 and (paths["parent"] / "node_modules/clot-leaf").resolve(strict=True) == paths["leaf"]
    builds = re.findall(r"building '[^']+-clot-clot-(leaf|parent)-1\.0\.0\.drv'", result.stderr)
    return paths, recipes, builds, elapsed


def qualify(store, rounds):
    mirror = store.root / "archives"
    mirror.mkdir()
    parent_hash = put(mirror, "clot-parent", "module.exports = require('clot-leaf');\n",
                      dependencies={"clot-leaf": "1.0.0"})
    rows = []
    print(json.dumps(dict(nix=store.call(NIX, "--version"), rounds=rounds, parent=parent_hash)), flush=True)
    for i in range(rounds):
        prior = {}
        for position, stage in enumerate(STEPS):
            tag = f"{i}-" + ("new" if stage == "changed" else "base")
            leaf_hash = put(mirror, "clot-leaf", f"module.exports = {{tag: '{tag}'}};\n", int(position >= 3))
            context = "one/clot-leaf" if position < 2 else "two/clot-leaf"
            leaf_nar = set()
            for mode in ORDERS[(i+position) % len(ORDERS)]:
                paths, recipes, built, ms = build(store, mirror, leaf_hash, parent_hash, context, mode)
                observed = run([NODE, "-p", "require(process.argv[1]).tag", paths["parent"]], store.root, store.env)
                assert observed == tag
                nar = {k: store.call(STORE, "--query", "--hash", p) for k, p in paths.items()}
                row = dict(round=i, mode=mode, stage=stage, ms=ms, archive=leaf_hash, instance=context,
                           paths={k: v.name for k, v in paths.items()}, recipes=recipes, nar=nar,
                           built=built, observed=observed)
                leaf_nar.add(nar["leaf"])
                if position:
                    old = prior[mode]
                    same = run([NODE, "-p", "require(process.argv[1]) === require(process.argv[2])",
                                store.store / old["paths"]["leaf"], paths["leaf"]], store.root, store.env)
                    assert same in ("true", "false")
                    row["same_module"] = same == "true"
                    reusable = (stage == "warm" or (stage == "repack" and mode != "input")
                                or (stage == "context" and mode == "floating"))
                    assert (row["archive"] == old["archive"]) == (stage in ("warm", "context"))
                    assert (row["instance"] == old["instance"]) == (stage != "context")
                    assert (row["nar"]["leaf"] == old["nar"]["leaf"]) == (stage != "changed")
                    assert (row["nar"]["parent"] == old["nar"]["parent"]) == reusable
                    assert row["same_module"] == reusable
                    for obj in ["leaf", "parent"]:
                        assert (row["paths"][obj] == old["paths"][obj]) == reusable
                        assert (row["recipes"][obj] == old["recipes"][obj]) == (stage == "warm")
                else:
                    reusable = False
                expected = [] if stage == "warm" else ["leaf"] if reusable else ["leaf", "parent"]
                if built != expected:
                    raise AssertionError(("wrong actual builds", row, expected))
                print(json.dumps(row), flush=True)
                prior[mode] = row
                rows.append(row)
            assert len(leaf_nar) == 1
    for mode in MODES:
        for stage in STEPS:
            times = [r["ms"] for r in rows if r["mode"] == mode and r["stage"] == stage]
            print(json.dumps(dict(summary=mode, stage=stage, median=statistics.median(times),
                                  low=min(times), high=max(times))))
    print(json.dumps(dict(samples=len(rows), errors=0)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=12)
    args = parser.parse_args()
    if args.rounds < 1 or not __debug__:
        parser.error("use positive rounds without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        qualify(LocalStore(Path(folder)), args.rounds)
