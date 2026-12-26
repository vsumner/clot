"""Kill a frozen replacement, then collect only the disposable TypeScript store."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from fixture import ROOT
from interruption import paused
from isolated import Scratch
from live_checks import call
from ts_cases import edit, linked, variant
from ts_fixture import (BASE_OUTPUT, MEMBERS, MIRROR, PROBE, TOOLS, emitted, expected, identity,
                        invoke, prepare, unmodified, write)


def release(project):
    for name in MEMBERS:
        (project / "packages" / name / "node_modules").unlink()
    (project / "node_modules").unlink()
    (project / ".clot-ci").unlink()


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

    (west / "packages/package-a/dist/index.d.ts").unlink()
    call(job, "proof", west, "--live", "--compare-ci", reject="incomplete TypeScript output")
    assert verify(east, expected()) == shared
    _, profile, revised, wanted = variant(files, 2)
    assert profile == "consumer"
    edit(west, files, revised)
    compile_live(west)
    call(job, "proof", west, "--frozen", reject="admission")
    assert not call(job, "install", west, "--live", fast=True)["changed"]
    install = ["install", west, "--frozen", "--mirror", mirror]
    with paused(job, "publish", "staged.replace(link)", *install):
        stage, = job.roots.glob(".stage-*")
        staged = stage.resolve(strict=True)
        assert (staged / "packages/package-a").resolve() == (east / ".clot-ci/packages/package-a").resolve()
        pending = {str(staged), str((staged / "packages/package-b").resolve(strict=True).parents[1])}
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

    release(west)
    assert call(job, "prune")["unregistered"] == [staged.name]
    collect("release-west", held, pending)
    assert verify(east, expected()) == shared
    release(east)
    assert len(call(job, "prune")["unregistered"]) == 2
    collect("release-east", set(), held)
    assert not list(job.roots.iterdir())
    return results


def run(cli):
    with TemporaryDirectory(prefix="zone-gc-", dir=ROOT) as temp:
        return exercise(cli, Path(temp))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    if len(sys.argv) != 2:
        raise SystemExit("expected a packaged Clot CLI")
    run(Path(sys.argv[1]).resolve(strict=True))
