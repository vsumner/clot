"""Paired offline trials of the same compiler on an ordinary Mac daemon and in fresh test stores."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from fixture import ROOT, host, prepare
from isolated import Scratch
from linked import Linked, replace_leaf, zone_files
import mixed
import reference as npm
from spans import trace
from trials import DAEMON, inventory, measure
from unified import assert_proof, changed, outputs
from zones import Experiment, sources
import zones_reference as local

MODES = ("nix", "tracked")


def order(i):
    return MODES if i % 2 == 0 else MODES[::-1]


def timed(run, project, mode, mirror, route, *, scratch=False):
    args = ["install", project / "app", "--" + mode, "--mirror", mirror]
    # A process-local Mac Nix store must be able to initialize its own build sandbox.
    wrapper = [] if scratch else DAEMON
    original = mixed.inputs(project)
    output, cost = measure([*wrapper, run.cli, *args], project, run.env)
    assert mixed.inputs(project) == original
    record = json.loads(output)
    assert record["route"] == route and record["observations"] == 21
    return record, dict(**cost, route=route, changed=record["changed"], target=record["target"])


def clean_pair(cli, fixture, seed, native, i):
    # Retire the entire first private database before reusing its pathname. Neither arm has live outputs.
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as tmp, \
            TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as retired:
        pair = {}
        for index, mode in enumerate(order(i)):
            root = Path(tmp)
            scratch = Scratch(root)
            run = scratch.driver(cli)
            assert not scratch.command("nix", "path-info", "--all", "--offline")
            project = sources(seed, root / "consumer")
            record, cost = timed(run, project, mode, fixture / "mirror", "nix", scratch=True)
            proof = run.call(project, "proof")
            assert proof["target"] == record["target"] and len(outputs(project, proof)) == 22
            assert mixed.observe(fixture, project, native["app"]) == native
            assert cost["builds"] == 23, cost
            pair[mode] = cost
            if index == 0:
                previous = proof
                scratch.validate()
                root.rename(Path(retired) / "completed")
                root.mkdir(mode=0o700)
            else:
                assert proof == previous
        return dict(order=order(i), samples=pair, plan=proof["target"]["plan_sha256"],
                    narCount=len(proof["paths"]), equal=True)


def provider(work, version):
    project = work / f"provider-{version}"
    lib = project / "lib"
    (lib / "vendor").mkdir(parents=True)
    local.archive(lib, "reader", 0, entry='module.exports = require("provider")\n',
                  peerDependencies={"provider": "^1.0.0"})
    local.archive(lib, "provider", version)
    mixed.package(project, "lib", 'module.exports = require("reader")',
                  dependencies={k: f"file:vendor/{k}.tgz" for k in ("reader", "provider")})
    frozen = mixed.inputs(project)
    local.execute(project, "lib", *npm.NPM_CI)
    value = local.execute(project, "lib", "node", "-p", 'require(".")')
    assert value == f"provider@1.0.{version}" and mixed.inputs(project) == frozen
    return project, value


def compare_builds(edited, baseline):
    assert {key for key in baseline if edited[key] != baseline[key]} == changed("lib")


def one_pair(cli, fixture, base, seed, native, opposite, index, start):
    root = base / str(index)
    root.mkdir()
    mirror = fixture / "mirror"
    runs, consumers, sample = {}, {}, {}
    rows = {}
    common, original = None, None
    admissions = {}
    for mode in order(index):
        folder = root / mode
        folder.mkdir()
        run = runs[mode] = Experiment(cli, folder)
        admission = seed.create(folder / "first")
        consumers[mode] = seed.create(folder / "second")
        result, cost = timed(run, admission, mode, mirror, "nix")
        assert cost["builds"] == 0 and cost["changed"]
        proof, paths = assert_proof(run, admission, result, native, fixture)
        if common is None:
            common, original = proof, paths
        assert proof == common and paths == original
        admissions[mode] = admission
        sample[mode] = dict(admit=cost)
    rows["base"] = common["target"]

    def run_pair(step, route, expected, *, edits=None, changed_link=True):
        records = {}
        for mode in order(index):
            run, project = runs[mode], consumers[mode]
            if edits:
                edits(mode, project)
            explicit = "nix" if mode == "nix" else route
            result, cost = timed(run, project, mode, mirror, explicit)
            assert cost["changed"] == changed_link and cost["builds"] == 0, (step, mode, cost)
            anchor = run.roots / result["target"]["root"]
            assert os.path.samestat(anchor.lstat(), (project / "app/node_modules").lstat())
            sample[mode][step] = cost
            records[mode] = result
        assert records["tracked"]["target"] == records["nix"]["target"]
        for mode in MODES:
            proof, paths = assert_proof(runs[mode], consumers[mode], records[mode], expected, fixture)
            assert proof["target"] == common["target"] and paths == original
            if step == "irrelevant":
                assert proof["observed"] != common["observed"]
                assert proof["selected"] == common["selected"]
            else:
                assert proof == common

    run_pair("fresh", "tracked", native)
    run_pair("repeat", "tracked", native, changed_link=False)
    other = "native-linux" if sys.platform == "darwin" else "native-darwin"
    run_pair("irrelevant", "tracked", native, changed_link=False,
             edits=lambda _, p: replace_leaf(p, opposite, "spare", other))
    for project in consumers.values():
        replace_leaf(project, seed.source, "spare", other)
        seed.check(project)

    assigned = order(index // 2)
    changes = {mode: provider(base, start + 2 * index + offset) for offset, mode in enumerate(assigned)}
    for phase in ("novel", "crossover"):
        for mode in order(index):
            key = mode if phase == "novel" else next(m for m in MODES if m != mode)
            source, value = changes[key]
            run, project = runs[mode], consumers[mode]
            replace_leaf(project, source, "lib", "provider")
            now = mixed.inputs(project)
            assert set(now) == {str(k) for k in seed.frozen}
            assert {str(k) for k, v in seed.frozen.items() if v != now[str(k)]} == {
                "lib/package-lock.json", "lib/vendor/provider.tgz"}
            result, cost = timed(run, project, mode, mirror, "nix")
            assert cost["changed"] and cost["builds"] == (4 if phase == "novel" else 0), (phase, cost)
            assert rows.setdefault(key, result["target"]) == result["target"]
            edited = dict(native, app=dict(native["app"], lib=value), peers=dict(native["peers"], lib=value))
            _, paths = assert_proof(run, project, result, edited, fixture)
            compare_builds(paths, original)
            sample[mode][phase] = cost
    run_pair("revert", "tracked", native, edits=lambda _, p: replace_leaf(p, seed.source, "lib", "provider"))
    for mode in MODES:
        seed.check(consumers[mode])
        assert runs[mode].call(admissions[mode], "proof") == common
    return dict(order=order(index), assignment=assigned, samples=sample, targets=rows, load=os.getloadavg())


def profiles(cli, fixture, work, seed, native):
    samples = []
    for i in range(3):
        folder = work / ("profile" + str(i))
        folder.mkdir()
        run = Experiment(cli, folder)
        result = {}
        for step, flag in (("admit", "--tracked"), ("explicit", "--nix"), ("retained", "--tracked")):
            project = seed.create(folder / step)
            result[step] = trace(run, "install", project / "app", flag, "--mirror", fixture / "mirror")
            calls = [key for key, _ in result[step]["spans"] if key.startswith("nix")]
            assert (not calls) == (step == "retained"), calls
            assert mixed.observe(fixture, project, native["app"]) == native
        samples.append(result)
    return samples


def benchmark(cli, fixture, rounds, start, *, cold=True):
    assert host() == "aarch64-darwin" and rounds > 0 and 100 <= start < 10**8
    prepare(fixture)
    data = dict(system=host(), cli=str(cli), start=start, before=inventory(), warm=[], cold=[])
    with TemporaryDirectory(suffix=".noindex") as tmp:
        work = Path(tmp).resolve()
        npm.seed_cache(fixture, work)
        original, native = mixed.native(fixture, work)
        opposite, equivalent = mixed.native(fixture, work, "opposite")
        assert native == equivalent
        origin = sources(original, work / "source")
        seed = Linked(origin, zone_files(origin))
        data["profiles"] = profiles(cli, fixture, work, seed, native)
        for i in range(rounds):
            print("Daemon trial", i + 1, file=sys.stderr, flush=True)
            data["warm"].append(one_pair(cli, fixture, work, seed, native, opposite, i, start))
        if cold:
            for i in range(rounds):
                print("Fresh store trial", i + 1, file=sys.stderr, flush=True)
                data["cold"].append(clean_pair(cli, fixture, origin, native, i))
    calls = [event for row in data["warm"] for group in row["samples"].values() for event in group.values()]
    calls.extend(event for row in data["cold"] for event in row["samples"].values())
    return dict(**data, after=inventory(), commands=len(calls), errors=sum(c["code"] != 0 for c in calls))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--start", type=int, required=True, help="first fresh provider patch number")
    parser.add_argument("--daemon-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(benchmark(args.cli.resolve(strict=True), args.fixture.resolve(strict=True),
                               args.rounds, args.start, cold=not args.daemon_only), indent=2))
