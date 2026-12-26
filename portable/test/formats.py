"""Run the original frozen fixtures through the shared compiler and independent Node oracle."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from fixture import ROOT, host
from reference import sha
from zones import Experiment

ORACLE = SimpleNamespace(**runpy.run_path(str(ROOT / "tests/reference.py")))
MIRROR = ORACLE.FIXTURES / "archives"


def check_plan(graph, expected):
    assert graph["adapter"] == expected["adapter"]
    assert graph["archives"] == expected["archives"]
    names = {a["integrity"]: a["name"] for a in graph["archives"]}
    by_id = {i["id"]: names[i["archive"]] for i in graph["instances"]}

    def named(ids):
        return [dict(name=by_id[key], target=key) for key in ids]

    assert named(graph["layout"]) == expected["roots"]
    actual = [dict(id=i["id"], archive=i["archive"], links=named(i["links"])) for i in graph["instances"]]
    assert actual == expected["instances"]


def check(cli, work, native):
    tools = ROOT / ".clot/references/bin"
    env = ORACLE.environment(work / "observe")
    if native:
        assert all((tools / name).is_file() for name in ORACLE.LOCKS)
        os.environ["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]
        ORACLE.generate(work, update=False)
        # The reference run ends by withholding a nested leaf as a negative control.
        ORACLE.run(ORACLE.command("npm", True), work / "offline/npm/base", ORACLE.environment(work / "home"))
    run = Experiment(cli, work)
    cases = {}
    shared = {}
    jobs = [(m, c) for c in ("base", "change") for m in ORACLE.LOCKS] + [("pnpm", "peers"), ("npm", "twins")]
    for manager, case in jobs:
        project = work / "compiled" / manager / case
        if case == "twins":
            ORACLE.twins(project)
        else:
            ORACLE.seed(project, manager, case)
        before = {p.name: p.read_bytes() for p in project.iterdir()}
        lock = ORACLE.LOCKS[manager]

        def call(op, *options, fast=False, reject=False):
            args = [run.cli, op, project, "--from", manager, *options]
            local = dict(run.env, PATH="/no-programs") if fast else run.env
            result = subprocess.run(args, capture_output=True, env=local, timeout=90)
            assert result.returncode == (2 if reject else 0), (op, manager, case, result.stderr)
            if reject:
                assert not result.stdout
                return
            return json.loads(result.stdout)

        plan = call("plan", fast=True)
        zone, = plan["product"]["zones"]
        graph = zone["packages"]
        if case != "twins":
            check_plan(graph, json.loads((ORACLE.FIXTURES / case / (manager + ".plan.json")).read_bytes()))
        result = call("install", "--nix", "--mirror", MIRROR)
        live = call("proof")
        assert live["observed"] == plan["evidence"] and live["pins"]["root"]["upstream"] == sha(before[lock])
        assert live["target"] == result["target"] and result["route"] == "nix"
        root = project / "node_modules"
        published = root.lstat()
        packages = {item["path"] for item in live["paths"]} - {str(root.resolve(strict=True))}
        assert len(packages) == len(graph["instances"])
        if case in ("base", "change"):
            assert shared.setdefault(case, packages) == packages
        if case == "peers":
            adapters = [item for item in graph["instances"] if item.get("peers")]
            assert len(adapters) == 2 and len({item["archive"] for item in adapters}) == 1
            assert len({i["peers"][0]["integrity"] for i in adapters}) == 2
        actual = ORACLE.check_tree(project, case, env)
        if native:
            assert actual == ORACLE.check_tree(work / "offline" / manager / case, case, env)
        assert {p.name: p.read_bytes() for p in project.iterdir() if p.is_file()} == before
        again = call("install", "--tracked", fast=True)
        assert again["route"] == "tracked" and not again["changed"] and again["target"] == result["target"]
        (project / lock).write_bytes(before[lock][:12])
        call("install", "--tracked", fast=True, reject=True)
        assert os.path.samestat(root.lstat(), published)
        (project / lock).write_bytes(before[lock])
        assert call("proof") == live
        if case == "base":
            twins = [work / "fresh" / manager / name for name in ("first", "second")]
            for sibling in twins:
                ORACLE.seed(sibling, manager, case)
            group = json.loads(subprocess.check_output(
                [run.cli, "activate-many", "--tracked", "--from", manager, *twins],
                env=dict(run.env, PATH="/no-programs"), timeout=60))
            assert group == dict(action="activate-many", total=2, changed=2, target=result["target"])
            for sibling in twins:
                assert ORACLE.check_tree(sibling, case, env) == actual
                assert os.path.samestat(published, (sibling / "node_modules").lstat())
        cases[manager + "/" + case] = dict(result=json.loads(actual), target=result["target"],
                                            archives=len(graph["archives"]), instances=len(packages))
        print(f"{manager:>4} {case:>6}   {len(graph['archives'])} archives   {len(packages)} instances   {actual}")
    assert len(shared["base"] & shared["change"]) == 3
    print("Each manager reused the same four package paths. Editing clot-b retained three.")
    return dict(system=host(), native=native, cases=cases, packages={k: sorted(v) for k, v in shared.items()})


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) not in (2, 3) or sys.argv[2:] not in ([], ["--native"]):
        raise SystemExit("run formats.py CLI [--native] without -O")
    with TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]), Path(tmp).resolve(), len(sys.argv) == 3)
