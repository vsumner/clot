import argparse
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import tempfile
import time

from recovery import prepare, command
from reference import ROOT, check_tree

TIMER = """#!/bin/sh
echo "child $NAME" >&2
exec /usr/bin/time -p "$PROGRAM" "$@"
"""


def profile(binary, tmp):
    project = tmp / "project"
    prepare(project, "npm", "base")
    args = command(binary, project, "npm")
    subprocess.run(args, check=True, cwd=project, stdout=subprocess.DEVNULL)
    for name in ("nix", "nix-store"):
        wrapper = tmp / name
        wrapper.write_text(TIMER.replace("$PROGRAM", shutil.which(name)).replace("$NAME", name))
        wrapper.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp) + os.pathsep + os.environ["PATH"])
    timings = []
    for _ in range(5):
        start = time.perf_counter()
        p = subprocess.run(args, env=env, cwd=project, capture_output=True, text=True, check=True, timeout=60)
        total = time.perf_counter() - start
        lines = p.stderr.splitlines()
        children = [line.split()[1] for line in lines if line.startswith("child ")]
        times = [float(line.split()[1]) for line in lines if line.startswith("real ")]
        if children not in (["nix"], ["nix", "nix-store"]) or len(children) != len(times):
            raise AssertionError((children, times))
        build, retain = times[0], times[1] if len(times) > 1 else 0.0
        if "building '/nix/store/" in p.stderr:
            raise AssertionError("expected a warm install")
        check_tree(project, "base", env)
        timings.append((total, build, retain))
        print(f"total {total:.3f}s, nix build {build:.2f}s, nix-store {retain:.2f}s")
    for label, column in zip(["total", "nix build", "nix-store"], zip(*timings)):
        print(f"{label} median {statistics.median(column):.3f}s, range {min(column):.3f}–{max(column):.3f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Time the two Nix subprocesses of a warm Clot install.")
    parser.add_argument("binary", type=Path)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="profile-") as temp:
        profile(options.binary.resolve(), Path(temp))
