"""Run public and synthetic checks against the packaged tools under the pinned interpreter."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import admission
import batch
import cohort
import differential
from fixture import FILES, HERE, ROOT, host, prepare
from harness import POLICY, experiment
from interruption import run_all
from linked import Linked
import matrix
import negatives
import peer_context
import preflight
from qualify import qualify
import reference as npm
import retention
from zones import checks, Experiment
import zones_reference

LAB = ROOT / ".lab/portable"
TOOLS = LAB / "check-tools"
CLI = (TOOLS / "clot/bin/clot").resolve(strict=True)
ZONES = (TOOLS / "zones/bin/clot-zones").resolve(strict=True)
FIXTURE = LAB / "fixture"


def blood():
    with TemporaryDirectory(prefix="clot-blood-", dir="/tmp") as cache, TemporaryDirectory() as temp:
        env = dict(os.environ, BLOOD_CACHE_DIR=cache)
        work = Path(temp)
        import boundary

        boundary.stage(work)
        for args in (["--version"], ["load", "--stage-only", "."], ["check", "src"], ["lint", "src"],
                     ["test", "--engine", "vm", "src"], ["test", "--engine", "vm", "--seeds", "0:128", "src"]):
            subprocess.run(["blood", *args], cwd=work, env=env, check=True, timeout=180)
        subprocess.run([sys.executable, "-B", HERE / "test/boundary.py"], env=env, check=True, timeout=180)


def public(other):
    prepare(FIXTURE)
    blood()
    with TemporaryDirectory() as temp:
        differential.run(CLI, FIXTURE, POLICY, Path(temp))
        preflight.preflight(CLI, ZONES, FIXTURE, Path(temp))
    with experiment(CLI, FIXTURE) as run:
        verified = qualify(run, other.read_bytes() if other else None)
    native = verified["npm"]
    target = verified["proof"]["target"]
    with experiment(CLI, FIXTURE) as run:
        negatives.tests(run, verified["lock"].encode())
    admission.check(CLI, ZONES, FIXTURE)
    run_all(CLI, FIXTURE)
    with experiment(CLI, FIXTURE) as run:
        batch.check(run)
    (LAB / ("compiled-" + host() + ".lock")).write_text(verified["local"])
    total = sum(p[0] for p in native["packages"].values())
    print(f'{host()} matched scripts-off npm on {len(native["packages"])} packages, {total} files, '
          f'{len(native["edges"])} resolutions, four executables and the TypeScript transform.')
    print(f'Four checkouts held one Nix root, with and without a companion. {target["root"]}')
    if other:
        print(f'Both merge orders and native target addition produced the same {len(verified["lock"])} bytes.')
    print(f'Experimental single-target record under .lab/portable/compiled-{host()}.lock')


def zones():
    with TemporaryDirectory() as tmp:
        result = peer_context.check(ZONES, Path(tmp).resolve())
        print("Four npm peer cases passed in both module load orders. Five bound readers used one verified source.")
        print("Each binding edit changed 4/7 outputs, preserving the other provider, reader and producer.")
        print("Four builtin collisions refused. 20 invalid operations preserved the live tree. Revert reused it.")
        print(result["source"]["path"])
    with TemporaryDirectory() as tmp:
        oracle = zones_reference.reference(Path(tmp))
    assert oracle["appFirst"] == "MODULE_NOT_FOUND"
    assert oracle["leaf"]["afterAppCi"] == oracle["base"]
    print("App-only npm ci succeeded but Node could not load a missing producer dependency.")
    print("After a producer edit, app-only ci still loaded the old leaf. Installing the producer fixed it.")
    with TemporaryDirectory() as tmp:
        result = checks(Experiment(ZONES, Path(tmp).resolve()))
    assert result["app"] == oracle["app"]
    baseline = result["original"]
    paths = {item["path"] for item in baseline["paths"]}
    print(f'One unchanged app lock, {len(baseline["observed"])} observations, {len(paths)} Nix outputs.')
    for edit, row in result["variants"].items():
        assert row["actual"] == oracle[edit]["afterOwnerCi"]
        changed = len({item["path"] for item in row["proof"]["paths"]} - paths)
        assert changed == (3 if row["changed"] else 0)
        print(f'{edit:>7} edit   {changed}/5 new outputs   {row["route"]:>7}   '
              f'{row["actual"]["lib"]}   {row["actual"]["binding"]}')
    with TemporaryDirectory() as tmp:
        stats = matrix.matrix(ZONES, Path(tmp).resolve() / "matrix")
    with TemporaryDirectory() as tmp:
        retention.check(Experiment(ZONES, Path(tmp).resolve()))
    print(f'{sum(stats.values())} graph/entry cases agreed, including {stats["cycle"]} reachable cycles.')
    print("Interrupted install, retry, worktree move and independent release passed. No collection.")


def demo():
    args = SimpleNamespace(cli=CLI, fixture=FIXTURE, size=100)
    with TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        expected = npm.reference(FIXTURE, work)
        source = work / "reference"
        npm.project(FIXTURE, source)
        repo = Linked(source, list(FILES))
        with experiment(CLI, FIXTURE, work) as run:
            installed = run.local(source)
            proof = run.proof(source, "--local")
            assert npm.observe(FIXTURE, work, source) == expected
        directory = work / "linked"
        directory.mkdir()
        print("Checking one admission and 99 more linked Git worktrees without clot.lock.")
        sample = cohort.group(args, directory, repo, "batch-local", installed["target"], proof, expected, None)
        print(f'One warm-store run took {sample["ms"]:.1f} ms including {sample["setup"]["ms"]:.1f} ms for admission.')
        print(f'{sample["transforms"]} TypeScript transforms matched npm, one shared anchor and two full proofs.')
        print("Git preparation and later verification are outside the timer.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) < 2:
        raise SystemExit("use ./check and run without -O")
    mode, *args = sys.argv[1:]
    if mode == "--portable" and len(args) <= 1:
        public(Path(args[0]) if args else None)
    elif args:
        raise SystemExit("only --portable accepts a second platform's experimental record")
    elif mode == "--portable-fetch":
        packages = prepare(FIXTURE, fetch=True)
        print(f"Verified both upstream JSON files and {len(packages)} target archives.")
    elif mode == "--twins-fetch":
        import two_apps

        extras = two_apps.prepare(FIXTURE, fetch=True)
        print(f"Verified the public fixture and {len(extras)} pinned get-tsconfig releases.")
    elif mode == "--twins-gc":
        import twin_retention

        result = twin_retention.check(CLI, FIXTURE)
        for step, report in result["checkpoints"].items():
            print(f'{step:>10}   {len(report["live"])} live   {len(report["released"])} reclaimed')
        (LAB / "twins-gc.json").write_text(json.dumps(result, indent=2) + "\n")
    elif mode == "--live-gc":
        import live_retention

        report = live_retention.check(CLI)
        (LAB / "live-gc.json").write_text(json.dumps(report, indent=2) + "\n")
    elif mode == "--live":
        import live_checks
        import live_native
        import live_pair
        import live_sibling

        report = {}
        with TemporaryDirectory(suffix=".noindex") as tmp:
            report["native"] = live_native.reference(Path(tmp).resolve())
        for check in (live_checks.planning, live_checks.frozen, live_pair.paired, live_pair.variants,
                      live_pair.controls, live_pair.growth, live_sibling.same_version):
            with TemporaryDirectory(suffix=".noindex") as tmp:
                report[check.__name__] = check(Experiment(CLI, Path(tmp).resolve()))
        (LAB / "live.json").write_text(json.dumps(report, indent=2) + "\n")
    elif mode == "--twins":
        import twin_checks

        with TemporaryDirectory(suffix=".noindex") as tmp:
            result = twin_checks.check(CLI, FIXTURE, Path(tmp).resolve())
        (LAB / "twins.json").write_text(json.dumps(result, indent=2) + "\n")
    elif mode == "--unified-formats":
        import formats

        with TemporaryDirectory() as tmp:
            result = formats.check(CLI, Path(tmp).resolve(), native=host() == "aarch64-darwin")
        path = LAB / ("formats-" + host() + ".json")
        path.write_text(json.dumps(result, indent=2) + "\n")
        print(f'Node checked eight installs. Native manager comparison ran on this machine: {result["native"]}')
    elif mode == "--unified":
        import identities
        import unified
        import workspace_batch

        assert CLI.samefile(ZONES)
        with TemporaryDirectory() as tmp:
            result = unified.check(CLI, FIXTURE, Path(tmp).resolve())
        identities.check(CLI, FIXTURE)
        with TemporaryDirectory() as tmp:
            workspace_batch.check(CLI, FIXTURE, Path(tmp).resolve())
        output = LAB / ("unified-" + host() + ".json")
        output.write_text(json.dumps(result, indent=2) + "\n")
        print(f'{len(result["cases"])} scripts-off npm graphs matched both routes and direct Nix.')
        print(f'{len(result["npm"]["public"]["packages"])} registry objects matched the standalone proof.')
        print(f'{result["refused"]} rejected installs preserved the active lease. {output.relative_to(ROOT)}')
    elif mode == "--zones":
        zones()
    elif mode == "--unified-roots":
        import isolated

        result = isolated.combined(CLI, FIXTURE, collect=False)
        assert result["runtimeHold"] and not result["collected"]
        for step, counts in result["namedRoots"].items():
            print(f'{step:>10}   {counts["two"]} shared   {counts["one"]} single   {counts["none"]} unrooted')
        print("Nix reported every expected root and the open descriptor. No collection.")
        (LAB / "unified-roots.json").write_text(json.dumps(result, indent=2) + "\n")
    elif mode == "--unified-gc":
        import isolated

        result = isolated.combined(CLI, FIXTURE)
        assert result["recovery"]["proofRestored"]
        for step, report in result["checkpoints"].items():
            print(f'{step:>10}   {len(report["live"])} live   {len(report["released"])} reclaimed')
        print("Wrong producer refused. Restoring proof metadata preserved the published lease.")
        (LAB / "unified-gc.json").write_text(json.dumps(result, indent=2) + "\n")
    elif mode == "--zones-gc":
        probe = subprocess.run([sys.executable, "-B", HERE / "test/isolated.py", ZONES],
                               capture_output=True, timeout=240)
        if probe.returncode:
            sys.stderr.buffer.write(probe.stderr)
            probe.check_returncode()
        result = json.loads(probe.stdout)
        for step, report in result["checkpoints"].items():
            print(f'{step:>10}   {len(report["live"])} live   {len(report["released"])} reclaimed')
        print("Dropping derivations kept Node usable. A full install restored proof without replacing the link.")
        peers = result["peerControl"]
        assert peers["collapsedRefused"] and peers["sourceReclaimed"] and peers["shared"] == 3
        print("A collapsed peer binding was refused before publication. The old tree stayed usable.")
        print(f'Both peer trees survived collection of the source. Live outputs went from {peers["live"]} to 7 to 0.')
    elif mode == "--portable-worktrees":
        demo()
    else:
        raise SystemExit("unknown experiment")
