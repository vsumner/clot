import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from boundary import BLOOD
from install import DENY, paths
from isolated import drive, release
from plans import expected
from recovery import command, prepare, run
from reference import ISOLATED, PACKAGE, ROOT, check_tree
from store import LocalStore

HEADER = "hegel.h"
LIBRARY = "libhegel-darwin-arm64.dylib"
CHECKSUMS = {
    HEADER: "a36b01c7ab57b312e4399b9cd6650a229f25dd7b4cf938cdc27bacee3d6535f9",
    LIBRARY: "74b43492212b000e71e93d0ecf46276b526ddd8c0f582434faec8d618cd614c2",
}
INPUTS = ROOT / "tests/hegel"
CLI = PACKAGE / "bin/clot"


def assets(folder, fetch):
    if fetch:
        folder.mkdir(parents=True, exist_ok=True)
    for name, sha in CHECKSUMS.items():
        path = folder / name
        if fetch and not path.exists():
            with tempfile.NamedTemporaryFile(dir=folder) as tmp:
                url = "https://github.com/hegeldev/hegel/releases/download/libhegel/0.53.9/" + name
                subprocess.run(["/usr/bin/curl", "--disable", "--proto", "=https", "--proto-redir", "=https",
                                "--fail", "--location", "--silent", "--show-error", "--max-time", "90",
                                "--output", tmp.name, url], env={"PATH": "/usr/bin:/bin"}, check=True)
                if hashlib.sha256(Path(tmp.name).read_bytes()).hexdigest() != sha:
                    raise ValueError("unexpected public release digest")
                os.link(tmp.name, path)
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise ValueError(f"wrong release data for {name}")
        print(name, sha)


def compare(folder, release, cache):
    env = dict(os.environ, BLOOD_NO_VERDICT_CACHE="1", BLOOD_OFFLINE="1", HOME=str(folder),
               TMPDIR=str(folder), CLANG_MODULE_CACHE_PATH=str(folder / "clang-cache"))
    env["BLOOD_CACHE_DIR"] = cache

    def execute(*args, status=0):
        start = time.monotonic()
        result = subprocess.run(args, cwd=folder, env=env, timeout=90, capture_output=True, text=True)
        text = result.stdout + result.stderr
        if result.returncode != status:
            raise AssertionError((args, result.returncode, text[-1300:]))
        ms = (time.monotonic()-start)*1000
        print(Path(args[0]).name, str(args[1]) if args[0] == BLOOD else "host", status, f"{ms:.2f}ms")
        return text

    plan = folder / "plan"
    shutil.copytree(ROOT / "src/plan", plan)
    shutil.copytree(ROOT / "pkg/yaml", folder / "yaml")
    (folder / "workspace.blood").write_text('Workspace { toolchain: "0.0.23"\n members: ["plan", "yaml"] }\n')
    package = plan / "package.blood"
    package.write_text(package.read_text().replace("caps: []\n", 'caps: []\n    ffi: Ffi { symbols: ["clot_lookup"] }\n', 1))
    shutil.copy2(INPUTS / "lookup.blood", plan)
    graph = plan / "graph.blood"
    correct = graph.read_text()
    needle = "if parent.is_empty() { return slot_at(slots, name) }"
    assert correct.count(needle) == 1
    fault = correct.replace(needle, "if slot_at(slots, name).is_some() { return slot_at(slots, name) }")
    execute(BLOOD, "load", "--stage-only", ".")
    build = [BLOOD, "build", "--release", "clotplan", "--emit", "cdylib", "--emit-header", "lookup.h", "-o"]
    vm = [BLOOD, "test", "--engine", "vm"]
    execute(*build, "correct.dylib")
    execute("/usr/bin/clang", "-std=c11", "-Wall", "-Werror", "-I", release, "-I", folder,
            INPUTS / "host.c", "-o", "host")
    host = [*DENY, folder / "host", release / LIBRARY]
    assert "cases 128" in execute(*host, "./correct.dylib")
    assert "passed=1" in execute(*vm, "--seeds", "0:128", "-k", "nearest package wins", "plan")
    graph.write_text(fault)
    execute(*build, "fault.dylib")
    broken = execute(*host, "./fault.dylib", status=1)
    examples = re.findall(r"^witness (.*)$", broken, re.M)
    blob = re.search(r"^replay (\S+)$", broken, re.M)[1]
    print("Hegel", examples[0], "to", examples[-1], broken.splitlines()[-1], "replay", blob)
    assert examples[0] != examples[-1] == "1 0 0"
    reproduced = execute(*host, "./fault.dylib", blob, status=1)
    assert "witness 1 0 0" in reproduced
    assert "witness" not in execute(*host, "./correct.dylib", blob)
    wrong = execute(*vm, "--seed", "3", "-k", "nearest package wins", "plan", status=1)
    reduced = re.search(r"reduced: (bt1_[^\n]+)", wrong)[1]
    print("Blood", re.search(r"shrink: [^\n]+", wrong)[0], "replay", reduced)
    assert "failed=1" in execute(*vm, "--replay", reduced, status=1)
    graph.write_text(correct)
    assert "passed=1" in execute(*vm, "--replay", reduced)
    print("both fresh-process replays failed the mutant and passed the original")


def held_out(folder):
    project = folder / "project"
    prepare(project, "npm", "base")
    run(command(CLI, project, "npm"))
    frozen = project / "npm.plan.json"
    doc = json.loads(frozen.read_bytes())
    assert doc == expected("base", "npm")
    sources = paths(project)
    alternative = folder / "independent"
    modules = alternative / "node_modules"
    modules.mkdir(parents=True)
    (modules / "clot-a").symlink_to(sources["clot-a"])
    branch = modules / "clot-b"
    shutil.copytree(sources["clot-b"], branch, symlinks=True)
    check_tree(alternative, "base", os.environ)
    node, = [r for r in doc["instances"] if r["id"] == "clot-b"]
    edge, = node["links"]
    edge["target"] = "clot-leaf"
    frozen.write_text(json.dumps(doc, indent=2) + "\n")
    run(command(CLI, project, "npm"), "stale plan")
    wrong = branch / "node_modules" / edge["name"]
    wrong.parent.chmod(0o700)
    wrong.unlink()
    targets = {"clot-leaf": sources["clot-a/clot-leaf"], "clot-b/clot-leaf": sources["clot-b/clot-leaf"]}
    wrong.symlink_to(targets[edge["target"]])
    try:
        check_tree(alternative, "base", os.environ)
    except RuntimeError as exc:
        assert "AssertionError" in str(exc) and "'clot-b': '1.0.0/1.0.0'" in str(exc)
        print("held-out wrong edge rejected by Clot and independently observed by Node")
    else:
        raise AssertionError("wrong plan passed the independent oracle")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Optional test-only Hegel/Blood ABI comparison.")
    parser.add_argument("--assets", type=Path, default=ROOT / ".clot/hegel/0.53.9")
    parser.add_argument("--fetch", action="store_true", help="download pinned public assets if missing")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("run without -O")
    directory = args.assets.resolve()
    assets(directory, args.fetch)
    if ISOLATED:
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="hegel-test-") as tmp:
            held_out(Path(tmp))
            with tempfile.TemporaryDirectory(prefix="clot-hegel-cache-") as cache:
                compare(Path(tmp), directory, cache)
    else:
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as tmp:
            store = LocalStore(Path(tmp))
            release(store)
            drive(store, "tests/hegel.py", "--assets", directory)
