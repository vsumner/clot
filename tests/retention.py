import concurrent.futures
import contextlib
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

from bench import linked_worktree
from companion import invoke, paused
from plans import POLICY
from proof import inspect
from recovery import command, prepare
from reference import FIXTURES, LOCKS, check_tree, run, seed
from store import installed


def deny_nix(folder, env):
    trap = folder / "deny"
    trap.mkdir()
    trace = trap / "trace"
    for name in ("nix", "nix-store"):
        wrapper = trap / name
        wrapper.write_text('#!/bin/sh\necho called >> "$TRACE"\nexit 97\n')
        wrapper.chmod(0o700)
    return dict(env, TRACE=str(trace), PATH=str(trap) + os.pathsep + env["PATH"]), trace


def lease(project, tree):
    path = project / ".clot/roots" / tree.name
    assert path.is_symlink() and path.resolve(strict=True) == tree
    return path


def release(project, tree):
    live = project / "node_modules"
    if live.is_symlink() and live.resolve(strict=True).parent == tree:
        live.unlink()
    lease(project, tree).unlink()


def pin(roots, tree):
    path, = [f for f in roots.glob("clot-v1-*") if f.is_symlink() and f.resolve(strict=True) == tree]
    return path


def prune(binary, folder, env, count):
    result = run([binary, "prune"], folder, env)
    assert result == f"removed {count} unused Clot anchors", result


def activate(binary, project, env, adapter="npm", *, policy=None, error=None):
    args = [binary, "activate", adapter, project, policy or POLICY]
    command = subprocess.run(args, cwd=project, env=env, capture_output=True, text=True, timeout=30)
    if error is None:
        assert command.returncode == 0 and command.stdout.startswith(f"{project}/node_modules -> "), command
    else:
        assert command.returncode == 2 and error in command.stderr and not command.stdout, command


def activation(store, folder):
    binary = store.binary
    denied, trace = deny_nix(folder, store.env)
    mirror = folder / "archives"
    shutil.copytree(FIXTURES / "archives", mirror)
    policy = folder / "policy.json"
    shutil.copyfile(POLICY, policy)
    for adapter in LOCKS:
        case = "peers" if adapter == "pnpm" else "base"
        roots, source, other = (folder / adapter / k for k in ("pins", "source", "other"))
        roots.mkdir(mode=0o700, parents=True)
        env = dict(store.env, CLOT_ROOTS=str(roots))
        trapped = dict(denied, CLOT_ROOTS=str(roots))
        seed(source, adapter, case)
        invoke(source, adapter, lock=True, binary=binary, mirror=mirror, env=env, policy=policy)
        raw = (source / "clot.lock").read_bytes()
        tree = store.store / json.loads(raw)["root"]
        ticket = pin(roots, tree)
        assert ticket.lstat().st_nlink == 1 and not (source / "node_modules").is_symlink()
        linked_worktree(source, other, ["package.json", LOCKS[adapter], "clot.lock"], store.env)
        hidden = folder / "unavailable"
        mirror.rename(hidden)
        live = other / "node_modules"
        activate(binary, other, denied, adapter, policy=policy, error="requires CLOT_ROOTS")
        assert not live.is_symlink()
        activate(binary, other, trapped, adapter, policy=policy)
        assert (other / "clot.lock").read_bytes() == raw
        assert lease(other, tree).lstat().st_ino == ticket.lstat().st_ino
        assert installed(store, other, case) == tree
        receipt = inspect(other, binary=binary, env=env)
        inode = live.lstat().st_ino

        def reject(reason):
            activate(binary, other, trapped, adapter, policy=policy, error=reason)
            assert live.lstat().st_ino == inode and live.resolve(strict=True).parent == tree
            assert not (other / ".clot/next").is_symlink() and not trace.exists()

        for path in (other / "package.json", other / LOCKS[adapter], policy, other / "clot.lock"):
            data = path.read_bytes()
            path.write_bytes(data + b"\n")
            reject("clot.lock")
            path.write_bytes(data)
        record, = roots.glob("*.record")
        hidden_record = roots / "disabled"
        record.rename(hidden_record)
        reject("no local admission")
        hidden_record.rename(record)
        moved = roots.with_name("moved")
        roots.rename(moved)
        activate(binary, other, dict(denied, CLOT_ROOTS=str(moved)), adapter, policy=policy,
                 error="no matching registered generation")
        moved.rename(roots)
        assert live.lstat().st_ino == inode and ticket.lstat().st_nlink == 2
        store.collect()
        assert not mirror.exists() and installed(store, other, case) == tree
        activate(binary, other, trapped, adapter, policy=policy)
        assert not trace.exists() and live.lstat().st_ino == inode and inspect(other, binary=binary, env=env) == receipt
        hidden.rename(mirror)
        release(other, tree)
        assert ticket.lstat().st_nlink == 1
        ticket.unlink()
        activate(binary, other, trapped, adapter, policy=policy, error="no matching registered generation")
        assert not live.is_symlink() and not trace.exists()
        lock_only = adapter == "pnpm"
        invoke(source, adapter, lock=lock_only, binary=binary, mirror=mirror, env=env, policy=policy)
        replacement = pin(roots, tree)
        assert replacement != ticket and record.read_text() == f"{replacement.name}\n{tree}"
        assert (source / "clot.lock").read_bytes() == raw
        activate(binary, other, trapped, adapter, policy=policy)
        assert os.path.samestat(replacement.lstat(), lease(other, tree).lstat())
        assert inspect(other, binary=binary, env=env) == receipt
        if not lock_only:
            assert os.path.samestat(replacement.lstat(), lease(source, tree).lstat())
            release(source, tree)
        release(other, tree)
        prune(binary, folder, env, 1)
        activate(binary, other, trapped, adapter, policy=policy, error="no local admission")
        assert not live.is_symlink() and not trace.exists()
        print(adapter, "activated after lock with no archive mirror, survived GC, rejected missing and changed observations")


def retained(store, folder):
    roots = folder / "pins"
    roots.mkdir(mode=0o700)
    env = dict(store.env, CLOT_ROOTS=str(roots))
    no_nix, trace = deny_nix(folder, env)
    binary = store.binary
    primary, other = folder / "source", folder / "other"
    seed(primary, "npm", "base")
    invoke(primary, lock=True, binary=binary, env=store.env)
    expected = store.store / json.loads((primary / "clot.lock").read_text())["root"]
    linked_worktree(primary, other, ["package.json", "package-lock.json", "clot.lock"], env)
    assert not (other / ".clot").exists()
    invoke(other, env=no_nix, binary=binary, error="nix failed")
    assert trace.read_text().splitlines() == ["called"] and not (other / "node_modules").is_symlink()
    trace.unlink()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        results = [pool.submit(invoke, work, env=env, binary=binary) for work in (other, primary)]
        for job in results:
            job.result()
    assert len(list(roots.glob("*.record"))) == 1
    anchor = pin(roots, expected)
    inode = anchor.lstat().st_ino
    assert anchor.lstat().st_nlink == 3
    receipt = inspect(primary, env=env, binary=binary)
    for project in (primary, other):
        assert installed(store, project, "base") == expected
        assert lease(project, expected).lstat().st_ino == inode
        assert inspect(project, env=env, binary=binary) == receipt
        invoke(project, lock=True, binary=binary, env=no_nix)
        invoke(project, binary=binary, env=no_nix)
        assert anchor.lstat().st_ino == inode and anchor.lstat().st_nlink == 3
    assert not trace.exists()
    moved = folder / "moved"
    run(["git", "-c", "core.hooksPath=/dev/null", "worktree", "move", other, moved], primary, env)
    release(primary, expected)
    prune(binary, folder, env, 0)
    store.collect()
    assert installed(store, moved, "base") == expected
    assert anchor.lstat().st_ino == inode and anchor.lstat().st_nlink == 2
    invoke(moved, binary=binary, env=no_nix)
    assert not trace.exists() and inspect(moved, env=env, binary=binary) == receipt
    print("two cold writers shared one registered inode, reseeding, worktree move, release and GC kept the survivor")

    work = folder / "untrusted"
    seed(work, "npm", "base")
    frozen = (moved / "clot.lock").read_bytes()
    (work / "clot.lock").write_bytes(frozen)
    roots.chmod(0o755)
    invoke(work, binary=binary, env=env, error="owner-only")
    roots.chmod(0o700)
    inner = work / "pins"
    inner.mkdir(mode=0o700)
    invoke(work, binary=binary, env=dict(env, CLOT_ROOTS=str(inner)), error="separate")
    invoke(work, binary=binary, env=dict(env, NIX_STATE_DIR=str(inner)), error="qualified local Nix store")
    side = folder / "alias"
    side.symlink_to(roots)
    invoke(work, binary=binary, env=dict(env, CLOT_ROOTS=str(side)), error="owner-only")
    alias = folder / "renamed"
    roots.rename(alias)
    invoke(work, binary=binary, env=dict(no_nix, CLOT_ROOTS=str(alias)), error="nix failed")
    assert trace.exists() and not (work / "node_modules").is_symlink()
    alias.rename(roots)
    trace.unlink()
    entry, = roots.glob("*.record")
    value = entry.read_bytes()
    entry.write_bytes(b"../wrong\n" + str(expected).encode())
    invoke(work, binary=binary, env=no_nix, error="invalid Clot retention record")
    entry.write_bytes(value)
    assert not trace.exists()
    near = folder / "near"
    seed(near, "npm", "base")
    file = near / "package-lock.json"
    file.write_bytes(file.read_bytes() + b"\n")
    invoke(near, env=env, binary=binary, lock=True)
    invoke(near, env=no_nix, binary=binary)
    different = installed(store, near, "base")
    assert different != expected and json.loads(inspect(near, env=env, binary=binary))["nar_hash"] == json.loads(receipt)["nar_hash"]
    (work / "clot.lock").write_bytes(frozen.replace(expected.name.encode(), different.name.encode()))
    activate(binary, work, no_nix, error="no matching registered generation")
    assert not trace.exists() and not (work / "node_modules").is_symlink()
    invoke(work, binary=binary, env=env, error="clot.lock does not match")
    assert not (work / "node_modules").is_symlink()
    (work / "clot.lock").write_bytes(frozen)
    mirror = folder / "archives"
    shutil.copytree(FIXTURES / "archives", mirror)
    tar = mirror / "clot-a-1.0.0.tgz"
    old = tar.stat()
    payload = tar.read_bytes()
    tar.write_bytes(bytes([payload[0] ^ 1]) + payload[1:])
    os.utime(tar, ns=(old.st_atime_ns, old.st_mtime_ns))
    invoke(work, binary=binary, env=no_nix, mirror=mirror, error="integrity mismatch")
    assert not trace.exists() and not (work / "node_modules").is_symlink()
    invoke(work, binary=binary, env=no_nix)
    assert not trace.exists() and lease(work, expected).lstat().st_ino == inode
    print("rejected forged same-NAR output, stale bytes, copied or moved trust, unsafe modes, store drift and mirror substitution")

    ordinary = folder / "ordinary"
    prepare(ordinary, "npm", "base")
    run(command(binary, ordinary, "npm"), ordinary, store.env)
    assert lease(ordinary, expected).lstat().st_ino != inode
    (ordinary / "clot.lock").write_bytes(frozen)
    invoke(ordinary, binary=binary, env=no_nix)
    invoke(ordinary, binary=binary, env=no_nix)
    assert not trace.exists() and lease(ordinary, expected).lstat().st_ino == inode
    relocated = ordinary.rename(folder / "relocated")
    store.collect()
    assert installed(store, relocated, "base") == expected
    release(relocated, expected)
    print("upgraded an ordinary direct root without a Nix invocation and retained it across relocation")

    foreign = roots / ("clot-v1-" + "a" * 64 + "-1-1")
    foreign.symlink_to(expected)
    foreign_file = roots / "not-a-pin"
    foreign_file.write_bytes(b"private")
    for project, tree in ((near, different), (work, expected), (moved, expected)):
        release(project, tree)
    prune(binary, folder, env, 2)
    assert foreign.is_symlink() and foreign_file.read_bytes() == b"private"
    store.collect()
    assert not expected.exists() and not different.exists()
    invoke(work, binary=binary, env=env)
    assert installed(store, work, "base") == expected
    release(work, expected)
    prune(binary, folder, env, 1)
    print("final release freed only eligible anchors and offline replay rebuilt the exact collected generation")


def physical_damage(store, folder):
    # A disposable single-user store lets this test violate Nix immutability. Never
    # remove, relink or chmod a path in the normal store.
    store.validate()
    roots = folder / "pins"
    roots.mkdir(mode=0o700)
    env = dict(store.env, CLOT_ROOTS=str(roots))
    work = folder / "work"
    seed(work, "npm", "base")
    invoke(work, binary=store.binary, env=env, lock=True)
    invoke(work, binary=store.binary, env=env)
    tree = installed(store, work, "base")
    receipt = inspect(work, binary=store.binary, env=env)
    left, right = [(tree / "node_modules" / name).resolve(strict=True) for name in ("clot-a", "clot-b")]
    modules = right / "node_modules"
    link = modules / "clot-leaf"
    swapped = (left / "node_modules/clot-leaf").resolve(strict=True)
    original = link.resolve(strict=True)
    if (not all(path.parent == store.store for path in (tree, left, right, swapped, original))
            or swapped == original or modules.resolve(strict=True) != modules
            or not link.is_symlink() or link.lstat().st_nlink != 1 or link.readlink() != original):
        raise RuntimeError("expected distinct disposable package links")
    mode = modules.stat().st_mode & 0o777
    modules.chmod(0o700)
    try:
        link.unlink()
        for missing in (True, False):
            if not missing:
                link.symlink_to(swapped)
            error = inspect(work, binary=store.binary, env=env, error="nix failed")
            assert "modified" in error and right.name in error
            try:
                check_tree(work, "base", env)
            except RuntimeError as exc:
                assert ("MODULE_NOT_FOUND" if missing else "AssertionError") in str(exc), exc
            else:
                raise AssertionError("Node accepted damaged package links")
    finally:
        if link.is_symlink():
            link.unlink()
        link.symlink_to(original)
        modules.chmod(mode)
    assert inspect(work, binary=store.binary, env=env) == receipt
    release(work, tree)
    prune(store.binary, folder, env, 1)
    print("after admission, proof and Node caught a missing child and a redirected child, restoring the link restored the proof")


def batch(store, folder):
    binary = store.binary
    mirror = FIXTURES / "archives"
    roots = folder / "pins"
    roots.mkdir(mode=0o700)
    env = dict(store.env, CLOT_ROOTS=str(roots))
    no_nix, trace = deny_nix(folder, env)
    for adapter, scenario in [("npm", "base"), ("pnpm", "peers"), ("bun", "base")]:
        base, first, second = [folder / (adapter + "-" + name) for name in ("base", "first", "second")]
        seed(base, adapter, scenario)
        invoke(base, adapter, lock=True, env=env, binary=binary)
        lock = (base / "clot.lock").read_bytes()
        tree = store.store / json.loads(lock)["root"]
        files = ["package.json", LOCKS[adapter], "clot.lock"]
        linked_worktree(base, first, files, env)
        run(["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "-q", "--detach", second, "HEAD"], base, env)
        prefix = [binary, "install-many", adapter, mirror, POLICY]

        def check(args, error):
            p = subprocess.run(args, cwd=folder, env=no_nix, text=True, capture_output=True, timeout=15)
            assert p.returncode != 0 and error in p.stderr and not p.stdout, p
            assert not trace.exists() and not (first / "node_modules").is_symlink()

        check([*prefix, first, first], "separate worktrees")
        upstream = second / LOCKS[adapter]
        raw = upstream.read_bytes()
        upstream.write_bytes(raw + b"\n")
        check([*prefix, first, second], "identical frozen worktrees")
        if adapter == "bun":
            upstream.unlink()
            shutil.copyfile(FIXTURES / "base/package-lock.json", second / "package-lock.json")
            check([*prefix, first, second], "bun.lock")
        upstream.write_bytes(raw)
        (second / "clot.lock").write_bytes(lock + b"\n")
        check([*prefix, first, second], "identical frozen worktrees")
        (second / "clot.lock").write_bytes(lock)
        (second / "node_modules").mkdir()
        p = subprocess.run([*prefix, first, second], cwd=folder, env=no_nix, text=True, capture_output=True, timeout=15)
        assert p.returncode == 2 and "unmanaged" in p.stderr and p.stdout.count(" -> ") == 1, p
        assert lease(first, tree) and not (second / "node_modules").is_symlink()
        (second / "node_modules").rmdir()
        result = run([*prefix, first, second], folder, no_nix)
        assert result.count(" -> ") == 2 and not trace.exists()
        for work in [first, second]:
            assert (work / "clot.lock").read_bytes() == lock and (work / LOCKS[adapter]).read_bytes() == raw
            assert lease(work, tree).lstat().st_ino == pin(roots, tree).lstat().st_ino
            check_tree(work, scenario, env)
        assert inspect(first, env=env, binary=binary) == inspect(second, env=env, binary=binary)
        assert pin(roots, tree).lstat().st_nlink == 3
        for work in [first, second]:
            release(work, tree)
        prune(binary, folder, env, 1)
        print(adapter, "mixed group refused, partial batch recovered without Nix and published both exact trees")


def interrupted(store, folder):
    from isolated import install_tools

    gate = folder / "gate"
    gate.mkdir()
    shim = gate / "host"
    shim.write_text(f"""#!/bin/sh
set -eu
"{store.root / 'host'}" "$@"
if test "$1" = observe && test -z "$2" && test -f "{gate / 'edit'}"; then
    case "$(cat "{gate / 'edit'}")" in
        bytes) echo >> "$6" ;;
        mode) chmod u+x "$6" ;;
        symlink) mv "$6" "$6.copy" && ln -s "$6.copy" "$6" ;;
    esac
fi
if test "$1" = attach && test -n "$5" && test -f "{gate / 'pause'}"; then
    touch "{gate / 'ready'}"
    for i in $(seq 1 1000); do
        test ! -e "{gate / 'done'}" || exit 0
        sleep 0.02
    done
    exit 1
fi
""")
    shim.chmod(0o700)
    package = install_tools(store, store.root / "clot", store.root / "verifier", "interrupt-package",
                            store.root / "source/tests/isolated.nix", host=shim)
    binary = package / "bin/clot"
    roots = folder / "pins"
    roots.mkdir(mode=0o700)
    env = dict(store.env, CLOT_ROOTS=str(roots))
    base, work = folder / "base", folder / "work"
    seed(base, "npm", "base")
    # Edit after the final observation, both on first publication and a no-op refresh.
    upstream = base / "package-lock.json"
    original = upstream.read_bytes()
    for edit in ("bytes", "bytes", "mode", "symlink"):
        (gate / "edit").write_text(edit)
        result = subprocess.run([binary, "lock", "npm", base, FIXTURES / "archives", POLICY],
                                cwd=base, env=env, capture_output=True, timeout=60)
        assert result.returncode == 2 and not result.stdout and b"rerun lock" in result.stderr, result
        assert (base / "clot.lock").is_file()
        if edit == "bytes":
            assert upstream.read_bytes() == original + b"\n"
            upstream.write_bytes(original)
        elif edit == "mode":
            assert upstream.stat().st_mode & 0o100
            upstream.chmod(0o644)
        else:
            assert upstream.is_symlink()
            upstream.with_suffix(".json.copy").replace(upstream)
    (gate / "edit").write_text("mode")
    invoke(base, binary=binary, env=env, error="frozen inputs changed")
    upstream.chmod(0o644)
    activate(binary, base, env, error="frozen inputs changed")
    upstream.chmod(0o644)
    assert not os.path.lexists(base / "node_modules")
    (gate / "edit").unlink()
    invoke(base, lock=True, binary=binary, env=env)
    linked_worktree(base, work, ["package.json", "package-lock.json", "clot.lock"], env)
    deny, trace = deny_nix(folder, env)
    for project in (base, work):
        invoke(project, binary=binary, env=deny)
    old = installed(store, work, "base")
    probe = folder / "other-release"
    seed(probe, "npm", "base")
    shutil.copyfile(base / "clot.lock", probe / "clot.lock")
    activate(store.binary, probe, deny, error="no local admission")
    assert not trace.exists() and not (probe / "node_modules").is_symlink()
    invoke(probe, env=deny, binary=store.binary, error="nix failed")
    assert trace.exists() and not (probe / "node_modules").is_symlink()
    trace.unlink()
    print("a different packaged release could not reuse another release's admission")
    previous = store.closure(old)
    seed(work, "npm", "change")
    invoke(work, binary=binary, env=env, lock=True)
    next_tree = store.store / json.loads((work / "clot.lock").read_text())["root"]
    following = store.closure(next_tree)
    assert len(previous & following) == 3 and len(previous - following) == len(following - previous) == 2
    (gate / "pause").touch()
    args = [*command(binary, work, "npm"), "--locked"]

    @contextlib.contextmanager
    def paused(argv, links=2):
        for event in ("ready", "done"):
            (gate / event).unlink(missing_ok=True)
        with subprocess.Popen(argv, cwd=work, env=deny, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as writer:
            try:
                end = time.monotonic() + 45
                while not (gate / "ready").exists():
                    if writer.poll() is not None:
                        raise AssertionError(writer.communicate())
                    if time.monotonic() >= end:
                        raise TimeoutError("no shared root")
                    time.sleep(0.01)
                assert not trace.exists() and lease(work, next_tree).lstat().st_nlink == links
                yield writer
            finally:
                (gate / "done").touch()
                if writer.poll() is None:
                    writer.kill()
                writer.communicate(timeout=10)

    with paused(args) as writer:
        with (roots / ".anchors.lock").open("rb") as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise AssertionError("pruning is not excluded")
        invoke(work, env=env, binary=binary, error="another install is active")
        store.collect()
        for project in (work, base):
            assert installed(store, project, "base") == old
        writer.kill()
    assert writer.returncode == -signal.SIGKILL
    prune(binary, folder, env, 0)
    store.collect()
    assert installed(store, work, "base") == old and store.closure(next_tree) == following
    # Keep another valid lease so a copied link cannot be detected from the count alone.
    sibling = folder / "sibling"
    seed(sibling, "npm", "change")
    shutil.copyfile(work / "clot.lock", sibling / "clot.lock")
    (gate / "pause").unlink()
    activate(binary, sibling, deny)
    (gate / "pause").touch()
    inode = (work / "node_modules").lstat().st_ino
    for argv in (args, [binary, "activate", "npm", work, POLICY]):
        with paused(argv, links=3) as writer:
            held = lease(work, next_tree)
            ticket = pin(roots, next_tree)
            assert held.lstat().st_ino == ticket.lstat().st_ino
            held.unlink()
            held.symlink_to(next_tree)
            assert held.lstat().st_ino != ticket.lstat().st_ino and ticket.lstat().st_nlink == 2
            assert lease(sibling, next_tree).lstat().st_ino == ticket.lstat().st_ino
            (gate / "done").touch()
            stdout, stderr = writer.communicate(timeout=20)
            assert writer.returncode == 2 and not stdout and "retained lease changed" in stderr, (stdout, stderr)
        assert (work / "node_modules").lstat().st_ino == inode and installed(store, work, "base") == old
        assert not (work / ".clot/next").is_symlink()
        print(argv[1], "refused a same-target copy before publication, previous generation intact")
        if argv[1] == "install":
            held.unlink()
    release(sibling, next_tree)
    invoke(work, binary=binary, env=deny)
    assert not trace.exists() and installed(store, work, "change") == next_tree
    release(work, old)
    prune(binary, folder, env, 0)
    store.collect()
    assert installed(store, base, "base") == old
    release(base, old)
    prune(binary, folder, env, 1)
    store.collect()
    assert all(not p.exists() for p in previous - following)
    assert installed(store, work, "change") == next_tree and store.closure(next_tree) == following
    release(work, next_tree)
    prune(binary, folder, env, 1)
    store.collect()
    assert all(not p.exists() for p in following)
    print("post-link pause excluded prune, SIGKILL and GC preserved both trees, final release freed only unshared outputs")


def abandoned_admission(store, folder, held=True):
    binary = store.binary
    roots, project = folder / "pins", folder / "work"
    roots.mkdir(mode=0o700)
    env = dict(store.env, CLOT_ROOTS=str(roots))
    seed(project, "npm", "base")
    # Lose the writer just after registration, then before a delayed helper calls Nix.
    for i in range(2):
        paused(project, FIXTURES / "archives", f"kill-{i}", kill=True, environment=env, binary=binary, late=i == 1)
        assert not (project / "clot.lock").exists() and not list(roots.glob("*.record"))
    unused = [p for p in roots.iterdir() if p.is_symlink()]
    assert len(unused) == 2 and all(p.lstat().st_nlink == 1 for p in unused)
    tree, = {p.resolve(strict=True) for p in unused}
    store.collect()
    assert tree.exists()
    invoke(project, lock=True, binary=binary, env=env)
    denied, trace = deny_nix(folder, env)
    if not held:
        prune(binary, folder, denied, 3)
        prune(binary, folder, denied, 0)
        assert not trace.exists() and not list(roots.glob("clot-v1-*"))
        store.collect()
        assert not tree.exists()
        print("without a lease, one prune released the retry and both abandoned roots")
        return
    activate(binary, project, denied)
    entry, = roots.glob("*.record")
    stored = entry.read_bytes()
    active = lease(project, tree).lstat().st_ino
    assert all(active != p.lstat().st_ino for p in unused)
    # Preserve every anchor when a record cannot identify the replacement.
    entry.write_bytes(b"invalid\n" + str(tree).encode())
    prune(binary, folder, denied, 0)
    entry.write_bytes(stored)
    prune(binary, folder, denied, 2)
    prune(binary, folder, denied, 0)
    assert entry.read_bytes() == stored and all(not p.is_symlink() for p in unused)
    assert pin(roots, tree).lstat().st_ino == active and not trace.exists()
    store.collect()
    assert installed(store, project, "base") == tree
    activate(binary, project, denied)
    assert not trace.exists()
    release(project, tree)
    prune(binary, folder, denied, 1)
    store.collect()
    assert not tree.exists()
    print("two SIGKILLs including delayed Nix, one prune released abandoned roots and kept the live lease")
    with tempfile.TemporaryDirectory(dir=store.root, prefix="idle-") as other:
        abandoned_admission(store, Path(other), held=False)


def qualify_pins(store):
    store.validate()
    for test in (retained, interrupted, abandoned_admission, batch, physical_damage, activation):
        with tempfile.TemporaryDirectory(dir=store.root, prefix="pins-") as directory:
            test(store, Path(directory))
