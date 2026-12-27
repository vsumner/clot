"""Kill a frozen replacement, then collect only the disposable TypeScript store."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from branch_profile import TRACE
from fixture import ROOT
from interruption import paused
from isolated import Scratch
from live_checks import call, change
from ts_cases import edit, linked, variant
from ts_fixture import (A, BASE_OUTPUT, MEMBERS, MIRROR, PROBE, TOOLS, emitted, expected, identity,
                        invoke, prepare, unmodified, write)


def release(project):
    for name in MEMBERS:
        (project / "packages" / name / "node_modules").unlink()
    (project / "node_modules").unlink()
    (project / ".clot-ci").unlink()


def crossed_inputs(job, west, east, install):
    driver = job.cli.with_name("group_install.py")
    assert driver.resolve(strict=True) == job.work / "driver/bin/group_install.py" and driver.stat().st_nlink == 1
    driver.chmod(0o600)
    line = b'request["interfaces"] = projection(job.graph.product, row, info)'
    decl = b'request["interfaces"]["package-a"]["packages/package-a/dist/lib/hello-world.d.ts"]'
    with change(driver, line, line + b'\n            ' + decl + b' += " "'):
        call(job, *install, reject="compiler inputs differ from bound declarations")
    assert (west / ".clot-ci").samefile(east / ".clot-ci")
    with paused(job, "hold_providers", "yield", *install, module="group_install.py") as proc:
        with change(west / A, b"Hello, World!", b"racing edit!"):
            output, error = proc.communicate(b"x", timeout=60)
            assert proc.returncode == 2 and not output and b"changed before publication" in error, error
    assert (west / ".clot-ci").samefile(east / ".clot-ci")
    assert not list(job.roots.glob(".candidate-*"))
    call(job, "proof", west, "--frozen", reject="admission")
    print("Rejected mismatched compiler inputs and a racing implementation edit before publication.")


def full_replay(job, west, east, mirror, *, phases, verified, changed=False):
    result = subprocess.run([sys.executable, "-ISB", "-c", TRACE, job.cli, "install-many", "--frozen",
                             "--nix", "--mirror", mirror, west, east], env=job.env,
                            capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr[-1200:]
    data = json.loads(result.stdout)
    rows = data["result"]["installs"]
    assert [r["changed"] for r in rows] == [changed, False] and all(r["route"] == "nix" for r in rows)
    for key in ("nix build", "nix path-info", "nix store"):
        assert data["spans"][key]["calls"] == phases
    for key in ("verify", "admit"):
        assert data["spans"][key]["calls"] == verified
    assert data["spans"]["publish"]["calls"] == 2


def exercise(cli, work):
    store = Scratch(work)
    job = store.driver(cli)
    files, archive = prepare()
    assert archive.parent == MIRROR
    mirror = write(work / "mirror", {archive.name: archive.read_bytes()})
    west, east = linked(work, ("west", "east")).values()
    results = {}

    def collect(step, held, gone):
        store.collect(held, gone)
        results[step] = dict(held=len(held), released=len(gone))
        print(f"{step:>18}  {len(held)} held  {len(gone)} released", flush=True)

    def compile_live(folder):
        invoke(folder, [TOOLS / "node", "node_modules/typescript/bin/tsc", "-b", "--force"], job.env)

    def probe(root, wanted):
        assert json.loads(invoke(root, [TOOLS / "node", PROBE, root], job.env)) == wanted

    def verify(project, wanted):
        comparison = call(job, "proof", project, "--live", "--compare-ci")
        frozen = project / ".clot-ci"
        assert comparison["ci"]["artifacts"] == emitted(project) == emitted(frozen)
        probe(project, wanted)
        probe(frozen, wanted)
        return comparison

    for folder in (west, east):
        unmodified(folder, files)
    for mode in ("--live", "--frozen"):
        a, b = call(job, "install-many", mode, "--mirror", mirror, west, east)["installs"]
        assert a["changed"] and b["changed"] and a["target"] == b["target"]
    for folder in (west, east):
        compile_live(folder)
        assert identity(emitted(folder)) == BASE_OUTPUT
    shared = verify(east, expected())
    assert verify(west, expected()) == shared
    backing = set(shared["outputs"].values())
    original = shared["ci"]["outputs"]
    held = backing | set(original.values())
    assert len(backing) == 2 and len(held) == 5
    collect("shared", held, set())
    full_replay(job, west, east, mirror, phases=1, verified=1)
    record, = (p for p in job.roots.glob(".admission-*.json")
               if json.loads(p.read_bytes())["payload"]["target"]["root"] == Path(original["root"]).name)
    saved = record.read_bytes()
    for corrupt in (None, b"invalid receipt", b"[" * 1500 + b"]" * 1500):
        if corrupt:
            record.write_bytes(corrupt)
        else:
            record.unlink()
        full_replay(job, west, east, mirror, phases=2, verified=1)
        assert record.read_bytes() == saved
    wrong = "x" * 32 + "-clot-zones-tree"
    call(job, "install", west, "--frozen", "--nix", "--mirror", mirror, "--expect", wrong,
         reject="selected derivation differs")
    (mirror / archive.name).write_bytes(b"wrong archive")
    call(job, "install", west, "--frozen", "--nix", "--mirror", mirror, reject="archive integrity mismatch")
    (mirror / archive.name).write_bytes(archive.read_bytes())
    assert verify(west, expected()) == verify(east, expected()) == shared
    print("An active replay verified the full closure. Missing and invalid admissions required both phases.")

    (west / "packages/package-a/dist/index.d.ts").unlink()
    call(job, "proof", west, "--live", "--compare-ci", reject="incomplete TypeScript output")
    assert verify(east, expected()) == shared
    _, profile, revised, wanted = variant(files, 2)
    assert profile == "consumer"
    first_edit = edit(west, files, revised)
    compile_live(west)
    call(job, "proof", west, "--frozen", reject="admission")
    assert not call(job, "install", west, "--live", fast=True)["changed"]
    install = ["install", west, "--frozen", "--mirror", mirror]
    with paused(job, "hold_providers", "yield", *install, module="group_install.py"):
        candidate, = job.roots.glob(".candidate-*")
        index = candidate.resolve(strict=True)
        assert json.loads((index / "index.json").read_bytes()) == [{"package-a": original["package-a"]}]
        assert (west / ".clot-ci").samefile(east / ".clot-ci")
        call(job, "prune", reject="another writer")
    collect("killed-provider", held | {str(index)}, set())
    assert call(job, "prune")["unregistered"] == []
    collect("discard-index", held, {str(index)})
    crossed_inputs(job, west, east, install)
    with paused(job, "publish", "staged.replace(link)", *install):
        stage, = job.roots.glob(".stage-*")
        staged = stage.resolve(strict=True)
        assert (staged / "packages/package-a").resolve() == (east / ".clot-ci/packages/package-a").resolve()
        pending = {str(staged), str((staged / ".clot-compile/package-b").resolve(strict=True))}
        assert not pending & held and len(pending) == 2
        assert (west / ".clot-ci").samefile(east / ".clot-ci")
        call(job, *install, reject="another writer")
        call(job, "prune", reject="another writer")
    collect("killed", held | pending, set())
    probe(west / ".clot-ci", expected())
    probe(west, wanted)
    assert verify(east, expected()) == shared
    assert call(job, "prune")["unregistered"] == [staged.name]
    collect("discard-stage", held, pending)

    retry = call(job, *install, "--expect", staged.name)
    assert retry["changed"] and retry["target"]["root"] == staged.name
    (mirror / archive.name).unlink()
    assert not call(job, "install", west, "--frozen", fast=True)["changed"]
    collect("restarted", held | pending, set())
    newest = verify(west, wanted)
    assert newest["outputs"] == shared["outputs"]
    assert set(newest["ci"]["outputs"].values()) == pending | {original["compiler"], original["package-a"]}
    assert verify(east, expected()) == shared

    (mirror / archive.name).write_bytes(archive.read_bytes())
    _, profile, changed, third = variant(files, 3)
    assert profile == "implementation"
    edit(west, revised, changed, parent=first_edit["head"])
    compile_live(west)
    with paused(job, "hold_providers", "yield", *install, module="group_install.py"):
        link, = job.roots.glob(".candidate-*")
        index = link.resolve(strict=True)
        provider, = json.loads((index / "index.json").read_bytes())
        interim = {str(index), provider["package-a"]}
        assert not interim & (held | pending) and len(interim) == 2
        assert (west / ".clot-ci").resolve(strict=True) == staged
    collect("new-provider", held | pending | interim, set())
    probe(west / ".clot-ci", wanted)
    assert call(job, "prune")["unregistered"] == []
    collect("discard-provider", held | pending, interim)
    full_replay(job, west, east, mirror, phases=2, verified=2, changed=True)
    rebound = verify(west, third)
    paths = rebound["ci"]["outputs"]
    assert paths["compile:package-b"] == original["compile:package-b"]
    assert paths["package-a"] == provider["package-a"] and paths["root"] != original["root"]
    remaining = backing | set(paths.values())
    assert len(remaining) == 5 and len(remaining - held) == 2
    assert call(job, "prune")["unregistered"] == [staged.name]
    collect("rebound", held | remaining, pending)
    full_replay(job, west, east, mirror, phases=1, verified=2)
    assert verify(west, third) == rebound and verify(east, expected()) == shared
    release(east)
    assert call(job, "prune")["unregistered"] == [Path(original["root"]).name]
    collect("release-east", remaining, held - remaining)
    assert verify(west, third) == rebound
    release(west)
    assert len(call(job, "prune")["unregistered"]) == 2
    collect("release-west", set(), remaining)
    assert not list(job.roots.iterdir())
    return results


def restore_proofs(cli, work):
    store = Scratch(work, keep=False)
    job = store.driver(cli)
    files, _ = prepare()
    west, east = linked(work, ("west", "east")).values()
    _, profile, edited, probe = variant(files, 3)
    assert profile == "implementation"
    edit(west, files, edited)
    batch = ("install-many", "--frozen", "--nix", "--mirror", MIRROR, west, east)
    initial = call(job, *batch)["installs"]
    projects = (west, east)
    proofs = [call(job, "proof", p, "--frozen") for p in projects]
    assert proofs[0]["outputs"]["compile:package-b"] == proofs[1]["outputs"]["compile:package-b"]
    held = {value for proof in proofs for value in proof["outputs"].values()}
    assert len(held) == 6
    links = [p / ".clot-ci" for p in projects]
    saved = {p: p.lstat() for p in [*links, *map(Path, held)]}
    recipes = [work / "store" / row["target"]["drv"] for row in initial]
    assert all(p.is_file() for p in recipes)
    store.collect(held, set())
    assert not any(p.exists() for p in recipes)
    for project, want in zip(projects, (probe, expected()), strict=True):
        assert json.loads(invoke(work, [TOOLS / "node", PROBE, project / ".clot-ci"], job.env)) == want
        assert not call(job, "install", project, "--frozen", fast=True)["changed"]
        call(job, "proof", project, "--frozen", reject="run a full install")
    restored = call(job, *batch)["installs"]
    assert all(p.is_file() for p in recipes)
    for folder, before, after, proof in zip(projects, initial, restored, proofs, strict=True):
        assert not after["changed"] and after["target"] == before["target"]
        assert call(job, "proof", folder, "--frozen") == proof
    assert all(os.path.samestat(stamp, p.lstat()) for p, stamp in saved.items())
    for link in links:
        link.unlink()
    assert len(call(job, "prune")["unregistered"]) == 2
    store.collect(set(), held)
    print("Restored both proofs after collection. Both leases and all six outputs kept their inodes.")


def run(cli):
    with TemporaryDirectory(prefix="zone-gc-", dir=ROOT) as temp:
        result = exercise(cli, Path(temp))
    with TemporaryDirectory(prefix="zone-gc-", dir=ROOT) as temp:
        restore_proofs(cli, Path(temp))
    return result


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    if len(sys.argv) != 2:
        raise SystemExit("expected a packaged Clot CLI")
    run(Path(sys.argv[1]).resolve(strict=True))
