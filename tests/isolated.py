import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from reference import ROOT, run
from store import LocalStore, NIX, STORE, qualify


def install_tools(store, cli, verifier, name, recipe, *, host=None):
    store.validate()
    package = Path(store.call(NIX, "build", "--offline", "--print-out-paths", "--out-link", store.root / name,
                              "--file", recipe, "--argstr", "verifier", verifier,
                              "--argstr", "cli", cli, "--argstr", "host", host or store.root / "host", "--argstr", "python", Path(sys.executable).resolve(),
                              "--argstr", "node", Path(shutil.which("node")).resolve().parents[1]))
    assert package.parent == store.store and (store.root / name).resolve(strict=True) == package
    return package


def inputs(project):
    names = ("workspace.blood", "tests/isolated.nix", "tools/acquire.py", "tools/resolve.cjs", "tools/host.c")
    files = [project / name for name in names]
    files.extend((project / "src").rglob("*.blood"))
    files.extend((project / "nix").glob("*"))
    if any(not p.is_file() or p.resolve(strict=True) != p for p in files):
        raise RuntimeError("expected ordinary Clot release inputs")
    return {p.relative_to(project): (p.read_bytes(), p.stat().st_mode & 0o111) for p in files}


def stage(snapshot, folder):
    for name, (data, mode) in snapshot.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o644 | mode)


def compile_entry(tools, folder, entry, output, env):
    shutil.copytree(tools / "pkg", folder / "pkg")
    blood = tools / "bin/blood"
    for args in (["load", "--stage-only", "."], ["check", "src"], ["lint", "src"],
                 ["test", "--engine", "vm", "src"], ["build", "--release", entry, "-o", output]):
        run([blood, *args], folder, env)


def release(store, trace=None, project=None):
    project = project or ROOT
    tools = (ROOT / ".clot/tools").resolve(strict=True)
    snapshot = inputs(project)
    work = store.root / "source"
    stage(snapshot, work)
    core = store.root / "core"
    stage({name: item for name, item in snapshot.items()
           if name.parts[:2] in (("src", "plan"), ("src", "verify")) or name == Path("workspace.blood")}, core)
    verifier = store.root / "verifier"
    (verifier / "bin").mkdir(parents=True)
    cli = store.root / "clot"
    env = dict(store.env, BLOOD_OFFLINE="1", BLOOD_NO_VERDICT_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="clot-isolated-", dir="/tmp") as tmp:
        compile_entry(tools, core, "clotverify.main", verifier / "bin/clot",
                      dict(env, BLOOD_CACHE_DIR=tmp + "/core"))
        compile_entry(tools, work, "clot.main", cli, dict(env, BLOOD_CACHE_DIR=tmp + "/cli"))
    run(["/usr/bin/clang", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", work / "tools/host.c",
         "-o", store.root / "host"], work, dict(env, CLANG_MODULE_CACHE_PATH=str(store.root / "clang")))
    if inputs(project) != snapshot:
        raise RuntimeError("release inputs changed during compilation")
    package = install_tools(store, cli, verifier, "package", work / "tests/isolated.nix")
    if inputs(project) != snapshot:
        raise RuntimeError("release inputs changed during packaging")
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
        drive(local, "tests/plans.py", pkg / "share/clot/core/bin/clot")
        drive(local, "tests/plans.py", cli)
        drive(local, "tests/host.py", cli)
        drive(local, "tests/layers.py")
        drive(local, "tests/limits.py")
        drive(local, "tests/install.py", "--rebuild")
        drive(local, "tests/recovery.py", cli)
        drive(local, "tests/incremental.py")
        drive(local, "tests/proof.py")
        drive(local, "tests/companion.py")
        drive(local, "tests/auth.py")
        local.binary = cli
        from retention import qualify_pins
        qualify_pins(local)
        qualify(local)
        if inputs(ROOT) != inputs(local.root / "source"):
            raise RuntimeError("release inputs changed during verification")
