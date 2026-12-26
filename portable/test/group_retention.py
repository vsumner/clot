import json
import os
import shutil
import subprocess
import sys
import time

from interruption import paused
from isolated import named_holds
import two_apps as apps


DELAY = """
import os, sys, time
from pathlib import Path
flag = Path(os.environ["LATCH"])
try:
    flag.mkdir()
except FileExistsError:
    pass
else:
    (flag / "ready").touch()
    deadline = time.monotonic() + 25
    while not (flag / "go").exists():
        if time.monotonic() > deadline:
            raise SystemExit("registration timed out")
        time.sleep(.01)
os.execv(os.environ["REAL_REGISTER"], sys.argv)
"""


def blocked_child(run, command):
    marker = run.work / "latch"
    tools = run.work / "delayed"
    tools.mkdir()
    helper = tools / "nix-store"
    helper.write_text("#!" + sys.executable + " -ISB\n" + DELAY)
    helper.chmod(0o700)
    env = dict(run.env, LATCH=str(marker), REAL_REGISTER=shutil.which("nix-store"),
               PATH=str(tools) + ":" + run.env["PATH"])
    with subprocess.Popen([run.cli, *command], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as writer:
        try:
            deadline = time.monotonic() + 60
            while not (marker / "ready").is_file():
                if writer.poll() is not None:
                    raise AssertionError(writer.communicate())
                assert time.monotonic() < deadline
                time.sleep(.01)
            writer.kill()
            assert writer.wait(timeout=10) < 0
            for call in (command, ["prune"]):
                denied = subprocess.run([run.cli, *call], env=run.env, capture_output=True, timeout=15)
                assert denied.returncode == 2 and not denied.stdout and b"another writer" in denied.stderr, denied
        finally:
            if marker.is_dir():
                (marker / "go").touch()
            writer.communicate(timeout=30)
    assert len(list(run.roots.glob(".candidate-*"))) == 2


def check(run, store, repo, fixture, locks, count):
    versions = list(apps.PINS)
    left, right = (versions[0], apps.BASE), (apps.BASE, versions[1])
    both = (versions[0], versions[1])
    a, b, c = (repo.create(run.work / n) for n in ("west", "east", "copy"))
    links = [folder / "app/node_modules" for folder in (a, b, c)]
    for folder, pair in zip((a, b, c), (left, right, left), strict=True):
        apps.apply(folder, locks, pair)
    full = ["install-many", "--nix", "--mirror", fixture / "mirror", *(link.parent for link in links)]
    auto = [full[0], *full[2:]]
    tracked = [full[0], *full[4:]]

    def call(command, reject=None, fast=False):
        env = dict(run.env, PATH="/no-nix") if fast else run.env
        p = subprocess.run([run.cli, *command], env=env, capture_output=True, timeout=100)
        if reject:
            assert p.returncode == 2 and not p.stdout and reject.encode() in p.stderr, (command, p)
            return
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)

    def proof(project, pair):
        record = run.call(project, "proof")
        assert len(record["paths"]) == count
        apps.observe(fixture, project, locks, pair)
        return record

    call([*auto, a / "app"], "separate worktrees")
    call([*auto, *([c / "app"] * 98)], "usage")
    blocked_child(run, full)
    assert not any(os.path.lexists(p) for p in links)
    started = call(full)["installs"]
    assert len(started) == 3 and all(r["changed"] and r["route"] == "nix" for r in started)
    assert started[0] == started[2] != started[1]
    assert call(["prune"]) == dict(unregistered=[]) and not list(run.roots.glob(".candidate-*"))
    assert os.path.samestat(links[0].lstat(), links[2].lstat())
    west = proof(a, left)
    assert proof(c, left) == west
    east = proof(b, right)
    for operation in (full, tracked):
        assert call(operation, fast=operation == tracked)["installs"] == [
            dict(r, changed=False, route="nix" if operation == full else "tracked") for r in started]
    original = [p.lstat() for p in links]
    apps.apply(a, locks, right)
    apps.apply(b, locks, both)
    call(tracked, "first realization requires", fast=True)
    marker = c / "report/clot.lock"
    marker.write_text("{}")
    call(auto, "unsupported zone companion")
    marker.unlink()
    assert all(os.path.samestat(old, p.lstat()) for old, p in zip(original, links, strict=True))
    with paused(run, "publish", "return True", *auto):
        assert os.path.samestat(links[0].lstat(), links[1].lstat())
        run.call(c, "install", reject="another writer")
        call(["prune"], "another writer")
    assert proof(a, right) == east and proof(c, left) == west
    apps.observe(fixture, b, locks, right)
    run.call(b, "proof", reject="project does not hold")
    before = [p.lstat() for p in links]
    assert len(list(run.roots.glob("*clot-zones-tree"))) == 3
    live = set()
    for anchor in run.roots.glob("*clot-zones-tree"):
        live.update(store.command("nix-store", "--query", "--requisites", anchor.resolve()).splitlines())
    assert len(live) == count + 10
    named_holds(store, run.roots, live, set(), count)
    store.collect(live, set())
    with paused(run, "publish", "return True", *tracked) as proc:
        marker.write_text("{}")
        out, err = proc.communicate(b"x", timeout=10)
        assert proc.returncode == 2 and not out and b"changed before publication" in err
        marker.unlink()
    finished = call(tracked, fast=True)["installs"]
    assert all(not r["changed"] and r["route"] == "tracked" for r in finished)
    assert [os.path.samestat(old, p.lstat()) for old, p in zip(before, links, strict=True)] == [True, False, True]
    combined = proof(b, both)
    assert [r["target"] for r in finished] == [east["target"], combined["target"], west["target"]]
    checkpoints = [len(live)]
    for i, survivors in ((2, (east, combined)), (1, (east,)), (0, ())):
        links[i].unlink()
        assert call(["prune"]) == dict(unregistered=[finished[i]["target"]["root"]])
        kept = {p["path"] for r in survivors for p in r["paths"]}
        named_holds(store, run.roots, kept, live - kept, count)
        store.collect(kept, live - kept)
        if survivors:
            assert proof(a, right) == east
        if len(survivors) == 2:
            assert proof(b, both) == combined
        live = kept
        checkpoints.append(len(live))
    assert checkpoints == [count + 10, count + 5, count, 0] and not list(run.roots.iterdir())
    print("Mixed batch kept both prior leases through interruption. Late child and edit refused.", checkpoints)
    return checkpoints
