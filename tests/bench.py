"""Measure frozen commands against verified synthetic projects. See docs/experiment.md."""
import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time

from install import paths
from plans import POLICY
from reference import LOCKS, ROOT, check_tree, command, environment, generate, run, seed

TOOLS = ["clot", "npm", "pnpm", "bun"]
STEPS = ["fresh", "unchanged", "changed", "second"]
EXPECTED_BUILDS = {"fresh": 5, "unchanged": 0, "changed": 2, "second": 0}


def measure(args, cwd, env):
    start = time.perf_counter_ns()
    result = subprocess.run(["/usr/bin/time", "-lp", *args], cwd=cwd, env=env, capture_output=True,
                            text=True, timeout=120)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    if result.returncode:
        raise RuntimeError((result.returncode, result.stderr[-1000:], result.stdout[-300:]))
    rss = int(re.search(r"(\d+)\s+maximum resident set size", result.stderr).group(1))
    builds = re.findall(r"building '/nix/store/[^']+\.drv'", result.stderr)
    return dict(ms=round(elapsed, 3), rss_bytes=rss, builds=len(builds))


def trial(binary, tmp, stamp, index):
    fixtures = tmp / "fixtures"
    with contextlib.redirect_stdout(io.StringIO()):
        generate(tmp, True, fixtures, stamp)
    env = environment(tmp / "home")
    env.update(NIX_USER_CONF_FILES="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    mirror = fixtures / "archives"
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(mirror.iterdir()))).hexdigest()
    work = {tool: tmp / "first" / tool for tool in TOOLS}
    before = {}
    for step_index, step in enumerate(STEPS):
        case = "base" if step_index < 2 else "change"
        offset = (index + step_index) % len(TOOLS)
        for tool in TOOLS[offset:] + TOOLS[:offset]:
            directory = work[tool] if step != "second" else tmp / "second" / tool
            manager = "npm" if tool == "clot" else tool
            if step != "unchanged":
                seed(directory, manager, case, fixtures)
            inputs = [directory / "package.json", directory / LOCKS[manager]]
            if tool == "clot":
                plan = directory / "npm.plan.json"
                if step != "unchanged":
                    text = run([binary, "plan", manager, *inputs, POLICY], ROOT, env)
                    plan.write_text(text + "\n")
                inputs.append(plan)
                args = [binary, "install", manager, directory, mirror, POLICY]
            else:
                args = command(tool, True)
            snapshot = [p.read_bytes() for p in inputs]
            if (directory / "node_modules").exists() != (step in ["unchanged", "changed"]):
                raise AssertionError("unexpected initial tree")
            row = measure(args, ROOT if tool == "clot" else directory, env)
            if [p.read_bytes() for p in inputs] != snapshot:
                raise AssertionError("mutated inputs")
            observed = check_tree(directory, case, env)
            if tool == "clot":
                if row["builds"] != EXPECTED_BUILDS[step]:
                    raise AssertionError(f"{step} built {row['builds']} derivations. Use a fresh --stamp range.")
                actual = paths(directory)
                if step == "changed":
                    if {k for k in before if before[k] != actual[k]} != {"clot-b"}:
                        raise AssertionError("unexpected rebuild")
                elif step != "fresh" and actual != before:
                    raise AssertionError("no reuse")
                before = actual
            yield dict(tool=tool, step=step, stamp=stamp, archives=digest, observed=json.loads(observed), **row)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--stamp", type=int, required=True, help="first gzip mtime, choose an unused range")
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    binary = args.binary.resolve()
    history = []
    print(json.dumps(dict(binary=binary.name, release=str(binary.parent.parent.name), load_start=os.getloadavg(),
                          versions={tool: run([tool, "--version"], ROOT, os.environ) for tool in ["nix", "node", *LOCKS]})))
    try:
        for i in range(args.runs):
            with tempfile.TemporaryDirectory(dir=ROOT, prefix="benchmark-") as folder:
                for row in trial(binary, Path(folder), args.stamp + i, i):
                    history.append(row)
                    print(json.dumps(row), flush=True)
    except Exception:
        print(json.dumps(dict(errors=1, passed=len(history))))
        raise
    if len(history) != len(STEPS) * len(TOOLS) * args.runs:
        raise AssertionError("missing runs")
    for tool in TOOLS:
        for step in STEPS:
            rows = [r for r in history if (r["tool"], r["step"]) == (tool, step)]
            times = [row["ms"] for row in rows]
            rss = [row["rss_bytes"] / 1048576 for row in rows]
            print(json.dumps(dict(summary=tool, step=step, runs=len(rows),
                                  median_ms=statistics.median(times), min_ms=min(times), max_ms=max(times),
                                  median_rss_mib=round(statistics.median(rss), 2))))
    print(json.dumps(dict(errors=0, passed=len(history), load_end=os.getloadavg())))


if __name__ == "__main__":
    main()
