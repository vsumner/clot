import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import time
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
    for key, value in [("schema", 2), ("system", "x86_64-linux"), ("adapter", "bun"), ("unknown", False),
                       ("root", "unknown"), ("root", "e" + owner["root"][1:]),
                       ("manifest_sha256", "A" * 64), ("upstream_sha256", "0" * 63), ("policy_sha256", "g" * 64)]:
        lock.write_text(json.dumps({**owner, key: value}, indent=2) + "\n")
        invoke(project, error="clot.lock")
        prior = lock.read_bytes()
        invoke(project, lock=True, error="clot.lock")
        assert lock.read_bytes() == prior
        unchanged()
    lock.write_text(json.dumps({**owner, "manifest_sha256": "0" * 64}, indent=2) + "\n")
    invoke(project, error="clot.lock")
    invoke(project, lock=True)
    assert lock.read_bytes() == frozen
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


def paused(project, mirror, action, *, kill=False, environment=None, binary=CLI, late=False):
    gate = project.parent / action
    gate.mkdir()
    wrapper = gate / "nix"
    wrapper.write_text("""#!/bin/sh
set -eu
if test "$LATE" = 1; then
    cat > "$GATE/input"
else
    "$REAL_TOOL" "$@"
fi
touch "$GATE/ready"
for i in $(seq 1 1000); do
    if test -e "$GATE/done"; then
        if test "$LATE" = 1; then
            "$REAL_TOOL" "$@" < "$GATE/input" > "$GATE/output"
            touch "$GATE/finished"
        fi
        exit 0
    fi
    sleep 0.02
done
exit 1
""")
    wrapper.chmod(0o700)
    base = os.environ if environment is None else environment
    env = dict(base, LATE=str(int(late)), REAL_TOOL=shutil.which("nix", path=base["PATH"]), GATE=str(gate),
               PATH=str(gate) + os.pathsep + base["PATH"])
    args = command(binary, project, "npm", mirror)
    if action == "policy":
        for branch in ("old", "new"):
            (project / branch).mkdir()
            (project / branch / "policy.json").write_bytes(POLICY.read_bytes() + (b"\n" if branch == "new" else b""))
        args[-1] = project / "policy.json"
        args[-1].symlink_to("old/policy.json")
    if kill:
        args[1] = "lock"
    else:
        args.append("--locked")
    with subprocess.Popen(args, cwd=project, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        deadline = time.monotonic() + 90
        try:
            while not (gate / "ready").exists():
                if proc.poll() is not None:
                    raise AssertionError(proc.communicate())
                if time.monotonic() > deadline:
                    raise TimeoutError("did not reach Nix registration")
                time.sleep(0.02)
            assert not (project / "node_modules").is_symlink()
            if kill:
                invoke(project, lock=True, error="another install is active", env=base, binary=binary)
                proc.kill()
                proc.wait(timeout=5)
            elif action == "policy":
                (project / "policy.json").unlink()
                (project / "policy.json").symlink_to("new/policy.json")
            elif action == "mode":
                (project / "package-lock.json").chmod(0o755)
            elif action == "symlink":
                lock = project / "clot.lock"
                lock.rename(project / "copy")
                lock.symlink_to("copy")
            elif action == "archive":
                path = mirror / "clot-a-1.0.0.tgz"
                content = path.read_bytes()
                path.write_bytes(bytes([content[0] ^ 1]) + content[1:])
            else:
                raise AssertionError(action)
        finally:
            (gate / "done").touch()
        stdout, stderr = proc.communicate(timeout=15)
        if kill:
            assert proc.returncode == -signal.SIGKILL
            if late:
                assert (gate / "finished").exists() and (gate / "output").read_text().strip()
        else:
            reason = dict(policy="frozen input location changed", mode="plain frozen inputs", symlink="regular clot.lock", archive="integrity mismatch")
            assert proc.returncode == 2 and reason[action] in stderr and not stdout, stderr
        assert not (project / "node_modules").is_symlink() and not (project / ".clot/next").is_symlink()


def recovery(folder):
    project, mirror = folder / "work", folder / "archives"
    seed(project, "npm", "base")
    shutil.copytree(ARCHIVES, mirror)
    state = project / ".clot"
    paused(project, mirror, "kill", kill=True)
    assert not (project / "clot.lock").exists()
    hold, = state.glob("candidate-*")
    assert hold.is_symlink() and not list(state.glob("frozen-*"))
    foreign = state / "frozen-1-2"
    foreign.mkdir()
    (foreign / ".clot-snapshot").write_text(foreign.name)
    copy = foreign / "policy.json"
    shutil.copyfile(POLICY, copy)
    invoke(project, lock=True, policy=copy)
    assert not hold.is_symlink() and copy.read_bytes() == POLICY.read_bytes()
    frozen = (project / "clot.lock").read_bytes()
    paused(project, mirror, "mode")
    (project / "package-lock.json").chmod(0o644)
    paused(project, mirror, "symlink")
    (project / "clot.lock").unlink()
    (project / "copy").rename(project / "clot.lock")
    paused(project, mirror, "policy")
    paused(project, mirror, "archive")
    assert (project / "clot.lock").read_bytes() == frozen
    invoke(project, policy=copy)
    assert copy.read_bytes() == POLICY.read_bytes()
    check_tree(project, "base", os.environ)
    print("lock recovered from SIGKILL, rejected a second writer and four edits after real Nix registration")


def large_packet(folder):
    project, ref = folder / "locked", folder / "reference"
    seed(project, "npm", "base")
    prepare(ref, "npm", "base")
    upstream = project / "package-lock.json"
    content = upstream.read_bytes().ljust(1048576, b" ")
    upstream.write_bytes(content)
    (ref / upstream.name).write_bytes(content)
    subprocess.run(command(CLI, ref, "npm"), cwd=ref, check=True, capture_output=True, timeout=120)
    invoke(project, lock=True)
    invoke(project)
    tree = (project / "node_modules").resolve(strict=True).parent
    assert (ref / "node_modules").resolve(strict=True).parent == tree
    plan = ref / "npm.plan.json"
    plan.chmod(0o755)
    subprocess.run(command(CLI, ref, "npm"), cwd=ref, check=True, capture_output=True, timeout=120)
    assert (ref / "node_modules").resolve(strict=True).parent != tree
    upstream.write_bytes(content + b" ")
    invoke(project, lock=True, error="input exceeds prototype limit")
    assert not list((project / ".clot").glob("frozen-*"))
    print("streamed the full 1 MiB lock limit, rejected one more byte, distinguished executable reference plans")


if __name__ == "__main__":
    if not __debug__ or not ISOLATED:
        raise RuntimeError("run through ./check --isolated")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="companion-") as tmp:
        recovery(Path(tmp) / "recovery")
        large_packet(Path(tmp) / "full")
        for case, adapter in JOBS:
            project = compare(Path(tmp) / f"{case}-{adapter}", adapter, case)
            if case == "base" and adapter == "npm":
                refuse(project)
