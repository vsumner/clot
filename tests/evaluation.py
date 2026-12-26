import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from install import NIX, output, paths
from plans import JOBS, POLICY, invoke
from recovery import command, prepare, run
from reference import FIXTURES, LOCKS, ROOT, check_tree, twins


def expression(project, manager, binary, mirror=FIXTURES / "archives"):
    entry = (binary.parent.parent / "share/clot/nix/project.nix").resolve(strict=True)
    return ["--file", entry, "--argstr", "project", project, "--argstr", "adapter", manager,
            "--argstr", "mirror", mirror, "--argstr", "policy", POLICY]


def evaluate(project, manager, binary, mirror=FIXTURES / "archives"):
    return [*NIX, "eval", "--raw", *expression(project, manager, binary, mirror), "drvPath"]


def printed(args, cwd):
    start = time.perf_counter_ns()
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=120)
    ms = (time.perf_counter_ns() - start) / 1e6
    if p.returncode or "building '/nix/store/" in p.stderr or "evaluating pinned flake" in p.stderr:
        raise AssertionError((args, p.returncode, p.stderr[-800:]))
    return p.stdout.strip(), round(ms, 3)


def check_release(binary, project, mirror):
    root = (project / "node_modules").resolve(strict=True).parent
    drv = output(["nix-store", "--query", "--deriver", root])
    other, _ = printed(evaluate(project, "npm", binary, mirror), project)
    if not drv.endswith(".drv") or other != drv:
        raise AssertionError((project, root, drv, other))
    return Path(drv).name


def verify(binaries, scratch):
    targets = [".#" + tool + {"base": "", "change": "-change", "peers": "-peers"}[case]
               for case, tool in JOBS]
    trees = output([*NIX, "build", "--no-link", "--print-out-paths", *targets]).splitlines()
    if len(trees) != len(JOBS):
        raise AssertionError(trees)
    packages = set()
    for index, (case, manager) in enumerate([*JOBS, ("twins", "npm")]):
        root = Path(trees[index]) if case != "twins" else None
        for label, binary in binaries.items():
            project = scratch / f"{manager} {case} {label}"
            if case == "twins":
                twins(project)
                plan = invoke(binary, manager, project)
                plan.check_returncode()
                (project / "npm.plan.json").write_bytes(plan.stdout)
            else:
                prepare(project, manager, case)
            actual, _ = printed(evaluate(project, manager, binary), project)
            run(command(binary, project, manager))
            installed = (project / "node_modules").resolve(strict=True).parent
            if root is None:
                root = installed
            drv = output(["nix-store", "--query", "--deriver", root])
            expected = paths(root)
            if not drv.endswith(".drv") or actual != drv or installed != root or paths(project) != expected:
                raise AssertionError((case, manager, label, root, installed, drv, actual))
            check_tree(project, case, os.environ)
        packages.update(expected.values())
        print(json.dumps(dict(case=case, adapter=manager, root=root.name, recipe=Path(drv).name,
                              packages={k: v.name for k, v in expected.items()})))
    return len(packages)


def compare(binaries, project, runs):
    prepare(project, "npm", "base")
    run(command(binaries["before"], project, "npm"))
    live = project / "node_modules"
    root = live.resolve(strict=True).parent
    inode = live.lstat().st_ino
    drv = output(["nix-store", "--query", "--deriver", root])
    inputs = [project / name for name in ["package.json", LOCKS["npm"], "npm.plan.json"]] + [POLICY]
    before = [p.read_bytes() for p in inputs]
    records = []
    for i in range(runs):
        for stage in ["eval", "build", "install"]:
            for label in list(binaries)[::(-1 if i % 2 else 1)]:
                binary = binaries[label]
                if stage == "eval":
                    args = evaluate(project, "npm", binary)
                    expected = drv
                elif stage == "build":
                    args = [*NIX, "build", "--no-link", "--print-out-paths", *expression(project, "npm", binary)]
                    expected = str(root)
                else:
                    args = command(binary, project, "npm")
                    expected = f"{live} -> {os.readlink(live)}"
                result, ms = printed(args, project)
                if result != expected or live.lstat().st_ino != inode or live.resolve().parent != root:
                    raise AssertionError((stage, label, result, expected))
                if [p.read_bytes() for p in inputs] != before:
                    raise AssertionError("mutated frozen inputs")
                if stage == "install":
                    check_tree(project, "base", os.environ)
                row = dict(round=i, stage=stage, release=label, ms=ms)
                records.append(row)
                print(json.dumps(row), flush=True)
    for stage in ["eval", "build", "install"]:
        for label in binaries:
            times = [r["ms"] for r in records if r["stage"] == stage and r["release"] == label]
            print(json.dumps(dict(summary=stage, release=label, median=statistics.median(times),
                                  low=min(times), high=max(times))))
    return len(records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check Clot store identity and compare warm command times.")
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--runs", type=int, default=10, help="rounds per stage, 0 checks paths only")
    args = parser.parse_args()
    binaries = {"before": args.before.resolve(strict=True), "after": args.after.resolve(strict=True)}
    if args.runs < 0 or len(set(binaries.values())) != 2:
        parser.error("use two different releases and a nonnegative run count")
    print(json.dumps(dict(load=os.getloadavg(), nix=output(["nix", "--version"]),
                          binaries={k: p.parent.parent.name for k, p in binaries.items()})))
    try:
        if args.before.read_bytes() != args.after.read_bytes():
            raise AssertionError("compiled Blood binaries differ")
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="compare-") as scratch:
            count = verify(binaries, Path(scratch))
            measured = compare(binaries, Path(scratch) / "warm", args.runs) if args.runs else 0
    except Exception:
        print(json.dumps(dict(errors=1)))
        raise
    print(json.dumps(dict(errors=0, roots=len(JOBS) + 1, packages=count, measurements=measured,
                          load=os.getloadavg())))
