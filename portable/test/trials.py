"""Paired fresh Git worktrees on the Apple Silicon daemon. No collection."""
import argparse
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
import time

from fixture import FILES, host
from harness import POLICY, Run
from linked import Linked, replace_leaf, zone_files
import reference as npm
import zones_reference as zone_npm
from zones import Experiment, behavior, independent_eval, sources


BLOCK = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]
DAEMON = [*BLOCK[:-1], BLOCK[-1] + '(allow network-outbound (remote unix-socket '
          '(literal "/nix/var/nix/daemon-socket/socket")))']


def inventory():
    assert host() == "aarch64-darwin" and os.environ.get("NIX_REMOTE") == "daemon"
    info = json.loads(subprocess.check_output(["nix", "store", "info", "--offline", "--json"]))
    assert info["url"] == "daemon"
    return dict(daemon=info, load=os.getloadavg(), cores=os.cpu_count(),
                node=subprocess.check_output(["node", "-v"], text=True).strip(),
                npm=npm.execute(Path(os.environ["TMPDIR"]), Path(os.environ["TMPDIR"]), "npm", "-v"))


def measure(command, cwd, env, *, derivations=False):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter_ns()
    p = subprocess.run(command, env=env, cwd=cwd, capture_output=True, timeout=240)
    ms = (time.perf_counter_ns() - start) / 1e6
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if p.returncode:
        raise RuntimeError((p.returncode, command[0], p.stderr.decode()[-1300:]))
    cpu = 1000 * (after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime)
    built = re.findall(rb"building '(/[^']+\.drv)'", p.stderr)
    sample = dict(ms=round(ms, 3), cpuMs=round(cpu, 3), builds=len(built), code=p.returncode)
    if derivations:
        sample["built"] = [Path(name.decode()).name for name in built]
    return p.stdout, sample


def invoke(run, project, args, fast=False):
    data, sample = measure([*(BLOCK if fast else DAEMON), run.cli, *args], project, run.env)
    return json.loads(data), sample


def public(args, root):
    reference = npm.reference(args.fixture, root)
    source = root / "source"
    npm.project(args.fixture, source)
    repo = Linked(source, list(FILES))
    admission = root / "initial"
    admission.mkdir()
    control = Run(args.cli, args.fixture, admission)
    row = control.lock(source)["target"]
    lock = (source / "clot.lock").read_bytes()
    control.install(source)
    assert npm.observe(args.fixture, root, source) == reference
    proof = control.proof(source)
    assert proof["target"] == row
    samples, setup = [], []
    arms = ("npm", "full", "local", "locked")
    for i in range(args.rounds):
        directory = root / str(i)
        directory.mkdir()
        run = Run(args.cli, args.fixture, directory)
        seed = repo.create(directory / "admit")
        result, cost = invoke(run, seed, ("install", seed, run.mirror, POLICY, "--local"))
        assert result == dict(action="install", changed=True, target=row) and not cost["builds"]
        assert run.proof(seed, "--local") == proof
        assert npm.observe(args.fixture, root, seed) == reference
        setup.append(cost)
        offset = (i // 2) % len(arms)
        order = arms[offset:] + arms[:offset]
        for position, arm in enumerate(order[::-1] if i % 2 else order):
            project = repo.create(directory / arm)
            if arm == "locked":
                (project / "clot.lock").write_bytes(lock)
            live = project / "node_modules"
            assert not os.path.lexists(live)
            for phase in ("fresh", "repeat"):
                if arm == "npm":
                    cmd, env = npm.invocation(root, *npm.NPM_CI)
                    _, sample = measure(cmd, project, env)
                else:
                    flags = [] if arm == "locked" else ["--local"]
                    if arm == "full":
                        call = ["install", project, run.mirror, POLICY, *flags]
                    else:
                        call = ["activate", project, POLICY, *flags]
                    result, sample = invoke(run, project, call, arm != "full")
                    assert result == dict(action=call[0], target=row, changed=phase == "fresh")
                    assert os.path.samestat(live.lstat(), (run.roots / row["root"]).lstat())
                    assert run.proof(project, *flags) == proof
                assert not sample["builds"]
                assert npm.observe(args.fixture, root, project) == reference
                repo.check(project)
                if arm == "locked":
                    assert (project / "clot.lock").read_bytes() == lock
                else:
                    assert not os.path.lexists(project / "clot.lock")
                samples.append(dict(round=i, order=position, arm=arm, phase=phase, **sample))
        assert (run.roots / row["root"]).lstat().st_nlink == 5
        print("verified public round", i, file=sys.stderr, flush=True)
    assert len(samples) == len(arms) * 2 * args.rounds
    return dict(samples=samples, setup=setup, target=row, companionBytes=len(lock))


def variant(home, name, leaf, platform, off):
    source = home / (name + "-oracle")
    patches = {platform: leaf, off: leaf}
    if name == "opposite":
        patches[off] += 1
    zone_npm.generate(source, leaf=leaf + int(name == "edit"), **patches)
    zone_npm.npm_ci(source)
    expected = zone_npm.observe(source)
    return sources(source, home / name), expected


def zones(args, root):
    platform, off = "darwin", "linux"
    samples, targets = [], []
    for i in range(args.rounds):
        home = root / str(i)
        home.mkdir()
        patch = args.first_patch + 2 * i
        base, expected = variant(home, "base", patch, platform, off)
        edited, change = variant(home, "edit", patch, platform, off)
        opposite, same = variant(home, "opposite", patch, platform, off)
        assert expected == same and expected != change
        files = zone_files(base)
        repo = Linked(base, files)
        assert all((base / "app" / f).read_bytes() == (edited / "app" / f).read_bytes() for f in FILES)
        order = ("nix", "tracked")[::-1 if i % 2 else 1]
        sides = {}
        for arm in order:
            side = home / arm
            side.mkdir()
            run = Experiment(args.cli, side)
            seed = repo.create(side / "first")
            other = repo.create(side / "new")
            sides[arm] = (run, seed, other)
        proofs = {}
        for index, phase in enumerate(("admit", "fresh", "repeat", "opposite", "edit", "revert")):
            comparison = None
            for pos, arm in enumerate(order[::-1] if index % 2 else order):
                run, seed, other = sides[arm]
                folder = seed if phase == "admit" else other
                app = folder / "app"
                if phase == "opposite":
                    replace_leaf(folder, opposite, "binding", "native-" + off)
                if phase == "edit":
                    replace_leaf(folder, base, "binding", "native-" + off)
                    replace_leaf(folder, edited)
                if phase == "revert":
                    replace_leaf(folder, base)
                before = {f: (folder / f).read_bytes() for f in files}
                current = {"opposite": opposite, "edit": edited}.get(phase, base)
                assert before == {f: (current / f).read_bytes() for f in files}
                if phase in ("admit", "fresh"):
                    assert not os.path.lexists(app / "node_modules")
                else:
                    previous = (app / "node_modules").lstat()
                hit = arm == "tracked" and phase not in ("admit", "edit")
                response, sample = invoke(run, app, ("install", app, "--" + arm), hit)
                assert response["route"] == ("tracked" if hit else "nix")
                assert response["changed"] == (phase not in ("repeat", "opposite"))
                if not response["changed"]:
                    assert os.path.samestat(previous, (app / "node_modules").lstat())
                builds = (5 if phase == "admit" else 3 if phase == "edit" else 0) if not pos else 0
                assert sample["builds"] == builds, (i, phase, arm, sample, "use an unused patch range")
                proof = run.proof(folder, response)
                if comparison is None:
                    comparison = proof
                assert comparison == proof
                assert before == {f: (folder / f).read_bytes() for f in files}
                behavior(folder, change if phase == "edit" else expected)
                if phase not in ("admit", "edit"):
                    assert proofs["admit"]["target"] == proof["target"]
                if phase == "edit":
                    old = {p["path"] for p in proofs["admit"]["paths"]}
                    assert len({p["path"] for p in proof["paths"]} - old) == 3
                    behavior(seed, expected)
                samples.append(dict(round=i, order=pos, arm=arm, phase=phase, route=response["route"], **sample))
            proofs[phase] = comparison
            if phase in ("admit", "edit"):
                independent_eval(run, folder, response)
        targets.append({k: proofs[k]["target"] for k in ("admit", "edit")})
        print("verified zones round", i, file=sys.stderr, flush=True)
    assert len(samples) == 12 * args.rounds
    return dict(samples=samples, targets=targets, firstPatch=args.first_patch)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", choices=["public", "zones"])
    parser.add_argument("cli", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--first-patch", type=int)
    parser.add_argument("--rounds", type=int, default=12)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 2 or args.rounds % 2:
        parser.error("use even rounds >= 2 and run without -O")
    if args.experiment == "public":
        if not args.fixture:
            parser.error("the public trial requires --fixture")
        args.fixture = args.fixture.resolve(strict=True)
    elif not args.first_patch or args.first_patch < 2:
        parser.error("choose an unused patch range for the zone builds")
    args.cli = args.cli.resolve(strict=True)
    metadata = inventory()
    with tempfile.TemporaryDirectory() as path:
        data = {"public": public, "zones": zones}[args.experiment](args, Path(path).resolve())
    print(json.dumps(dict(start=metadata, end=inventory(), cli=str(args.cli), errors=0, **data), indent=2))
