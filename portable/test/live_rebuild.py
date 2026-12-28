"""Rebuild frozen apps from different checkout paths, after collecting the disposable store."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from branch_builds import produced
from branches import revision
from fixture import ROOT
from isolated import Scratch
from linked import git
from live_checks import call
from live_native import CONSUMERS
from live_observe import observe, profile, stamp, values
from live_results import read
from live_retention import release_live
from live_worktrees import PHASES, edit, parallel, prepare, report


def view(projects, data, outputs, phase):
    apps = {}
    options = dict(profile(i) for i in range(len(projects)))
    for key, project in projects.items():
        apps[key] = project / "app"
        apps[key + "-ci"] = project / ".clot-ci/@zone/app"
    actual = observe(apps)
    recorded = data["observed"][phase]
    assert actual["providers"] == recorded["live"]["providers"]
    assert actual["readers"] == sum(row["readers"] for row in recorded.values())
    answers = {"live": {}, "frozen": {}}
    for row in actual["rows"]:
        name = row["key"]
        key = name.removesuffix("-ci")
        frozen = key != name
        expected = values(key, options[key], "base" if frozen else phase)
        assert row["values"] == expected
        answers["frozen" if frozen else "live"][key] = row["values"]
        for owner in CONSUMERS:
            assert row["pins"][owner] == outputs[key]["pin-" + owner]
            path = Path(row["locations"][owner])
            direct = owner == options[key]["anchor"]
            if frozen:
                target = "reader" if direct else "ctx-" + owner
                assert path == Path(outputs[key][target]) / "index.js"
            else:
                src = projects[key] / "reader/index.js"
                assert (path == src) == direct and path.samefile(src) == (direct or phase != "replace")
    for mode, rows in answers.items():
        assert stamp(rows) == recorded[mode]["digest"]
    return dict(readers=actual["readers"], providers=actual["providers"], values=answers["live"])


def admission(store, run, projects, data, order):
    before = produced(store)
    assert not before
    targets, builds = {}, {}
    for mode in order:
        receipts = call(run, "install-many", "--" + mode, *projects.values())["installs"]
        targets[mode] = {}
        for key, row in zip(projects, receipts, strict=True):
            assert row["route"] == "nix" and row["changed"] and row["mode"] == mode
            assert row["target"]["plan_sha256"] == data["cases"][key][mode]["plan_sha256"]
            targets[mode][key] = row["target"]
        current = produced(store)
        assert before.items() <= current.items()
        builds[mode] = len(current) - len(before)
        before = current
        report(f"Admitted {len(projects)} {mode} roots. {builds[mode]} new outputs in private store.")

    def inspect(key):
        live = call(run, "proof", projects[key], "--live")
        ci = call(run, "proof", projects[key], "--frozen")
        assert live["target"] == targets["live"][key] and ci["target"] == targets["frozen"][key]
        assert live["bindings"] == ci["bindings"]
        assert stamp(ci["observed"]) == stamp(live["observed"]) == data["cases"][key]["observed"]
        assert set(live["outputs"].values()) & set(ci["outputs"].values()) == {
            ci["outputs"]["pin-" + name] for name in CONSUMERS}
        return ci["outputs"], ci["paths"] + live["paths"]

    outputs, paths, identity = {}, {}, {}
    for key, (mapping, objects) in zip(projects, parallel(inspect, projects), strict=True):
        outputs[key] = mapping
        case = data["cases"][key]
        assert case["outputs"].keys() == mapping.keys()
        for role, original in case["outputs"].items():
            assert identity.setdefault(original, mapping[role]) == mapping[role]
        for row in objects:
            assert paths.setdefault(row["path"], row) == row
    assert len(identity) == len(set(identity.values())) == sum(data["counts"].values())
    assert paths.keys() == before.keys() and len(paths) == len(identity) + len(projects)
    return dict(targets=targets, recipes=before, records=paths, outputs=outputs), builds


def rebuild(cli, root, scratch, data):
    size = data["size"]
    options = dict(profile(i) for i in range(size))
    work = scratch / "before"
    work.mkdir()
    projects, _, rows = prepare(work, scratch, options)
    for key, row in rows.items():
        assert all(data["cases"][key][field] == row[field] for field in ("head", "tree", "lock"))
    store = Scratch(root)
    run = store.driver(cli)
    assert not store.command("nix", "path-info", "--offline", "--all")
    first, ci_first = admission(store, run, projects, data, ("frozen", "live"))
    observed = {}
    for phase in PHASES:
        edit(projects, phase)
        if phase == "refresh":
            fresh = call(run, "install-many", "--live", *projects.values(), fast=True)["installs"]
            for key, row in zip(projects, fresh, strict=True):
                assert row["route"] == "tracked" and row["changed"] and row["target"] == first["targets"]["live"][key]
        observed[phase] = view(projects, data, first["outputs"], phase)
    assert produced(store) == first["recipes"]
    ci = {p for outputs in first["outputs"].values() for p in outputs.values()}
    live_only = first["records"].keys() - ci
    assert len(live_only) == size
    for path in projects.values():
        release_live(path)
    assert len(call(run, "prune")["unregistered"]) == size
    store.collect(ci, live_only)
    assert produced(store).keys() == ci
    cold = observe({key: p / ".clot-ci/@zone/app" for key, p in projects.items()})
    assert stamp({r["key"]: r["values"] for r in cold["rows"]}) == data["references"]["base"]["digest"]
    report(f"Released all live views. {len(ci)} CI outputs remain, every app still loads in both orders.")
    for path in projects.values():
        (path / ".clot-ci").unlink()
    assert len(call(run, "prune")["unregistered"]) == size and not any(run.roots.iterdir())
    store.collect(set(), ci)
    assert not produced(store)
    report("Released CI. Every measured output was collected in the private store.")

    others = {}
    (scratch / "after").mkdir()
    for key in reversed(projects):
        path = scratch / "after" / key
        git(work / "main", "worktree", "add", "-q", "--detach", path, rows[key]["head"])
        assert not git(path, "status", "--porcelain") and git(path, "rev-parse", "HEAD").decode() == rows[key]["head"]
        assert not path.samefile(projects[key])
        others[key] = path
    second, live_first = admission(store, run, others, data, ("live", "frozen"))
    assert first == second
    assert observed["base"] == view(others, data, second["outputs"], "base")
    store.validate()
    report("All targets, derivations, paths, references and NAR hashes reproduced after collection.")
    return dict(size=size, ciFirst=ci_first, liveFirst=live_first, afterLive=len(ci), afterCI=0,
                original=stamp(first), rebuilt=stamp(second), observed=observed)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--size", type=int, choices=(2, 16, 100), required=True)
    args = parser.parse_args()
    source = revision()
    cli = args.cli.resolve(strict=True)
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as tmp, \
            TemporaryDirectory(suffix=".noindex") as scratch:
        result = rebuild(cli, Path(tmp), Path(scratch).resolve(), read(args.size))
    assert revision() == source
    print(json.dumps(dict(schema=1, source=source, cli=str(cli), **result), indent=2))
