import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, urlsplit

from bench import linked_worktree
from install import paths
from proof import inspect
from recovery import command, prepare
from reference import PACKAGE, ROOT, check_tree, run

NIX = Path(shutil.which("nix"))
STORE = Path(shutil.which("nix-store"))
BINARY = PACKAGE / "bin/clot"


class LocalStore:
    def __init__(self, folder):
        self.binary = BINARY
        self.root = folder.resolve(strict=True)
        self.store = self.root / "store"
        self.state = self.root / "state"
        self.dirs = dict(store=str(self.store), state=str(self.state), log=str(self.root / "log"))
        self.uri = "local?" + "&".join(f"{k}={v}" for k, v in self.dirs.items())
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.root / "home"), LC_ALL="C",
                        NIX_USER_CONF_FILES="/dev/null", NIX_CONF_DIR=str(self.root / "etc"),
                        NIX_STORE_DIR=str(self.store), NIX_STATE_DIR=str(self.state),
                        NIX_LOG_DIR=self.dirs["log"], NIX_REMOTE=self.uri,
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                        NIX_CONFIG="sandbox = false\nbuild-users-group =\nsubstituters =\nbuilders =\n"
                                   "experimental-features = nix-command flakes\nkeep-derivations = false\n"
                                   "keep-outputs = false\nallow-import-from-derivation = false\n")
        for d in ("home", "etc", "bin"):
            (self.root / d).mkdir()
        self.marker = self.root / "created-by-clot"
        self.marker.write_text(self.uri)
        self.validate()

    def call(self, program, *args):
        return run([program, "--store", self.uri, *args], self.root, self.env)

    def validate(self):
        if (self.root.parent != ROOT or not self.root.name.startswith("store-test-")
                or self.marker.is_symlink() or self.marker.read_text() != self.uri
                or self.env["NIX_REMOTE"] != self.uri or self.env["NIX_STATE_DIR"] != str(self.state)
                or self.env["NIX_STORE_DIR"] != str(self.store)
                or any(Path(p).resolve() != Path(p) or Path(p).parent != self.root for p in self.dirs.values())):
            raise RuntimeError("refusing an unverified store")
        info = urlsplit(json.loads(self.call(NIX, "store", "info", "--json"))["url"])
        actual = self.call(NIX, "eval", "--raw", "--expr", "builtins.storeDir")
        db = self.state / "db/db.sqlite"
        if (info.scheme != "local" or info.netloc or info.path or dict(parse_qsl(info.query)) != self.dirs
                or actual != str(self.store) or not db.is_file() or db.resolve() != db):
            raise RuntimeError("store identity mismatch")

    def collect(self):
        self.validate()
        self.call(STORE, "--gc")

    def closure(self, tree):
        refs = {Path(p) for p in self.call(STORE, "--query", "--requisites", tree).splitlines()}
        if tree not in refs or any(p.parent != self.store or not p.exists() for p in refs):
            raise AssertionError(("unexpected closure", refs))
        return refs

    def use_host_tools(self):
        entry = BINARY.resolve(strict=True).parents[1] / "share/clot/nix/project.nix"
        keyword, module, hint = entry.read_text().split()
        assert keyword == "import" and Path(module).is_file()
        core = json.loads(Path(hint).read_text())["core"]["value"]
        defaults = dict(builder="/bin/bash", system="aarch64-darwin", args=["-eu", "-c", 'eval "$buildCommand"'],
                        PATH="/usr/bin:/bin", node=str(Path(shutil.which("node")).resolve().parents[1]))
        spec = dict(defaults=dict(value=defaults, context={}), core=dict(value=core, context={}))
        metadata = self.root / "builder.json"
        metadata.write_text(json.dumps(spec))
        replacement = self.root / "project.nix"
        replacement.write_text(f"import {module} {metadata}\n")
        wrapper = self.root / "bin/nix"
        wrapper.write_text(f"""#!{sys.executable}
import os, sys
args = sys.argv[1:]
if '--file' in args:
    pos = args.index('--file') + 1
    if args[pos] != {str(entry)!r}:
        raise RuntimeError('unexpected Nix entry')
    args[pos] = {str(replacement)!r}
elif 'path-info' not in args and 'verify' not in args:
    raise RuntimeError('unexpected Nix query')
os.execv({str(NIX)!r}, ['nix', '--store', {self.uri!r}, *args])
""")
        wrapper.chmod(0o700)
        self.env["PATH"] = str(self.root / "bin") + os.pathsep + self.env["PATH"]


def installed(store, project, case):
    live = project / "node_modules"
    root = live.resolve(strict=True).parent
    if root.parent != store.store or not live.is_symlink():
        raise AssertionError(("wrong physical store", live, root))
    closure = store.closure(root)
    if set(paths(root).values()) | {root} != closure:
        raise AssertionError(("wrong package closure", closure))
    check_tree(project, case, store.env)
    return root


def install(store, project, case):
    frozen = {p: p.read_bytes() for p in project.glob("*.json")}
    run(command(store.binary, project, "npm"), project, store.env)
    if any(p.read_bytes() != b for p, b in frozen.items()) or list((project / ".clot").glob("candidate*")):
        raise AssertionError("changed inputs or leftover hold")
    return installed(store, project, case)


def interrupt(store, project, expected=None, *, edit=False):
    gate = Path(tempfile.mkdtemp(dir=store.root, prefix="gate-"))
    tool = "nix" if expected else "nix-store"
    wrapper = gate / tool
    wrapper.write_text("""#!/bin/sh
set -eu
if test -n "$REAL_STORE"; then "$REAL_STORE" --store "$NIX_REMOTE" "$@"; else "$REAL_TOOL" "$@"; fi
touch "$GATE/ready"
for i in $(seq 1 1000); do
    test ! -e "$GATE/done" || exit 0
    sleep 0.02
done
exit 1
""")
    wrapper.chmod(0o700)
    original = shutil.which(tool, path=store.env["PATH"])
    env = dict(store.env, GATE=str(gate), REAL_STORE="" if expected else str(STORE),
               REAL_TOOL=original, PATH=str(gate) + ":" + store.env["PATH"])
    args = command(store.binary, project, "npm")
    if expected:
        args.extend(["--expect-root", expected])
    with subprocess.Popen(args, env=env, cwd=project,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as writer:
        try:
            end = time.monotonic() + 90
            while not (gate / "ready").exists():
                if writer.poll() is not None:
                    raise AssertionError(writer.communicate())
                if time.monotonic() >= end:
                    raise TimeoutError("no retained generation")
                time.sleep(0.02)
            if edit:
                live = project / "node_modules"
                assert not live.exists() and not live.is_symlink(), "visible before the frozen input check"
                lock = project / "package-lock.json"
                lock.write_bytes(lock.read_bytes() + b"\n")
            else:
                installed(store, project, "base")
        finally:
            if writer.poll() is None and not edit:
                writer.kill()
            (gate / "done").touch()
        stdout, stderr = writer.communicate(timeout=20)
        if edit:
            assert writer.returncode == 2 and "frozen inputs changed" in stderr and not stdout, stderr
            assert not live.exists() and not live.is_symlink() and not (project / ".clot/next").is_symlink()
        elif writer.returncode != -signal.SIGKILL:
            raise AssertionError("interruption missed")


def broken_publication(store):
    for pinned in (False, True):
        for collected in (False, True):
            with tempfile.TemporaryDirectory(dir=store.root, prefix="broken-") as folder:
                project = Path(folder) / "before"
                prepare(project, "npm", "base")
                base = install(store, project, "base")
                if collected:
                    project = project.rename(Path(folder) / "moved")
                    store.collect()
                    assert not base.exists()
                else:
                    (project / ".clot/roots" / base.name).unlink()
                    assert base.exists()
                live = project / "node_modules"
                assert live.is_symlink() and not live.exists()
                interrupt(store, project, base.name if pinned else None, edit=True)
                assert (project / ".clot/roots" / base.name).resolve(strict=True) == base
                prepare(project, "npm", "base")
                assert install(store, project, "base") == base
                print("broken link stayed invisible through rejected repair", "pinned" if pinned else "ordinary",
                      "collected output" if collected else "missing root")


def expect_root(store):
    def invoke(name, error=None):
        files = {p: p.read_bytes() for p in project.glob("*.json")}
        args = [*command(store.binary, project, "npm"), "--expect-root", name]
        result = subprocess.run(args, cwd=project, env=store.env, capture_output=True, text=True, timeout=90)
        if error:
            assert result.returncode == 2 and error in result.stderr and not result.stdout, (name, result)
        else:
            assert not result.returncode, result.stderr
        assert files == {p: p.read_bytes() for p in project.glob("*.json")}
        assert not list((project / ".clot").glob("candidate*"))

    with tempfile.TemporaryDirectory(dir=store.root, prefix="expected-") as folder:
        parent = Path(folder) / "source"
        project = Path(folder) / "next"
        prepare(parent, "npm", "base")
        linked_worktree(parent, project, ["package.json", "package-lock.json", "npm.plan.json"], store.env)
        base = install(store, parent, "base")
        proof = inspect(parent, env=store.env, binary=store.binary)
        name = json.loads(proof)["root"]
        assert name == base.name
        roots = project / ".clot/roots"
        live = project / "node_modules"
        for invalid in ("", "../" + name, name.replace("-npm-", "-bun-"), str(base)):
            invoke(invalid, "expected a matching generation name")
        assert not roots.exists()
        mismatch = "0" * 32 + "-clot-npm-tree"
        invoke(mismatch, "do not produce the expected generation")
        assert not live.is_symlink() and not list(roots.iterdir())
        target = roots / name
        target.write_text("foreign file")
        invoke(name, "invalid retained root")
        assert target.read_text() == "foreign file"
        target.unlink()
        target.symlink_to(project / "missing")
        invoke(name, "invalid retained root")
        assert os.readlink(target) == str(project / "missing")
        target.unlink()
        target.symlink_to(base)
        invoke(name)
        assert inspect(project, env=store.env, binary=store.binary) == proof
        (parent / "node_modules").unlink()
        (parent / ".clot/roots" / name).unlink()
        store.collect()
        assert installed(store, project, "base") == base
        print("receipt pin independently retained a linked tree, refused mismatches and preserved foreign entries")

        lock = project / "package-lock.json"
        lock.write_bytes(lock.read_bytes() + b"\n")
        inode = live.lstat().st_ino
        invoke(name, "do not produce the expected generation")
        assert live.lstat().st_ino == inode and installed(store, project, "base") == base
        prepare(parent, "npm", "change")
        changed = install(store, parent, "change")
        prepare(project, "npm", "change")
        invoke(name, "do not produce the expected generation")
        assert live.lstat().st_ino == inode and list(roots.iterdir()) == [target]
        interrupt(store, project, changed.name)
        (parent / "node_modules").unlink()
        (parent / ".clot/roots" / changed.name).unlink()
        store.collect()
        assert live.lstat().st_ino == inode and installed(store, project, "base") == base
        assert (roots / changed.name).resolve(strict=True) == changed
        invoke(changed.name)
        assert installed(store, project, "change") == changed
        check_tree(base, "base", store.env)
        live.unlink()
        (roots / changed.name).unlink()
        store.collect()
        assert not changed.exists()
        invoke(changed.name)
        assert installed(store, project, "change") == changed
        print("interrupted pinned replacement retained both trees, recovered and rebuilt a collected generation")


def late_child(store):
    def wait(path):
        end = time.monotonic() + 75
        while not path.exists():
            if time.monotonic() > end:
                raise TimeoutError(f"delayed Nix child missed {path.name}")
            time.sleep(0.02)

    with tempfile.TemporaryDirectory(dir=store.root, prefix="late-") as scratch:
        gate = Path(scratch)
        project = gate / "work"
        prepare(project, "npm", "base")
        prepare(project, "bun", "base")
        state = project / ".clot"
        wrapper = gate / "nix"
        wrapper.write_text(f"""#!{sys.executable}
from pathlib import Path
import subprocess, sys, time
gate = Path(__file__).parent
pending = Path(sys.argv[sys.argv.index("--out-link") + 1])
assert pending.parent == gate / "work/.clot" and pending.name.startswith("candidate-")
(gate / "ready").touch()
end = time.monotonic() + 60
while not (gate / "release").exists():
    if time.monotonic() >= end:
        raise TimeoutError("unreleased child")
    time.sleep(0.02)
result = subprocess.run([{str(store.root / "bin/nix")!r}, *sys.argv[1:]], capture_output=True, timeout=60)
(gate / "status").write_text(str(result.returncode))
(gate / "done").touch()
""")
        wrapper.chmod(0o700)
        env = dict(store.env, PATH=str(gate) + os.pathsep + store.env["PATH"])
        with subprocess.Popen(command(store.binary, project, "npm"), cwd=project, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as parent:
            try:
                wait(gate / "ready")
                loser = subprocess.run(command(store.binary, project, "bun"), cwd=project, env=store.env,
                                       text=True, capture_output=True, timeout=10)
                assert loser.returncode == 2 and "another install is active" in loser.stderr
                assert not (project / "node_modules").is_symlink() and not list((state / "roots").iterdir())
                parent.kill()
                assert parent.wait(timeout=5) == -signal.SIGKILL
                prepare(project, "npm", "change")
                current = install(store, project, "change")
                prepare(project, "npm", "base")
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait(timeout=5)
                (gate / "release").touch()
                if (gate / "ready").exists():
                    wait(gate / "done")
        assert (gate / "status").read_text() == "0"
        pending, = state.glob("candidate-*")
        orphan = pending.resolve(strict=True)
        assert orphan != current and orphan.parent == store.store
        prepare(project, "npm", "change")
        store.collect()
        assert pending.resolve(strict=True) == orphan and installed(store, project, "change") == current
        assert install(store, project, "change") == current
        store.collect()
        assert not orphan.exists() and installed(store, project, "change") == current
        print("late Nix child could only retain its private temporary root, next install and GC released it")


def swapped(store, project, tree):
    modules = paths(tree)
    expr = f'''builtins.derivation {{
      name = "clot-npm-tree";
      system = builtins.currentSystem;
      builder = "/bin/bash";
      source = builtins.storePath "{tree}";
      a = builtins.storePath "{modules['clot-a']}";
      b = builtins.storePath "{modules['clot-b']}";
      args = ["-eu" "-c" ''
        /bin/mkdir -p "$out/node_modules"
        /bin/cp "$source/package.json" "$source/clot-plan.json" "$out/"
        /bin/ln -s "$b" "$out/node_modules/clot-a"
        /bin/ln -s "$a" "$out/node_modules/clot-b"
      ''];
    }}'''
    wrong = Path(store.call(NIX, "--offline", "build", "--no-link", "--print-out-paths", "--impure", "--expr", expr))
    assert wrong.parent == store.store and store.closure(wrong) - {wrong} == store.closure(tree) - {tree}
    live = project / "node_modules"
    previous = os.readlink(live)
    root = project / ".clot/roots" / wrong.name
    root.symlink_to(wrong)
    live.unlink()
    try:
        live.symlink_to(f".clot/roots/{wrong.name}/node_modules")
        inspect(project, env=store.env, binary=store.binary, error="installed manifest disagrees with plan")
        try:
            check_tree(project, "change", store.env)
        except RuntimeError as error:
            if "AssertionError" not in str(error):
                raise
        else:
            raise AssertionError("Node accepted crossed links")
        print("Blood proof and Node independently rejected a valid closure with crossed links")
    finally:
        live.unlink()
        live.symlink_to(previous)


def qualify(store):
    broken_publication(store)
    expect_root(store)
    late_child(store)
    first, other = store.root / "first", store.root / "second"
    files = ["package.json", "package-lock.json", "npm.plan.json"]
    prepare(first, "npm", "base")
    linked_worktree(first, other, files, store.env)
    base = install(store, first, "base")
    assert install(store, other, "base") == base
    old = store.closure(base)
    prepare(other, "npm", "change")
    interrupt(store, other)
    roots = other / ".clot/roots"
    candidate, = (other / ".clot").glob("candidate-*")
    changed = candidate.resolve(strict=True)
    assert changed.parent == store.store and (roots / changed.name).resolve(strict=True) == changed != base
    candidate.unlink()
    new = store.closure(changed)
    assert len(old & new) == 3 and len(old - new) == len(new - old) == 2
    store.collect()
    assert installed(store, first, "base") == installed(store, other, "base") == base
    assert store.closure(changed) == new
    print("after SIGKILL and isolated GC both worktrees load the old tree and the retained replacement survives")
    assert install(store, other, "change") == changed
    (roots / base.name).unlink()
    store.collect()
    assert installed(store, first, "base") == base and installed(store, other, "change") == changed
    (first / "node_modules").unlink()
    (first / ".clot/roots" / base.name).unlink()
    unregistered = store.root / "plain-link"
    unregistered.symlink_to(base)
    store.collect()
    assert not unregistered.exists() and all(not p.exists() for p in old - new)
    assert store.closure(changed) == new and installed(store, other, "change") == changed
    print("released first root, collected two unshared outputs, preserved all three shared packages")
    git = ["git", "-c", "core.hooksPath=/dev/null", "worktree", "move"]
    moved, lost = store.root / "moved", store.root / "lost"
    run([*git, other, moved], first, store.env)
    assert install(store, moved, "change") == changed
    store.collect()
    assert installed(store, moved, "change") == changed
    run([*git, moved, lost], first, store.env)
    store.collect()
    assert not changed.exists() and not (lost / "node_modules").exists()
    assert install(store, lost, "change") == changed
    store.collect()
    assert installed(store, lost, "change") == changed
    print("move with reinstall stayed live, move alone lost retention, offline reinstall recovered the identical root")
    assert json.loads(inspect(lost, env=store.env, binary=store.binary))["root"] == changed.name
    store.validate()
    swapped(store, lost, changed)
    file = paths(changed)["clot-b"] / "index.js"
    if file.parent.parent != store.store or file.resolve(strict=True) != file or file.stat().st_nlink != 1:
        raise AssertionError("refusing to modify a shared object")
    file.chmod(0o600)
    file.write_text("deliberately changed synthetic module\n")
    error = inspect(lost, env=store.env, binary=store.binary, error="nix failed")
    assert "modified" in error and file.parent.name in error, error
    print("proof worked after collection and refused a changed physical package in the disposable store")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        local = LocalStore(Path(folder))
        local.env["NIX_REMOTE"] = "invalid-test-uri"
        try:
            local.validate()
        except RuntimeError as error:
            if "refusing an unverified store" not in str(error):
                raise
            print("rejected store identity drift before contacting Nix")
        else:
            raise AssertionError("store gate accepted changed binding")
        local.env["NIX_REMOTE"] = local.uri
        local.use_host_tools()
        qualify(local)
