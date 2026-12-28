import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from recovery import prepare
from reference import FIXTURES, PACKAGE, ROOT, check_tree

BINARY = PACKAGE / "bin/clot"


def transient_edit(folder, args, first, other):
    gate = folder / "edit"
    gate.mkdir()
    wrapper = gate / "nix"
    wrapper.write_text("""#!/bin/sh
set -eu
case "$EDIT" in
    bytes)
        cp "$INPUT" "$BACKUP"
        trap 'cp "$BACKUP" "$INPUT"' EXIT
        echo >> "$INPUT" ;;
    mode)
        trap 'chmod u-x "$INPUT"' EXIT
        chmod u+x "$INPUT" ;;
    alias)
        ln -sf "$BACKUP" "$INPUT" ;;
esac
"$REAL_NIX" "$@"
""")
    wrapper.chmod(0o700)
    project = args[3]
    live = project / "node_modules"
    inode = live.lstat().st_ino
    backup = gate / "original"
    env = dict(os.environ, REAL_NIX=shutil.which("nix"), BACKUP=str(backup),
               PATH=str(gate) + os.pathsep + os.environ["PATH"])

    def reject(edit, path, *flags):
        before = path.read_bytes(), path.stat().st_mode
        policy = path if edit == "alias" else args[-1]
        result = subprocess.run([*args[:-1], policy, *flags], cwd=project, env=dict(env, INPUT=str(path), EDIT=edit),
                                capture_output=True, text=True, timeout=90)
        assert result.returncode == 2 and "frozen inputs changed" in result.stderr, (edit, path, result)
        if edit != "alias":
            assert (path.read_bytes(), path.stat().st_mode) == before
        assert live.lstat().st_ino == inode
        assert live.resolve(strict=True).parent == first

    lock = project / "package-lock.json"
    reject("bytes", lock, "--expect-root", other.name)
    reject("bytes", lock)
    reject("bytes", args[-1])
    alias = gate / "policy.json"
    alias.symlink_to(args[-1])
    backup.write_bytes(args[-1].read_bytes() + b"\n")
    reject("alias", alias)
    assert alias.resolve() == backup
    for path in (lock, project / "npm.plan.json", project / "package.json", args[-1]):
        reject("mode", path)
    print("refused transient bytes, modes and a redirected policy during Nix import")


def verify(folder):
    project = folder / "work"
    mirror = folder / "mirror"
    tools = folder / "bin"
    log = folder / "calls"
    tools.mkdir()
    shutil.copytree(FIXTURES / "archives", mirror)
    for tool in ["nix", "nix-store"]:
        path = tools / tool
        path.write_text(f'#!/bin/sh\nprintf "%s\\n" {tool} >> "$CALL_LOG"\nexec "{shutil.which(tool)}" "$@"\n')
        path.chmod(0o700)
    env = dict(os.environ, PATH=str(tools) + ":" + os.environ["PATH"], CALL_LOG=str(log))
    policy = folder / "policy.json"
    shutil.copyfile(ROOT / "policy.json", policy)
    args = [BINARY, "install", "npm", project, mirror, policy]
    live = project / "node_modules"

    def install(label, expected, case="base", error=None):
        log.write_text("")
        before = {p: p.read_bytes() for p in project.glob("*.json")}
        result = subprocess.run(args, cwd=project, env=env, capture_output=True, text=True, timeout=90)
        calls = log.read_text().splitlines()
        if calls != expected or result.returncode != (2 if error else 0) or (error and error not in result.stderr):
            raise AssertionError((label, calls, result.returncode, result.stderr[-900:]))
        if before != {p: p.read_bytes() for p in project.glob("*.json")}:
            raise AssertionError("frozen inputs changed")
        print(label, calls, check_tree(project, case, env))
        return live.resolve(strict=True).parent

    prepare(project, "npm", "base")
    first = install("fresh", ["nix", "nix-store"])
    inode = live.lstat().st_ino
    if install("refresh", ["nix"]) != first or live.lstat().st_ino != inode:
        raise AssertionError("lost identical generation")
    archive = mirror / "clot-a-1.0.0.tgz"
    valid = archive.read_bytes()
    original = archive.stat()
    archive.write_bytes(valid[:-1] + bytes([valid[-1] ^ 1]))
    os.utime(archive, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert archive.stat().st_mtime_ns == original.st_mtime_ns and archive.stat().st_size == original.st_size
    if install("modified archive with unchanged size and mtime", ["nix"], error="integrity mismatch") != first:
        raise AssertionError("replaced live tree after integrity failure")
    archive.write_bytes(valid)
    lock = project / "package-lock.json"
    lock.write_bytes(lock.read_bytes() + b"\n")
    hint = project / ".clot/observation"
    other = install("identical plan with new lock bytes", ["nix", "nix-store"])
    if first == other or (project / ".clot/roots" / first.name).resolve(strict=True) != first:
        raise AssertionError("redirected an existing root")
    lock.write_bytes(lock.read_bytes().removesuffix(b"\n"))
    hint.write_bytes(b"v1 1 2")
    if install("obsolete observation", ["nix", "nix-store"]) != first:
        raise AssertionError("observation redirected install")
    first_hint = hint.read_bytes()
    lock.write_bytes(lock.read_bytes() + b"\n")
    if install("changed raw lock", ["nix", "nix-store"]) != other:
        raise AssertionError("stale observation redirected install")
    lock.write_bytes(lock.read_bytes().removesuffix(b"\n"))
    hint.write_bytes(first_hint)
    if install("false hit", ["nix", "nix", "nix-store"]) != first:
        raise AssertionError("incorrect hit")
    transient_edit(folder, args, first, other)
    hint.unlink()
    if install("unobserved", ["nix"]) != first:
        raise AssertionError("missing observation")
    valid_policy = policy.read_bytes()
    policy.write_bytes(valid_policy.replace(b" ", b"\t", 1))
    alternate = install("same length, changed policy bytes", ["nix", "nix-store"])
    if alternate in [first, other]:
        raise AssertionError("ignored policy change")
    policy.write_bytes(valid_policy)
    if install("restored policy", ["nix", "nix-store"]) != first:
        raise AssertionError("policy restoration missed")
    hint.unlink()
    hint.mkdir()
    if install("unwritable hint", ["nix"]) != first or not hint.is_dir():
        raise AssertionError("install depends on hint write")
    hint.rmdir()
    for content in (b"notes", b"v0 0 0", b"v1 01 1", b"v1 1 18446744073709551616", b"\xff", valid_policy):
        hint.write_bytes(content)
        if content == valid_policy:
            args[-1] = hint
        install("foreign observation or policy", ["nix", "nix", "nix-store"] if content == valid_policy else ["nix"])
        assert hint.read_bytes() == content
    args[-1] = policy
    hint.unlink()
    hint.symlink_to("missing")
    install("dangling observation", ["nix", "nix", "nix-store"])
    assert os.readlink(hint) == "missing"
    hint.unlink()
    state = project / ".clot"
    unrelated = [state / name for name in ["candidate-docs", "candidate-0-9", "candidate-1-2-notes",
                                            "candidate-01-2", "candidate-1-18446744073709551616"]]
    stale = [state / name for name in ["candidate", "candidate-1-0", "candidate-12-18446744073709551615"]]
    for link in stale + unrelated:
        link.symlink_to(first)
    install("only managed temporary holds removed", ["nix"])
    assert all(link.resolve(strict=True) == first for link in unrelated)
    assert not any(link.is_symlink() for link in stale)
    prepare(project, "npm", "change")
    changed = install("new pin", ["nix", "nix-store"], "change")
    if changed in [first, other] or install("new pin refresh", ["nix"], "change") != changed:
        raise AssertionError("wrong new generation")
    check_tree(first, "base", env)
    check_tree(other, "base", env)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="incremental-") as tmp:
        verify(Path(tmp))
