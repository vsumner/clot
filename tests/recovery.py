import argparse
import json
from pathlib import Path
import os
import shutil
import signal
import subprocess
import tempfile
import time

from install import fixture_outputs
from plans import JOBS, POLICY, invoke
from reference import FIXTURES, LOCKS, ROOT, check_tree, seed, twins


def prepare(project, manager, case):
    seed(project, manager, case)
    name = manager + ".plan.json"
    shutil.copyfile(FIXTURES / case / name, project / name)


def command(binary, project, manager, mirror=FIXTURES / "archives"):
    return [binary, "install", manager, project, mirror, POLICY]


def run(args, failure=None):
    project = args[3]
    inputs = [project / name for name in ["package.json", LOCKS[args[2]], args[2] + ".plan.json"]]
    before = [path.read_bytes() for path in inputs]
    result = subprocess.run(args, cwd=project, capture_output=True, text=True, timeout=120)
    if before != [path.read_bytes() for path in inputs]:
        raise AssertionError("install mutated the inputs")
    if failure:
        if result.returncode != 2 or failure not in result.stderr:
            raise AssertionError((failure, result.stderr, result.returncode))
    elif result.returncode or not (project / "node_modules").is_symlink():
        raise AssertionError((result.returncode, result.stderr))


def interrupt(args, tmp, kill):
    gate = tmp / ("kill" if kill else "edit")
    gate.mkdir()
    wrapper = gate / "nix-store"
    wrapper.write_text("""#!/bin/sh
set -eu
"$REAL_STORE" "$@"
echo retained > "$GATE/ready"
for i in $(seq 1 1000); do
    test ! -e "$GATE/release" || exit 0
    sleep 0.02
done
exit 1
""")
    wrapper.chmod(0o700)
    env = dict(os.environ, REAL_STORE=shutil.which("nix-store"), GATE=str(gate),
               PATH=str(gate) + os.pathsep + os.environ["PATH"])
    with subprocess.Popen(args, cwd=args[3], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True) as process:
        deadline = time.monotonic() + 60
        try:
            while not (gate / "ready").exists():
                if process.poll() is not None:
                    raise AssertionError(("installer exited before retaining the root", process.communicate()))
                if time.monotonic() > deadline:
                    raise TimeoutError("nix-store never registered the root")
                time.sleep(0.02)
            print("before switch", check_tree(args[3], "base", os.environ))
            if kill:
                competitor = subprocess.run(args, cwd=args[3], text=True, capture_output=True, timeout=15)
                if competitor.returncode != 2 or "another install is active" not in competitor.stderr:
                    raise AssertionError(("second writer escaped", competitor.returncode, competitor.stdout, competitor.stderr))
                print("second writer refused", check_tree(args[3], "base", os.environ))
                process.kill()
            else:
                with (args[3] / LOCKS[args[2]]).open("a") as lock:
                    lock.write("\n")
        finally:
            (gate / "release").touch()
        stdout, stderr = process.communicate(timeout=15)
        if kill:
            if process.returncode != -signal.SIGKILL:
                raise AssertionError((stdout, stderr))
        elif process.returncode != 2 or "frozen inputs changed" not in stderr:
            raise AssertionError((stdout, stderr))
    print("after interruption" if kill else "after lock edit", check_tree(args[3], "base", os.environ))


def test(binary, tmp):
    repeated = tmp / "twins"
    twins(repeated)
    result = invoke(binary, "npm", repeated)
    result.check_returncode()
    plan = json.loads(result.stdout)
    if len(plan["archives"]) != 4 or len(plan["instances"]) != 5:
        raise AssertionError("wrong repeated-location inventory")
    (repeated / "npm.plan.json").write_bytes(result.stdout)
    run(command(binary, repeated, "npm"))
    print("cli npm twins", check_tree(repeated, "twins", os.environ))
    project = tmp / "work tree"
    live = project / "node_modules"
    args = command(binary, project, "npm")
    prepare(project, "npm", "base")
    (project / "nix").mkdir()
    (project / "nix/project.nix").write_text('throw "project-supplied build code was read"')
    live.mkdir()
    run(args, "refusing to replace unmanaged")
    live.rmdir()
    live.symlink_to("unmanaged")
    run(args, "refusing to replace unmanaged")
    if os.readlink(live) != "unmanaged":
        raise AssertionError("replaced unrelated symlink")
    live.unlink()
    for excluded in "eotu":
        name = "0" * 31 + excluded + "-clot-npm-tree"
        run([*args, "--expect-root", name], "expected a matching generation name")
        target = f".clot/roots/{name}/node_modules"
        live.symlink_to(target)
        run(args, "refusing to replace unmanaged link")
        assert os.readlink(live) == target
        live.unlink()
    run(args)
    original = os.readlink(live)
    inode = live.lstat().st_ino
    run(args)
    if live.lstat().st_ino != inode:
        raise AssertionError("warm install replaced the live link")
    prepare(project, "npm", "change")
    interrupt(args, tmp, True)
    roots = project / ".clot/roots"
    if os.readlink(live) != original or len(list(roots.iterdir())) != 2:
        raise AssertionError("expected old live pointer and two retained roots")
    for root in roots.iterdir():
        if not root.is_symlink() or root.resolve(strict=True) != Path(os.environ.get("NIX_STORE_DIR", "/nix/store")) / root.name:
            raise AssertionError(f"retained link is wrong for {root.name}")
    interrupt(args, tmp, False)
    prepare(project, "npm", "change")
    stale = project / ".clot/next"
    if stale.is_symlink() or list((project / ".clot").glob("candidate-*")):
        raise AssertionError("aborted install left live staging or temporary roots")
    stale.symlink_to(original)
    run(args)
    if stale.is_symlink() or os.readlink(live) == original:
        raise AssertionError("failed to recover from a staged link")
    print("recovered", check_tree(project, "change", os.environ))
    print("previous", check_tree((project / original).parent, "base", os.environ))
    for (case, manager), tree in zip(JOBS, fixture_outputs(), strict=True):
        dest = tmp / f"{case}-{manager}"
        prepare(dest, manager, case)
        run(command(binary, dest, manager))
        if (dest / "node_modules").resolve(strict=True) != tree / "node_modules":
            raise AssertionError(("CLI and flake store paths differ", case, manager, tree))
        print("cli", case, manager, check_tree(dest, case, os.environ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="recovery-") as temp:
        test(args.binary.resolve(), Path(temp))
