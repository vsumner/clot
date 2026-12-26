import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from reference import ROOT, run
from store import LocalStore, NIX, STORE, qualify


def install_tools(store, cli, verifier, name, recipe=ROOT / "tests/isolated.nix"):
    store.validate()
    package = Path(store.call(NIX, "build", "--offline", "--print-out-paths", "--out-link", store.root / name,
                              "--file", recipe, "--argstr", "verifier", verifier,
                              "--argstr", "cli", cli, "--argstr", "python", Path(sys.executable).resolve(),
                              "--argstr", "node", Path(shutil.which("node")).resolve().parents[1]))
    assert package.parent == store.store and (store.root / name).resolve(strict=True) == package
    return package


def release(store, trace=None):
    blood = ROOT / ".clot/tools/bin/blood"
    verifier = store.root / "verifier"
    (verifier / "bin").mkdir(parents=True)
    cli = store.root / "clot"
    env = dict(store.env, BLOOD_OFFLINE="1", BLOOD_NO_VERDICT_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="clot-isolated-", dir="/tmp") as tmp:
        env["BLOOD_CACHE_DIR"] = os.environ.get("BLOOD_CACHE_DIR", tmp)
        run([blood, "check", "src"], ROOT, env)
        run([blood, "build", "--release", "clotverify.main", "-o", verifier / "bin/clot"], ROOT, env)
        run([blood, "build", "--release", "clot.main", "-o", cli], ROOT, env)
    package = install_tools(store, cli, verifier, "package")
    store.env["CLOT_TEST_PACKAGE"] = str(package)
    for program in (NIX, STORE):
        wrapper = store.root / "bin" / program.name
        record = f'echo "{program.name}" >> "{trace}"\n' if trace else ""
        wrapper.write_text(f'#!/bin/sh\n{record}exec "{program}" --store "{store.uri}" "$@"\n')
        wrapper.chmod(0o700)
    store.env["PATH"] = str(store.root / "bin") + os.pathsep + store.env["PATH"]
    print("built CLI and verification package in isolated store", package.name, flush=True)
    return package


def drive(store, *args):
    subprocess.run([sys.executable, "-B", "-u", *args], cwd=ROOT, env=store.env, check=True, timeout=200)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        local = LocalStore(Path(folder))
        pkg = release(local)
        cli = pkg / "bin/clot"
        drive(local, "tests/plans.py", cli)
        drive(local, "tests/layers.py")
        drive(local, "tests/limits.py")
        drive(local, "tests/install.py", "--rebuild")
        drive(local, "tests/recovery.py", cli)
        drive(local, "tests/incremental.py")
        drive(local, "tests/proof.py")
        drive(local, "tests/auth.py")
        local.binary = cli
        qualify(local)
