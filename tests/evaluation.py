import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from install import NIX, fixture_outputs, output, paths
from plans import JOBS, POLICY, invoke
from recovery import command, prepare, run
from reference import FIXTURES, LOCKS, REGISTRY, ROOT, archive, check_tree, encode, twins


def check_control(before, after):
    if before.resolve() == after.resolve():
        raise AssertionError("choose two different installed releases")
    if before.read_bytes() == after.read_bytes():
        return

    def validator(binary):
        entry = binary.resolve().parents[1] / "share/clot/nix/project.nix"
        keyword, _, hint = entry.read_text().split()
        if keyword != "import" or not hint.endswith("-clot-builder.json"):
            raise AssertionError("missing prepared builder")
        return json.loads(Path(hint).read_text())["core"]

    if validator(before) != validator(after):
        raise AssertionError("choose two hosts built with the identical plan validator")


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
    trees = fixture_outputs()
    packages = set()
    for index, (case, manager) in enumerate([*JOBS, ("twins", "npm")]):
        root = trees[index] if case != "twins" else None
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


def prepare_warm(project, binary, width):
    if not width:
        prepare(project, "npm", "base")
        return FIXTURES / "archives"

    mirror = project / "archives"
    mirror.mkdir(parents=True)
    deps = {f"clot-wide-{i:03}": "1.0.0" for i in range(width)}
    root = dict(name="wide", version="1.0.0", dependencies=deps)
    packages = {"": root}
    for name, version in deps.items():
        data = archive(dict(name=name, version=version), f'module.exports = "{name}";\n', 0)
        file = f"{name}-{version}.tgz"
        (mirror / file).write_bytes(data)
        sri = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        packages["node_modules/" + name] = dict(version=version, integrity=sri, resolved=f"{REGISTRY}/{name}/-/{file}")
    lock = dict(name="wide", version="1.0.0", lockfileVersion=3, requires=True, packages=packages)
    (project / "package.json").write_bytes(encode(dict(root, private=True)))
    (project / "package-lock.json").write_bytes(encode(lock))
    plan = invoke(binary, "npm", project)
    plan.check_returncode()
    if len(json.loads(plan.stdout)["instances"]) != width:
        raise AssertionError("incomplete wide plan")
    (project / "npm.plan.json").write_bytes(plan.stdout)
    return mirror


def compare(binaries, project, runs, width):
    mirror = prepare_warm(project, binaries["before"], width)
    run(command(binaries["before"], project, "npm", mirror))
    live = project / "node_modules"
    root = live.resolve(strict=True).parent
    inode = live.lstat().st_ino
    drv = output(["nix-store", "--query", "--deriver", root])
    if width and len(paths(project)) != width:
        raise AssertionError("incomplete install")
    print(json.dumps(dict(width=width or 4, root=root.name, recipe=Path(drv).name)))
    inputs = [project / name for name in ["package.json", LOCKS["npm"], "npm.plan.json"]] + [POLICY]
    before = [p.read_bytes() for p in inputs]
    records = []
    for i in range(runs):
        for stage in ["eval", "build", "install"]:
            for label in list(binaries)[::(-1 if i % 2 else 1)]:
                binary = binaries[label]
                if stage == "eval":
                    args = evaluate(project, "npm", binary, mirror)
                    expected = drv
                elif stage == "build":
                    args = [*NIX, "build", "--no-link", "--print-out-paths",
                            *expression(project, "npm", binary, mirror)]
                    expected = str(root)
                else:
                    args = command(binary, project, "npm", mirror)
                    expected = f"{live} -> {os.readlink(live)}"
                result, ms = printed(args, project)
                if result != expected or live.lstat().st_ino != inode or live.resolve().parent != root:
                    raise AssertionError((stage, label, result, expected))
                if [p.read_bytes() for p in inputs] != before:
                    raise AssertionError("mutated frozen inputs")
                if stage == "install":
                    check_tree(project, "wide" if width else "base", os.environ)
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
    parser.add_argument("--width", type=int, default=0, help="time a synthetic npm project with 1–128 direct pins")
    args = parser.parse_args()
    if not 0 <= args.width <= 128:
        parser.error("unsupported width")
    binaries = {"before": args.before.resolve(strict=True), "after": args.after.resolve(strict=True)}
    if args.runs < 0 or len(set(binaries.values())) != 2:
        parser.error("use two different releases and a nonnegative run count")
    print(json.dumps(dict(load=os.getloadavg(), nix=output(["nix", "--version"]),
                          binaries={k: p.parent.parent.name for k, p in binaries.items()})))
    try:
        check_control(args.before, args.after)
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="compare-") as scratch:
            count = verify(binaries, Path(scratch))
            measured = compare(binaries, Path(scratch) / "warm", args.runs, args.width) if args.runs else 0
    except Exception:
        print(json.dumps(dict(errors=1)))
        raise
    print(json.dumps(dict(errors=0, roots=len(JOBS) + 1, packages=count, measurements=measured,
                          load=os.getloadavg())))
