import base64
import json
import os
import shutil
import subprocess
import sys
import time

from interruption import paused
from isolated import named_holds
import two_apps as apps


def prune_race(run):
    from live_checks import call
    import zones_reference

    west, east = run.work / "west", run.work / "east"
    zones_reference.generate(west)
    shutil.copytree(west, east)
    args = ["install-many", west / "app", east / "app"]
    jobs = call(run, *args)["installs"]
    assert jobs[0] == jobs[1] and jobs[0]["route"] == "nix"
    for project in args[1:]:
        (project / "node_modules").unlink()
    with paused(run, "batch_guard", "with guard(directory, False):",
                *args, module="group_install.py") as process:
        assert call(run, "prune")["unregistered"] == [jobs[0]["target"]["root"]]
        output, error = process.communicate(b"x", timeout=60)
        # Python traces the with statement again on context exit.
        assert process.returncode == 0 and json.loads(output.removeprefix(b"ready\n"))["installs"] == jobs, (output, error)
    for project in args[1:]:
        assert call(run, "proof", project)["target"] == jobs[0]["target"]
    assert all(i["route"] == "tracked" and not i["changed"] for i in call(run, *args, fast=True)["installs"])

    # One hit, one miss. Let prune remove the hit while the batch changes lock modes.
    for project in args[1:]:
        (project / "node_modules").unlink()
    with (east / "lib/index.js").open("ab") as source:
        source.write(b"\n")
    with paused(run, "batch_guard", "with guard(directory, True) as writer:",
                *args, module="group_install.py") as process:
        assert call(run, "prune")["unregistered"] == [jobs[0]["target"]["root"]]
        output, error = process.communicate(b"x", timeout=60)
        assert process.returncode == 0, error
    changed = json.loads(output.removeprefix(b"ready\n"))["installs"]
    assert changed[0] == jobs[0] and changed[1]["target"] != changed[0]["target"]
    for project, job in zip(args[1:], changed, strict=True):
        assert job["route"] == "nix" and call(run, "proof", project)["target"] == job["target"]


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
os.execv(os.environ["DELAYED_CLIENT"], sys.argv)
"""


def blocked_child(run, command, client):
    marker = run.work / ("latch-" + client)
    tools = run.work / ("delayed-" + client)
    tools.mkdir()
    helper = tools / client
    helper.write_text("#!" + sys.executable + " -ISB\n" + DELAY)
    helper.chmod(0o700)
    env = dict(run.env, LATCH=str(marker), DELAYED_CLIENT=shutil.which(client),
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
            for call in (command, ["prune"], ["proof", command[-1]]):
                denied = subprocess.run([run.cli, *call], env=run.env, capture_output=True, timeout=15)
                assert denied.returncode == 2 and not denied.stdout and b"another writer" in denied.stderr, denied
        finally:
            if marker.is_dir():
                (marker / "go").touch()
            writer.communicate(timeout=30)
    if client == "nix-store":
        assert len(list(run.roots.glob(".candidate-*"))) == 2


FAULT = """
from pathlib import Path
import json, os, subprocess, sys
fault = os.environ["FAULT"]
selector = Path(sys.argv[0]).name == "select"
real = os.environ["SELECTOR" if selector else "NIX"]
args = sys.argv[1:]
action = args[0] if selector else args[args.index("--offline")-1]
if action not in ("compile-many", "build", "path-info"):
    os.execv(real, [real, *args])
payload = json.loads(subprocess.check_output([real, *args]))
if action == "compile-many" and fault == "reorder":
    payload[0], payload[1] = payload[1], payload[0]
if action == "compile-many" and fault == "missing":
    payload.pop()
if action == "compile-many" and fault == "products":
    x, y = payload[:2]
    x["product"], y["product"] = y["product"], x["product"]
if action == "compile-many" and fault == "manifest":
    payload[0]["product"]["zones"][0]["manifest"] = "wrong"
if action == "compile-many" and fault in ("transitive", "policy", "alternative", "instance", "layout"):
    owner = "spare" if fault == "alternative" else "report"
    graph = next(z["packages"] for z in payload[0]["product"]["zones"] if z["id"] == owner)
    if fault == "instance":
        graph["instances"][0]["archive"] = graph["instances"][1]["archive"]
    elif fault == "layout":
        graph["layout"][-1] = graph["layout"][0]
    else:
        drop = "resolve-pkg-maps"
        if fault == "policy":
            drop, = [a["name"] for a in graph["archives"] if a["name"].startswith("@esbuild/")]
        if fault == "alternative":
            drop = graph["archives"][0]["name"]
        location = "node_modules/" + drop
        graph["layout"].remove(location)
        graph["archives"] = [a for a in graph["archives"] if a["name"] != drop]
        graph["instances"] = [i for i in graph["instances"] if i["id"] != location]
        for node in graph["instances"]:
            if location in node["links"]:
                node["links"].remove(location)
if action == "build":
    a, b = payload
    if fault == "repeated":
        payload[1] = a
    elif fault == "drv":
        a["drvPath"], b["drvPath"] = b["drvPath"], a["drvPath"]
    else:
        payload.reverse()
if action == "path-info":
    a, b = [key for key in payload if key.endswith("-clot-zones-tree")]
    if fault == "edge":
        payload[a]["references"].append(b)
    if fault == "extra":
        payload["/unrelated"] = dict(payload[b], deriver="/other.drv")
print(json.dumps(payload))
"""


def invalid_results(run, full, links, fixture):
    tools = run.work / "faults"
    tools.mkdir()
    tool = tools / "nix"
    tool.write_text("#!" + sys.executable + " -ISB\n" + FAULT)
    tool.chmod(0o700)
    selector = run.cli.parents[1] / "share/clot/select"
    actual = selector.resolve(strict=True)
    assert selector.is_symlink() and selector.parent.is_relative_to(run.work)
    original = selector.rename(selector.with_name("original"))
    try:
        os.link(tool, selector)
        for fault, reason in (("reorder", "planner observations"), ("missing", "incomplete planner response"),
                              ("products", "planner changed frozen archive"), ("manifest", "planner changed project binding"),
                              ("transitive", "planner omitted required package"),
                              ("policy", "planner omitted required package"),
                              ("alternative", "planner changed local alternative count"),
                              ("instance", "planner changed package inventory"),
                              ("layout", "planner changed package inventory"),
                              ("repeated", "duplicate derivation output"), ("drv", "derivation output mismatch"),
                              ("edge", "producer outputs differ"), ("extra", "unexpected paths in Nix batch")):
            env = dict(run.env, FAULT=fault, NIX=shutil.which("nix"), SELECTOR=str(actual),
                       PATH=str(tools) + ":" + run.env["PATH"])
            denied = subprocess.run([run.cli, *full], capture_output=True, env=env, timeout=90)
            assert denied.returncode == 2 and not denied.stdout and reason.encode() in denied.stderr, (fault, denied)
            assert not list(run.roots.iterdir()) and not any(os.path.lexists(link) for link in links)
    finally:
        selector.unlink(missing_ok=True)
        original.rename(selector)
    shadow = run.work / "bad-mirror"
    shutil.copytree(fixture / "mirror", shadow)
    name = next(iter(apps.PINS))
    digest = base64.b64decode(apps.PINS[name].split("-")[1], validate=True).hex()
    path = shadow / (digest + ".tgz")
    assert path.is_file() and not path.is_symlink()
    path.write_bytes(b"wrong archive")
    denied = subprocess.run([run.cli, *full[:3], shadow, *full[4:]], capture_output=True, env=run.env, timeout=60)
    assert denied.returncode == 2 and not denied.stdout and b"archive integrity mismatch" in denied.stderr, denied
    assert not list(run.roots.iterdir()) and not any(os.path.lexists(link) for link in links)
    print("Nine planner faults, four Nix faults and a corrupt mirror refused before admission.")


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
    invalid_results(run, full, links, fixture)
    blocked_child(run, full, "nix")
    assert call(["prune"]) == dict(unregistered=[]) and not list(run.roots.iterdir())
    blocked_child(run, full, "nix-store")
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
    fence = 'require(owned(directory, staged) == tree, "staged lease changed")'
    with paused(run, "publish", fence, *auto) as proc:
        stage, = run.roots.glob(".stage-*")
        tree = os.readlink(stage)
        stage.unlink()
        stage.symlink_to(tree)
        out, err = proc.communicate(b"x", timeout=15)
        assert proc.returncode == 2 and not out and b"not an active lease" in err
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
    links[0].unlink()
    with paused(run, "publish", "return True", *tracked) as proc:
        links[0].unlink()
        out, err = proc.communicate(b"x", timeout=15)
        assert proc.returncode == 2 and not out and b"lease changed during group publication" in err
    repaired = call(tracked, fast=True)["installs"]
    assert repaired == [dict(r, changed=i == 0) for i, r in enumerate(finished)]
    assert proof(a, right) == east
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
