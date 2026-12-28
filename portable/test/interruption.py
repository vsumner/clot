"""Stop a writer at observable publication boundaries in a disposable checkout."""
from contextlib import contextmanager
import os
from pathlib import Path
import select
import subprocess
import sys

from harness import POLICY, experiment
from reference import observe

TRACE = r"""
import runpy, sys
from pathlib import Path
op, stop, module, tool = sys.argv[1:5]
source = Path(tool).resolve().with_name(module)
lines = source.read_text().splitlines()
matches = {i for i, s in enumerate(lines, 1) if s.strip() == stop}
assert matches and (module != "host.py" or len(matches) == 1)
def trace(frame, kind, value):
    if (kind == "line" and frame.f_code.co_filename == str(source)
            and frame.f_code.co_name == op and frame.f_lineno in matches):
        print("ready", flush=True)
        sys.stdin.read(1)
    return trace
sys.argv = sys.argv[4:]
sys.settrace(trace)
runpy.run_path(tool, run_name="__main__")
"""


@contextmanager
def paused(run, function, statement, *args, module="host.py"):
    command = [sys.executable, "-ISB", "-c", TRACE, function, statement, module, run.cli, *args]
    with subprocess.Popen(command, env=run.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as p:
        try:
            assert select.select([p.stdout], [], [], 90)[0], "writer did not reach publication fence"
            if p.stdout.readline() != b"ready\n":
                raise AssertionError(p.stderr.read().decode())
            yield p
        finally:
            if p.poll() is None:
                p.kill()
                assert p.wait(timeout=10) < 0


def interruption(run):
    base = run.checkout("stable")
    first = run.local(base)["target"]
    other = run.checkout("new")
    upstream = other / "package-lock.json"
    original = upstream.read_bytes()
    upstream.write_bytes(original + b"\n")
    second = run.local(other)["target"]
    assert second["plan_sha256"] == first["plan_sha256"] and first["root"] != second["root"]
    old = run.proof(base, "--local")["closure"]
    new = run.proof(other, "--local")["closure"]
    assert [r for r in old if "-clot-pkg-" in r["path"]] == [r for r in new if "-clot-pkg-" in r["path"]]
    nar = lambda records: next(r["narHash"] for r in records if r["path"].endswith("-clot-portable-tree"))
    assert nar(old) == nar(new)
    print("newline-only edit", first["root"], second["root"], "matching NAR", nar(old))
    target = run.checkout("writer")
    run.activate(target, "--local")
    installed = target / "node_modules"
    sibling = base / "node_modules"
    frozen = target / "package-lock.json"
    frozen.write_bytes(upstream.read_bytes())
    update = ("activate", target, POLICY, "--local")
    assert os.path.samestat(sibling.lstat(), installed.lstat())

    with paused(run, "publish", "staged.replace(link)", *update):
        assert os.path.samestat(sibling.lstat(), installed.lstat())
        assert (run.roots / second["root"]).lstat().st_nlink == 3
        run.activate(target, "--local", reject="another writer")
        run.call("prune", reject="another writer")
        assert not run.activate(base, "--local")["changed"]
    assert run.call("prune")["unregistered"] == []
    assert os.path.samestat(sibling.lstat(), installed.lstat())
    assert not list(run.roots.glob(".stage-*"))

    with paused(run, "publish", "return True", *update):
        assert installed.resolve().name == second["root"]
    assert run.proof(target, "--local")["target"] == second
    assert run.proof(base, "--local")["target"] == first
    assert observe(run.fixture, run.work, base)["javascript"].startswith("const answer")
    frozen.write_bytes(original)
    with paused(run, "publish", "require(owned(directory, staged) == tree and owned(directory, link) == old, \"lease changed\")",
                *update) as p:
        frozen.write_bytes(upstream.read_bytes())
        stdout, stderr = p.communicate(b"x", timeout=10)
        assert p.returncode == 2 and not stdout and b"frozen inputs changed" in stderr
    assert installed.resolve().name == second["root"]
    frozen.write_bytes(original)
    assert run.activate(target, "--local")["target"] == first
    (other / "node_modules").unlink()
    assert run.call("prune")["unregistered"] == [second["root"]]
    assert run.proof(target, "--local")["target"] == first
    assert run.proof(base, "--local")["target"] == first
    return first


def registration(run, row):
    tree = Path("/nix/store") / row["root"]
    orphan = run.roots / row["root"]
    orphan.symlink_to(tree)
    check = run.checkout("recovered")
    assert run.local(check)["target"] == row
    link = check / "node_modules"
    assert os.path.samestat(orphan.lstat(), link.lstat())
    copied = run.checkout("copy")
    (copied / "node_modules").symlink_to(tree)
    run.activate(copied, "--local", reject="copy")
    assert run.call("prune")["unregistered"] == []
    check = check.rename(run.work / "moved")
    assert run.proof(check, "--local")["target"] == row
    (check / "node_modules").unlink()
    loose = run.roots / (".record-" + "a" * 24)
    loose.write_text("interrupted writer")
    assert run.call("prune")["unregistered"] == [row["root"]]
    assert list(run.roots.iterdir()) == []
    run.activate(check, "--local", reject="no matching local admission")


def run_all(cli, fixture):
    with experiment(cli, fixture) as run:
        row = interruption(run)
    with experiment(cli, fixture) as run:
        registration(run, row)
    print("interruption before/after publication, competing writer, stale edit, sibling, repair, copied and moved links passed")


if __name__ == "__main__":
    run_all(*map(Path, sys.argv[1:]))
