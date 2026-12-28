import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from plans import JOBS, POLICY, invoke
from reference import FIXTURES, ISOLATED, PACKAGE, ROOT, archive as pack, check_tree, seed

NIX = ["nix", "--extra-experimental-features", "nix-command flakes",
       "--option", "allow-import-from-derivation", "false", "--offline"]
TARGETS = [manager + {"base": "", "change": "-change", "peers": "-peers"}[case] for case, manager in JOBS]
DENY = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]


def output(args, **kwargs):
    return subprocess.check_output(args, text=True, cwd=ROOT, **kwargs).strip()


def paths(root):
    def walk(directory, prefix):
        for child in sorted((directory / "node_modules").iterdir()):
            if not child.is_symlink():
                raise AssertionError(child)
            name = prefix + child.name
            yield name, child.resolve(strict=True)
            yield from walk(child.resolve(), name + "/")

    return dict(walk(root, ""))


def compare(directory, other):
    def contents(root):
        return {path.relative_to(root): os.readlink(path) if path.is_symlink()
                else path.read_bytes() if path.is_file() else None for path in root.rglob("*")}

    if contents(directory) != contents(other):
        raise AssertionError(f"wrong bytes or links for {directory}")


def replay(entries, tmp, rebuild, reference):
    drv = output(["nix-store", "--query", "--deriver", *entries]).splitlines()
    data = json.loads(output([*NIX, "derivation", "show", *drv]))
    envs = {Path(d["env"]["out"]): d["env"] for d in data.get("derivations", data).values()}
    if set(envs) != entries:
        raise AssertionError("incomplete derivation coverage")
    if rebuild:
        extras = {Path(env["clot"]) for env in envs.values() if "clot" in env}
        if ISOLATED:
            extras = {PACKAGE}
        else:
            extras.update([reference, PACKAGE.resolve(strict=True),
                           Path(output([*NIX, "build", "--no-link", "--print-out-paths", ".#cli"]))])
        drv.extend(output(["nix-store", "--query", "--deriver", *sorted(extras)]).splitlines())
        if len(set(drv)) != len(entries) + len(extras) or any(not d.endswith(".drv") for d in drv):
            raise AssertionError("missing or ambiguous derivation for rebuild")
        subprocess.run([*NIX, "build", "--no-link", "--rebuild", *[d + "^out" for d in drv]],
                       check=True, cwd=ROOT, timeout=300)
        print(f"{len(drv)} Nix outputs matched after forced rebuild")
    print(output([*DENY, "node", "tests/denied.cjs"]))
    for store, env in sorted(envs.items()):
        fresh = tmp / store.name
        selected = {key: env[key] for key in ("adapter", "clot", "manifest", "lock", "planFile",
                    "policy", "tarball", "identity", "dependencies", "node", "linker") if key in env}
        selected.update(out=str(fresh), PATH="/usr/bin:/bin", HOME=str(tmp))
        output([*DENY, "/bin/bash", "nix/build.sh"], env=selected)
        compare(store, fresh)
    print(f"{len(entries)} build steps reproduced with network denied, identical bytes and symlinks")


def failures(tmp):
    project = tmp / "project with spaces"
    seed(project, "npm", "base")
    plan = project / "npm.plan.json"
    original = (FIXTURES / "base/npm.plan.json").read_bytes()
    plan.write_bytes(original)
    mirror = tmp / "archives"
    shutil.copytree(FIXTURES / "archives", mirror)
    backend = (PACKAGE / "share/clot/nix/project.nix").resolve(strict=True)
    args = [*NIX, "build", "--no-link", "-L", "--file", backend,
            "--argstr", "project", project, "--argstr", "adapter", "npm",
            "--argstr", "mirror", mirror, "--argstr", "policy", POLICY]

    def reject(message):
        result = subprocess.run(args, cwd=ROOT, text=True, capture_output=True, timeout=60)
        if not result.returncode or message not in result.stderr:
            raise AssertionError((message, result.stderr[-600:]))
        print("rejected", message)

    archive = mirror / "clot-a-1.0.0.tgz"
    data = archive.read_bytes()
    archive.unlink()
    reject("missing archive")
    archive.write_bytes(data + b"tampered")
    reject("integrity mismatch")
    archive.write_bytes(data)
    stale = json.loads(original)
    stale["instances"].reverse()
    plan.write_text(json.dumps(stale))
    reject("stale plan")
    lock = project / "package-lock.json"
    locked = lock.read_bytes()
    regular = {"dependencies": {"clot-leaf": "1.0.0"}}
    peer = {"peerDependencies": {"clot-leaf": "*"}}
    for fields, reason in [({**regular, "scripts": {}}, "unsupported archive field scripts"),
                           ({**regular, "os": ["linux"]}, "unsupported archive field os"),
                           (peer, "peer dependencies differ from lock"),
                           ({**regular, **peer}, "peer dependencies differ from lock")]:
        manifest = {"name": "clot-a", "version": "1.0.0", **fields}
        other = pack(manifest, "module.exports = 0;\n", 0)
        archive.write_bytes(other)
        sri = "sha512-" + base64.b64encode(hashlib.sha512(other).digest()).decode()
        doc = json.loads(locked)
        doc["packages"]["node_modules/clot-a"]["integrity"] = sri
        lock.write_text(json.dumps(doc))
        new_plan = invoke(PACKAGE / "bin/clot", "npm", project)
        new_plan.check_returncode()
        plan.write_bytes(new_plan.stdout)
        reject(reason)
    archive.write_bytes(data)
    lock.write_bytes(locked)
    plan.write_bytes(original)
    normal = Path(output([*args, "--print-out-paths"]))
    if ISOLATED:
        return normal
    fallback = ["tests/missing-input.nix" if arg == backend else arg for arg in args]
    result = subprocess.run([*fallback, "--print-out-paths"], cwd=ROOT, text=True,
                            capture_output=True, check=True, timeout=60)
    if "evaluating pinned flake" not in result.stderr or Path(result.stdout.strip()) != normal:
        raise AssertionError(("failed to recover missing recipe", result.stderr, result.stdout))
    print("missing builder input used the pinned flake and reproduced the original root")
    return normal


def fixture_outputs(*extra):
    if ISOLATED:
        if extra:
            raise ValueError("no flake inputs in the disposable store")
        backend = PACKAGE / "share/clot/nix/project.nix"
        return [Path(output([*NIX, "build", "--no-link", "--print-out-paths", "--file", backend,
                             "--argstr", "project", FIXTURES / case, "--argstr", "adapter", adapter,
                             "--argstr", "mirror", FIXTURES / "archives", "--argstr", "policy", POLICY]))
                for case, adapter in JOBS]
    outputs = output([*NIX, "build", "--no-link", "--print-out-paths",
                      *[".#" + t for t in TARGETS], *extra]).splitlines()
    if len(outputs) != len(TARGETS) + len(extra):
        raise AssertionError(outputs)
    return [Path(path) for path in outputs]


def verify(tmp, rebuild):
    if ISOLATED:
        trees, reference = fixture_outputs(), None
    else:
        *trees, reference = fixture_outputs(".#import-npm-lock")
    installed = {}
    records = set()
    for (case, manager), target, tree in zip(JOBS, TARGETS, trees, strict=True):
        if (tree / "clot-plan.json").read_bytes() != (FIXTURES / case / f"{manager}.plan.json").read_bytes():
            raise AssertionError(f"plan mismatch for {target}")
        print(target, tree, check_tree(tree, case, os.environ))
        installed[target] = paths(tree)
        records.add(tree)
        records.update(installed[target].values())
    if reference:
        print("importNpmLock", check_tree(reference, "base", os.environ))
    for suffix in ["", "-change"]:
        if not installed["npm" + suffix] == installed["bun" + suffix] == installed["pnpm" + suffix]:
            raise AssertionError("equivalent packages diverged across formats")
    before, after = installed["npm"], installed["npm-change"]
    changed = {key for key in before if before[key] != after[key]}
    if changed != {"clot-b"} or len(before) != 4:
        raise AssertionError(changed)
    peers = installed["pnpm-peers"]
    if peers["clot-blue/clot-adapter"] == peers["clot-red/clot-adapter"]:
        raise AssertionError("peer instances collapsed")
    for key in sorted(before):
        if key in changed:
            versions = [json.loads((tree_paths[key] / "package.json").read_bytes())["version"]
                        for tree_paths in (before, after)]
            print("rebuilt", key, "locked version", " -> ".join(versions))
        else:
            print("reused", key, before[key].name)
    print("three of four package paths reused, only clot-b changed, peer instances distinct")
    replay(records, tmp, rebuild, reference)
    if failures(tmp) != trees[0]:
        raise AssertionError("project location invalidated equivalent output")
    print("repaired project in a different directory reused the original root")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild", action="store_true", help="force Nix to rebuild and compare the checked outputs")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="install-") as folder:
        verify(Path(folder), args.rebuild)
