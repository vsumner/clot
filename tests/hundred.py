"""Live 100-worktree demonstration on the local Mac daemon. No normal-store collection."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile

from bench import linked_worktree, measure
from checkout import linked
from cohort import execute
from companion import invoke
from daemon import Daemon
from install import DENY
from layers import fixture
from plans import POLICY
from proof import inspect
from reference import LOCKS, ROOT, check_tree, seed
from retention import deny_nix, lease, pin, prune, release

SIZE = 100


def demonstrate(store):
    top, binary = store.root, store.binary
    print("Preparing 128 synthetic instances with 123 direct imports. Lifecycle scripts are off.")
    with contextlib.redirect_stdout(io.StringIO()):
        mirror = fixture(top / "fixture", limit=True, binary=binary)
    expected = check_tree(mirror.parent / "offline/pnpm", "layers-limit", store.env)
    lock = LOCKS["pnpm"]
    source = top / "source"
    seed(source, "pnpm", "fixture", top)
    roots = top / "pins"
    roots.mkdir(mode=0o700)
    env = dict(store.env, CLOT_ROOTS=str(roots))
    setup = measure([binary, "lock", "pnpm", source, mirror, POLICY], source, env)
    names = ("package.json", lock, "clot.lock")
    assert all((source / f).read_bytes() == (mirror.parent / f).read_bytes() for f in names[:2])
    frozen = [(source / n).read_bytes() for n in names]
    saved = json.loads((ROOT / "docs/daemon.json").read_bytes())["cases"]["128-pnpm"]
    tree = store.store / json.loads(frozen[2])["root"]
    assert str(tree) == saved["root"] and not (source / "node_modules").is_symlink()
    anchor = pin(roots, tree)
    assert anchor.lstat().st_nlink == 1
    print(f'Clot admitted {tree.name} in {setup["ms"]:.1f} ms with {setup["builds"]} builds.')
    print(f"Creating {SIZE} linked Git worktrees with the upstream lock and {len(frozen[2])}-byte companion.")
    work = [top / f"checkout-{i:03d}" for i in range(SIZE)]
    linked_worktree(source, work[0], names, env)
    for p in work[1:]:
        linked(source, p, env)
    for p in work:
        assert (p / ".git").is_file() and not (p / "pnpm.plan.json").exists()
        assert not (p / "node_modules").exists() and not (p / "node_modules").is_symlink()
        assert [(p / n).read_bytes() for n in names] == frozen

    # This timer covers only the guarded batch command, including sandbox startup.
    guarded, trace = deny_nix(top, env)
    elapsed, output = execute([[*DENY, binary, "install-many", "pnpm", mirror, POLICY, *work]], top, guarded)
    assert not trace.exists()
    assert output == "".join(f"{p}/node_modules -> .clot/roots/{tree.name}/node_modules\n" for p in work)
    token = anchor.lstat()
    assert token.st_nlink == SIZE + 1
    for p in work:
        link = lease(p, tree).lstat()
        assert (link.st_dev, link.st_ino) == (token.st_dev, token.st_ino)
        assert (p / "node_modules").resolve(strict=True) == tree / "node_modules"
        assert [(p / n).read_bytes() for n in names] == frozen
    print(f"{SIZE} installs · {elapsed/1000:.3f} s · one registered root · zero Nix calls during install-many")
    print("Checking Node loads in every checkout and full physical proofs at both ends.")
    for p in work:
        assert check_tree(p, "layers-limit", env) == expected
    for p in (work[0], work[-1]):
        proof = inspect(p, env=env, binary=binary)
        assert hashlib.sha256(proof.encode()).hexdigest() == saved["proof"]
    print(f"All {SIZE * len(json.loads(expected)):,} declared entry loads matched pnpm. Both proofs matched the original Nix closure.")

    last = work[-1]
    inode = (last / "node_modules").lstat().st_ino
    (last / lock).write_bytes(frozen[1] + b"\n")
    invoke(last, "pnpm", binary=binary, env=guarded, mirror=mirror, error="clot.lock")
    assert (last / "node_modules").lstat().st_ino == inode and (last / "clot.lock").read_bytes() == frozen[2]
    assert check_tree(last, "layers-limit", env) == expected
    print("One extra byte in the upstream lock was rejected. The previous install still loads.")
    for p in work[:-1]:
        release(p, tree)
    prune(binary, top, guarded, 0)
    assert anchor.lstat().st_nlink == 2 and lease(last, tree).lstat().st_ino == token.st_ino
    assert check_tree(last, "layers-limit", env) == expected
    release(last, tree)
    prune(binary, top, guarded, 1)
    assert not trace.exists() and not anchor.is_symlink()
    print("Pruning kept the last checkout alive and released the root after its final lease.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run ./check --worktrees without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="daemon-test-") as temp:
        with contextlib.redirect_stderr(io.StringIO()):
            local = Daemon(Path(temp), Path(sys.argv[1]), "HEAD")
        print(f'Clot · {SIZE} Git worktrees · local Nix {local.inventory["daemon"]["version"]} daemon')
        demonstrate(local)
    print("Removed the temporary worktrees. No garbage collection ran.")
