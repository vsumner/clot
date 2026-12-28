"""Exercise runtime reads, rejected replacements and proof recovery through the packaged CLI."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from depth_cases import Batch, D, U, edit
from depth_native import Native, build
from depth_oracle import execute, observation, redirects
from depth_paths import paths
from depth_readers import check_dist_link, replace_during_read
from fixture import ROOT
from interruption import paused
from isolated import Scratch
from live_checks import call, change
from ts_checks import compare
from ts_fixture import MIRROR, TOOLS, emitted, invoke, write
from zones import Experiment

MANIFEST_PROBE = """
const assert = require('node:assert/strict');
const path = require('node:path');
const [dir, expected] = process.argv.slice(1);
for (const pkg of ['utils', 'core', 'dom']) {
  const api = require(path.resolve(dir, 'packages', pkg));
  assert.equal(api.workspaceName(), expected);
}
assert.equal(require(path.resolve(dir, 'packages/dom')).fromLeaf(), expected);
"""


def install(job, root, mode="--frozen", **kwargs):
    return call(job, "install", root, mode, "--nix", "--mirror", MIRROR, **kwargs)


def manifest_cases(tools, work):
    batch = Batch("mixed", 4)
    native = Native(work, batch.base, batch.archives)
    pair = []
    for i in (4, 8):
        _, changed, _ = edit(batch.base, "types", i)
        folder = write(work / f"edit-{i:03}", changed)
        native.install(folder, changed)
        build(folder, native.env)
        pair.append(folder)
    redirects(work, native.env, *pair)
    print("TypeScript 5.6.3 saw distinct Strategy literals separately and the first one twice together.")
    files = dict(batch.base)
    for key in (U, "packages/core/src/index.ts", D):
        files[key] += b'\nexport function workspaceName(): string { return require("../../../package.json").name; }\n'
    files["packages/core/src/index.ts"] += b'export {workspaceName as fromLeaf} from "@floating-ui/utils";\n'
    files[D] += b'export {fromLeaf} from "@floating-ui/core";\n'
    seed = write(work / "seed", files)
    probe = Path(__file__).with_name("depth_mutations.py")
    for cli in tools.values():
        invoke(work, [sys.executable, "-ISB", probe, cli, seed], native.env)
    jobs, before = {}, {}
    for name in ("@floating-ui/monorepo", "@floating-ui/changed"):
        files["package.json"] = batch.base["package.json"].replace(b"@floating-ui/monorepo", name.encode())
        source = write(work / name.split("/")[1], files)
        native.install(source, files)
        build(source, native.env)
        expected = emitted(source, batch.members)
        invoke(work, [TOOLS / "node", "-e", MANIFEST_PROBE, source, name], native.env)
        for arm, cli in tools.items():
            project = work / arm
            first = not project.exists()
            if first:
                project.mkdir()
                write(project / "app", files)
            else:
                (project / "app/package.json").write_bytes(files["package.json"])
            root = project / "app"
            job = Experiment(cli, project) if first else jobs[arm]
            if first:
                jobs[arm] = job
            install(job, root, "--live")
            build(root, job.env)
            target = install(job, root)["target"]
            ci = compare(job, root)["ci"]
            assert ci["artifacts"] == expected
            for folder in (root, root / ".clot-ci"):
                invoke(work, [TOOLS / "node", "-e", MANIFEST_PROBE, folder, name], native.env)
            if first:
                before[arm] = ci["outputs"]
            else:
                for k, v in ci["outputs"].items():
                    assert (v == before[arm][k]) == k.startswith(("compiler", "compile:"))
            for old, new in ((b"link:../core", b"link:../utils"), (b"5.26.5", b"5.26.6"), (b"sha512-Vac8", b"sha512-Xac8")):
                with change(root / "pnpm-lock.yaml", old, new):
                    call(job, "plan", root, "--frozen", fast=True, reject="refused")
            assert call(job, "proof", root, "--frozen")["target"] == target
    print("Eight planner mutations rejected per CLI. All three packages read both workspace names in pnpm, live and frozen.")


def fourth_level(tools, work):
    batch = Batch("mixed", 4, uneven=True)
    native = Native(work, batch.base, batch.archives)
    base = dict(batch.base)
    reader = "packages/light/src/index.ts"
    base[reader] += b'\nexport const allowed: Record<Strategy, number> = {absolute: 1, fixed: 2};\n'
    _, changed, _ = edit(base, "types", 7)
    reference = write(work / "reference", base)
    native.install(reference, base, batch.edges)
    build(reference, native.env)
    (reference / U).write_bytes(changed[U])
    build(reference, native.env, failure="TS2741")
    for arm, tool in tools.items():
        project = work / arm
        project.mkdir()
        job = Experiment(tool, project)
        root = write(project / "app", base)
        target = install(job, root)["target"]
        lease = root / ".clot-ci"
        saved = lease.lstat()
        (root / U).write_bytes(changed[U])
        install(job, root, reject="TS2741")
        assert os.path.samestat(saved, lease.lstat()) and not list(job.roots.glob(".candidate-*"))
        execute(work, native.env, [observation(lease, {}, uneven=True)])
        (root / U).write_bytes(base[U])
        assert call(job, "proof", root, "--frozen")["target"] == target
    print("All three builds rejected the fourth-level type break with TS2741. Both frozen leases survived.")


def collection(cli, work):
    batch = Batch("mixed", 2, uneven=True)
    store = Scratch(work)
    job = store.driver(cli)
    projects, _ = batch.link(work)
    west, east = projects.values()
    call(job, "install-many", "--frozen", "--mirror", MIRROR, west, east)
    lease, other = west / ".clot-ci", east / ".clot-ci"
    old = call(job, "proof", east, "--frozen")
    check_dist_link(work, lease.resolve(strict=True), job.env)
    held = set(old["outputs"].values())
    assert len(held) == 9 and lease.samefile(other)
    _, changed, probe = edit(batch.base, "types", 19)
    (west / U).write_bytes(changed[U])
    args = ("install", west, "--frozen", "--mirror", MIRROR)
    with paused(job, "hold_providers", "yield", *args, module="group_install.py"):
        links = list(job.roots.glob(".candidate-*"))
        assert len(links) == 3 and lease.samefile(other)
        indexes = {str(p.resolve(strict=True)) for p in links}
        staged = {v for p in links for row in json.loads((p / "index.json").read_bytes()) for v in row.values()}
        assert len(staged) == 3 and staged.isdisjoint(held)
        call(job, *args, reject="another writer")
    store.collect(held | indexes | staged, set())
    assert call(job, "proof", east, "--frozen") == old and lease.samefile(other)
    assert call(job, "prune")["unregistered"] == []
    store.collect(held, indexes | staged)
    driver = job.cli.with_name("group_install.py")
    assert driver.resolve(strict=True) == work / "driver/bin/group_install.py" and driver.stat().st_nlink == 1
    driver.chmod(0o600)
    step = b"known.update(projection(graph, row, info, known))"
    fault = b'\n                if "core" in row: known["core"]["packages/core/dist/types.d.ts"] += " "'
    with change(driver, step, step + fault):
        call(job, *args, reject="compiler inputs differ from bound declarations")
    assert lease.samefile(other) and not list(job.roots.glob(".candidate-*"))
    with paused(job, "publish", "staged.replace(link)", *args):
        pending, = job.roots.glob(".stage-*")
        candidate = pending.resolve(strict=True)
        new = set(paths(candidate, batch, True).values())
        assert lease.samefile(other) and len(new - held) == 6
        call(job, "prune", reject="another writer")
    store.collect(held | new, set())
    assert lease.samefile(other)
    assert call(job, "prune")["unregistered"] == [candidate.name]
    store.collect(held, new - held)
    restored = call(job, *args, "--expect", candidate.name)
    assert restored["changed"] and call(job, "proof", west, "--frozen")["target"] == restored["target"]
    assert set(call(job, "proof", west, "--frozen")["outputs"].values()) == new
    store.collect(held | new, set())
    execute(work, job.env, [observation(lease, probe, uneven=True), observation(other, {}, uneven=True)])

    def restore_base():
        (west / U).write_bytes(batch.base[U])
        result = call(job, "install", west, "--frozen", "--expect", old["target"]["root"], fast=True)
        assert result["route"] == "tracked"
        assert result["changed"] and result["target"] == old["target"] and lease.samefile(other)
        assert call(job, "proof", west, "--frozen") == old

    replace_during_read(store, job, lease, held, new, restore_base)
    lease.unlink()
    assert call(job, "proof", east, "--frozen") == old
    execute(work, job.env, [observation(other, {}, uneven=True)])
    other.unlink()
    assert call(job, "prune")["unregistered"] == [old["target"]["root"]]
    store.collect(set(), held)
    print("Private store recovered after two kills. Rejected a crossed intermediate. Released six private then nine remaining paths.")


def receipt_collision(work):
    from depth_study import publish

    report = work / "receipt.json"
    publish(report, {"winner": 1}, protected=True)
    first = report.stat()
    try:
        publish(report, {"winner": 2}, protected=True)
    except FileExistsError:
        assert os.path.samestat(first, report.stat()) and json.loads(report.read_bytes()) == {"winner": 1}
    else:
        raise AssertionError("replaced a protected measurement")
    publish(report, {"winner": 3}, protected=False)
    assert json.loads(report.read_bytes()) == {"winner": 3}


def check(tools, work):
    receipt_collision(work)
    for kind, fn in (("manifest", manifest_cases), ("negative", fourth_level)):
        folder = work / kind
        folder.mkdir()
        fn(tools, folder)
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-depth-", suffix=".noindex") as temp:
        collection(tools["layered"], Path(temp))
