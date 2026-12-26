import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from plans import JOBS, POLICY
from proof import inspect
from recovery import command, prepare
from reference import FIXTURES, ISOLATED, LOCKS, PACKAGE, ROOT, check_tree, seed

CLI = PACKAGE / "bin/clot"
ARCHIVES = FIXTURES / "archives"


def invoke(project, adapter="npm", *, lock=False, mirror=ARCHIVES, policy=POLICY, error=None,
           env=None, binary=CLI):
    args = command(binary, project, adapter, mirror)
    args[-1] = policy
    if lock:
        args[1] = "lock"
    else:
        args.append("--locked")
    paths = [project / "package.json", project / LOCKS[adapter], policy]
    if not lock:
        paths.append(project / "clot.lock")
    frozen = {f: f.read_bytes() for f in paths if f.exists()}
    proc = subprocess.run(args, env=env, cwd=project, capture_output=True, text=True, timeout=120)
    assert frozen == {f: f.read_bytes() for f in paths if f.exists()}
    if error:
        assert proc.returncode == 2 and error in proc.stderr and not proc.stdout, (error, proc)
    else:
        assert proc.returncode == 0, proc.stderr
    return proc


def compare(folder, adapter, case):
    project, ref = folder / "locked", folder / "reference"
    seed(project, adapter, case)
    prepare(ref, adapter, case)
    subprocess.run(command(CLI, ref, adapter), cwd=ref, check=True, capture_output=True, timeout=120)
    live = project / "node_modules"
    lock = project / "clot.lock"
    invoke(project, adapter, error="missing clot.lock")
    assert not live.is_symlink() and not lock.exists()
    invoke(project, adapter, lock=True)
    original = lock.read_bytes()
    doc = json.loads(original)
    assert not live.is_symlink() and doc["system"] == "aarch64-darwin" and doc["adapter"] == adapter
    for label, path in [("manifest", project / "package.json"), ("upstream", project / LOCKS[adapter]), ("policy", POLICY)]:
        assert doc[label + "_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    inode = lock.stat().st_ino
    invoke(project, adapter, lock=True)
    assert original == lock.read_bytes() and lock.stat().st_ino == inode
    invoke(project, adapter)
    tree = live.resolve(strict=True).parent
    assert tree == (ref / "node_modules").resolve(strict=True).parent and tree.name == doc["root"]
    assert not (project / (adapter + ".plan.json")).exists()
    assert inspect(project) == inspect(ref)
    assert check_tree(project, case, os.environ) == check_tree(ref, case, os.environ)
    assert (tree / "clot-plan.json").read_bytes() == (ref / (adapter + ".plan.json")).read_bytes()
    print("locked", case, adapter, "matched path, receipts, plan, input hashes and Node")
    return project


def refuse(project):
    live = project / "node_modules"
    lock = project / "clot.lock"
    frozen = lock.read_bytes()
    tree = live.resolve(strict=True).parent
    inode = live.lstat().st_ino
    assert not (project / "npm.plan.json").exists()

    def unchanged():
        assert live.resolve(strict=True).parent == tree and live.lstat().st_ino == inode
        check_tree(project, "base", os.environ)

    owner = json.loads(frozen)
    for key, value in [("schema", 2), ("system", "x86_64-linux"), ("adapter", "bun"), ("unknown", False)]:
        lock.write_text(json.dumps({**owner, key: value}, indent=2) + "\n")
        invoke(project, error="clot.lock")
        unchanged()
    lock.write_text("foreign contents")
    invoke(project, lock=True, error="invalid generation metadata")
    assert lock.read_text() == "foreign contents"
    lock.write_bytes(frozen)

    alias = project / "different.json"
    shutil.copyfile(POLICY, alias)
    invoke(project, policy=alias, error="policy.json")
    for file in ["package.json", "package-lock.json", "policy.json"]:
        path = project / file
        if path.name == "policy.json":
            shutil.copyfile(POLICY, path)
        policy = project / "policy.json" if path.name == "policy.json" else POLICY
        prior = path.read_bytes()
        path.write_bytes(prior + b"\n")
        invoke(project, policy=policy, error="clot.lock")
        path.write_bytes(prior)
        path.chmod(0o755)
        invoke(project, policy=policy, error="plain frozen inputs")
        path.chmod(0o644)
        unchanged()

    mirror = project / "archives"
    shutil.copytree(ARCHIVES, mirror)
    source = mirror / "clot-a-1.0.0.tgz"
    stamp = source.stat()
    contents = source.read_bytes()
    source.write_bytes(bytes([contents[0] ^ 1]) + contents[1:])
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert (stamp.st_size, stamp.st_mtime_ns) == (source.stat().st_size, source.stat().st_mtime_ns)
    invoke(project, mirror=mirror, error="integrity mismatch")
    unchanged()

    alt = project.parent / "whitespace"
    seed(alt, "npm", "base")
    with (alt / "package-lock.json").open("ab") as f:
        f.write(b"\n")
    invoke(alt, lock=True)
    invoke(alt)
    other = (alt / "node_modules").resolve(strict=True).parent
    assert tree != other and json.loads(inspect(project))["nar_hash"] == json.loads(inspect(alt))["nar_hash"]
    lock.write_bytes(frozen.replace(tree.name.encode(), other.name.encode()))
    invoke(project, error="clot.lock")
    unchanged()
    lock.write_bytes(frozen)
    print("refused mismatches, modes, a same-size same-time mirror edit and a genuine alternate same-NAR root")


if __name__ == "__main__":
    if not __debug__ or not ISOLATED:
        raise RuntimeError("run through ./check --isolated")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="companion-") as tmp:
        for case, adapter in JOBS:
            project = compare(Path(tmp) / f"{case}-{adapter}", adapter, case)
            if case == "base" and adapter == "npm":
                refuse(project)
