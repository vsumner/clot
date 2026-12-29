"""Reject unbounded planner inputs: symlinks, FIFOs and oversized regular files."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from reference import FIXTURES, ROOT

POLICY = ROOT / "policy.json"
CLI = Path(sys.argv[1]).resolve()
LIMITS = {"package.json": 65536, "package-lock.json": 1048576, "policy.json": 4096}


def run(args, timeout=2):
    started = time.monotonic()
    result = subprocess.run(args, capture_output=True, timeout=timeout)
    elapsed = time.monotonic() - started
    return result, elapsed


def seed(folder):
    shutil.copy(FIXTURES / "base/package.json", folder / "package.json")
    shutil.copy(FIXTURES / "base/package-lock.json", folder / "package-lock.json")
    shutil.copy(FIXTURES / "base/npm.plan.json", folder / "npm.plan.json")


def commands(project, lock, policy):
    mirror = project / "mirror"
    mirror.mkdir(exist_ok=True)
    return {
        "plan": [CLI, "plan", "npm", project / "package.json", lock, policy],
        "lock": [CLI, "lock", "npm", project, mirror, policy],
        "install --locked": [CLI, "install", "npm", project, mirror, policy, "--locked"],
    }


def reject(label, project, lock, policy):
    for name, args in commands(project, lock, policy).items():
        result, elapsed = run(args)
        if result.returncode == 0 or elapsed > 1.5:
            raise AssertionError((label, name, result.returncode, elapsed, result.stderr[-300:]))
        print(f"{label}: {name} rejected in {elapsed:.3f}s exit {result.returncode}")


def main():
    with tempfile.TemporaryDirectory(prefix="bounded-", dir=ROOT) as tmp:
        root = Path(tmp)
        normal = root / "normal"
        normal.mkdir()
        seed(normal)
        planned, elapsed = run([CLI, "plan", "npm", normal / "package.json",
                                normal / "package-lock.json", POLICY], timeout=10)
        if planned.returncode or not planned.stdout or elapsed > 5:
            raise AssertionError(("normal plan", planned.returncode, elapsed, planned.stderr[-300:]))
        print(f"normal plan accepted in {elapsed:.3f}s")

        for command in ("lock", "install --locked"):
            project = root / command.replace(" ", "-")
            project.mkdir()
            seed(project)
            result, elapsed = run(commands(project, project / "package-lock.json", POLICY)[command], timeout=5)
            if elapsed > 1.5:
                raise AssertionError((command, "normal inputs hung", elapsed, result.stderr[-300:]))
            refused = (b"could not read" in result.stderr or b"Invalid" in result.stderr
                       or b"expected a regular" in result.stderr)
            if refused:
                raise AssertionError((command, "normal inputs refused", result.stderr[-300:]))
            print(f"normal {command} passed input checks in {elapsed:.3f}s exit {result.returncode}")

        urandom = root / "urandom"
        urandom.mkdir()
        seed(urandom)
        (urandom / "package-lock.json").unlink()
        (urandom / "package-lock.json").symlink_to("/dev/urandom")
        reject("symlink-/dev/urandom", urandom, urandom / "package-lock.json", POLICY)

        fifo = root / "fifo"
        fifo.mkdir()
        seed(fifo)
        (fifo / "package-lock.json").unlink()
        os.mkfifo(fifo / "package-lock.json")
        reject("fifo", fifo, fifo / "package-lock.json", POLICY)

        huge = root / "huge"
        huge.mkdir()
        seed(huge)
        (huge / "package-lock.json").write_bytes(b'{"lockfileVersion":3}' + b" " * (LIMITS["package-lock.json"] + 1))
        reject("oversized-lock", huge, huge / "package-lock.json", POLICY)

        print("bounded input checks passed")


if __name__ == "__main__":
    main()
