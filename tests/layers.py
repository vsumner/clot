import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from bench import linked_worktree, measure
from install import DENY
from plans import invoke
from proof import CLI, inspect
from recovery import command as install
from reference import FIXTURES, ISOLATED, LOCKS, PORT, ROOT, archive, check_tree, command, encode, environment, registry, registry_data, run

FRONT = [f"clot-entry-{i:02d}" for i in range(12)]
LOCAL = ["/usr/bin/sandbox-exec", "-p",
         f'(version 1)(allow default)(deny network-outbound)(allow network-outbound (remote ip "localhost:{PORT}"))']


def fixture(folder, changed=False, stamp=0, binary=CLI, *, limit=False, pack=archive):
    if changed and limit:
        raise ValueError("no changed fixture at the limit")
    front = [f"clot-entry-{i:02d}" for i in range(123)] if limit else FRONT

    def extend(add):
        if changed:
            add("clot-leaf", "2.0.0", "'2.0.0-changed'")
        add("clot-common", "1.0.0", "require('clot-a')", dependencies={"clot-a": "1.0.0"})
        for index, name in enumerate(front):
            branch = "clot-b" if index % 2 else "clot-a"
            add(name, "1.0.0", f"require('clot-common') + '+' + require('{branch}')",
                dependencies={"clot-common": "1.0.0", branch: "1.0.0"})

    files = registry_data(stamp, extend, pack=pack)
    mirror = folder / "archives"
    mirror.mkdir(parents=True)
    for path, data in files.items():
        if path.endswith(".tgz"):
            (mirror / Path(path).name).write_bytes(data)
    manifest = encode(dict(name="clot-layers", version="1.0.0", private=True,
                           dependencies=dict.fromkeys(front, "1.0.0")))
    (folder / "package.json").write_bytes(manifest)
    env = environment(folder / "home")
    case = "layers-limit" if limit else "layers-change" if changed else "layers"
    with registry(files):
        for adapter, lock in LOCKS.items():
            work = folder / "generate" / adapter
            work.mkdir(parents=True)
            (work / "package.json").write_bytes(manifest)
            run([*LOCAL, *command(adapter, False)], work, env)
            assert manifest == (work / "package.json").read_bytes()
            check_tree(work, case, env)
            shutil.copyfile(work / lock, folder / lock)
    for adapter, lock in LOCKS.items():
        work = folder / "offline" / adapter
        work.mkdir(parents=True)
        for name in ["package.json", lock]:
            shutil.copyfile(folder / name, work / name)
        run([*DENY, *command(adapter, True)], work, env)
        assert manifest == (work / "package.json").read_bytes()
        assert (folder / lock).read_bytes() == (work / lock).read_bytes()
        assert check_tree(work, case, env) == check_tree(folder / "generate" / adapter, case, env)
        plan = invoke(binary, adapter, folder)
        if plan.returncode:
            raise AssertionError((adapter, plan.stderr))
        (folder / (adapter + ".plan.json")).write_bytes(plan.stdout)
        graph = json.loads(plan.stdout)
        assert len(graph["archives"]) == len(graph["instances"]) == len(front) + 5
        assert len(graph["roots"]) == len(front)
        assert sum(len(i["links"]) for i in graph["instances"]) == 2 * len(front) + 3
        digest = hashlib.sha256(plan.stdout).hexdigest()
        if stamp == 0:
            assert digest == json.loads((FIXTURES / "layers.json").read_bytes())[case][adapter]
        print(case, adapter, "offline native loads, plan SHA-256", digest)
    return mirror


def inputs(project, case, adapter):
    project.mkdir(parents=True, exist_ok=True)
    files = ["package.json", LOCKS[adapter], adapter + ".plan.json"]
    for name in files:
        shutil.copyfile(case / name, project / name)
    return files


def observe(project, adapter, mirror, scenario, files, builds):
    frozen = [(project / f).read_bytes() for f in files]
    result = measure(install(CLI, project, adapter, mirror), project, os.environ)
    assert result["builds"] == builds, (result, builds)
    assert frozen == [(project / f).read_bytes() for f in files]
    check_tree(project, scenario, os.environ)
    receipt = json.loads(inspect(project))
    assert receipt["root"] == (project / "node_modules").resolve(strict=True).parent.name
    assert len(receipt["instances"]) == 17 and all(row["entry"] == "index.js" for row in receipt["instances"])
    return receipt


def verify(folder):
    previous = {}
    mirrors = []
    for changed in [False, True]:
        scenario = "layers-change" if changed else "layers"
        case = folder / scenario
        mirror = fixture(case, changed)
        mirrors.append({p.name: p.read_bytes() for p in mirror.iterdir()})
        outputs = {}
        for order, adapter in enumerate(LOCKS):
            project = folder / "work" / adapter
            files = inputs(project, case, adapter)
            builds = (9 if changed else 18) if not order else 1
            current = observe(project, adapter, mirror, scenario, files, builds)
            assert observe(project, adapter, mirror, scenario, files, 0) == current
            physical = {(i["name"], i["version"]): i["path"] for i in current["instances"]}
            assert len(physical) == 17
            if order:
                assert physical == outputs
            outputs = physical
            if changed:
                old = previous[adapter]
                diff = json.loads(inspect(project, "diff", old["root"]))
                assert not diff["added"] and not diff["removed"] and not diff["bindings"]
                assert len(diff["reused_paths"]) == len(diff["reused"]) == 9
                rows = {row["id"]: row for row in current["instances"]}
                replaced = {(rows[i["id"]]["name"], rows[i["id"]]["version"]) for i in diff["replaced"]}
                expected = {("clot-leaf", "2.0.0"), ("clot-b", "1.0.0")}
                expected.update((name, "1.0.0") for name in FRONT[1::2])
                assert replaced == expected
                assert sum(i["archive_changed"] for i in diff["replaced"]) == 1
                assert sum(i["targets_changed"] for i in diff["replaced"]) == 7
                assert all(i["bytes_changed"] for i in diff["replaced"])
                other = folder / "linked" / adapter
                linked_worktree(project, other, files, os.environ)
                assert observe(other, adapter, mirror, scenario, files, 0) == current
                check_tree(project / ".clot/roots" / old["root"], "layers", os.environ)
            previous[adapter] = current
            print(scenario, adapter, "new builds", builds, "warm 0", "linked 0, 9 packages reused" if changed else "")
    assert {name for name in mirrors[0] if mirrors[0][name] != mirrors[1][name]} == {"clot-leaf-2.0.0.tgz"}


if __name__ == "__main__":
    if not __debug__ or not ISOLATED:
        raise RuntimeError("requires a fresh disposable store, run ./check --isolated without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="layers-") as scratch:
        verify(Path(scratch))
