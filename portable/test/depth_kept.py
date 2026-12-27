"""Recheck retained worktrees using the original CLI, interfaces, Git objects and Node probes."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

from depth_cases import Batch
from depth_daemon import attest
from depth_fixture import LAB, identifier
from depth_oracle import execute, inspect, observation, redirects
from depth_paths import paths, plan, slot, store_audit, verify
from ts_cases import check_branch
from ts_checks import compare
from ts_fixture import emitted, identity, sha


def branch(batch, name, native, daemon, arm, job):
    row, folder = daemon["arms"][arm], job.work / name
    kind, files, probe = batch.cases[name]
    assert folder.resolve(strict=True) == folder
    record = check_branch(folder, batch.base, files, parent=row["parent"])
    assert record == daemon["branches"][name]
    expected = native["original"] | native["edits"][name]
    frozen = (folder / ".clot-ci").resolve(strict=True)
    places = row["outputs"][name]
    target = row["targets"][name]
    assert str(frozen) == places["root"] and Path(places["root"]).name == target["root"]
    layered = arm == "layered"
    store_audit(batch, layered, row["live"], {name: target}, {name: places})
    assert paths(frozen, batch, layered) == places
    plan(json.loads((frozen / ".clot-plan.json").read_bytes()), batch, files, layered)
    proof = compare(job, folder)
    assert proof["target"] == row["live"] and proof["ci"]["target"] == target
    assert proof["ci"]["outputs"] == places
    assert proof["ci"]["artifacts"] == emitted(folder, batch.members) == emitted(frozen, batch.members) == expected
    requests = [observation(p, probe, uneven=batch.uneven) for p in (folder, frozen)]
    live, ci = execute(job.work, job.env, requests)
    assert live == ci
    compiles = {m: places[slot(m, layered)] for m in batch.members}
    reused = [m for m, p in compiles.items() if p == row["initial"][slot(m, layered)]]
    return dict(name=name, kind=kind, git=record["head"], frozen=str(frozen), files=len(expected),
                observed=live, reused=reused, compilerOutputs=compiles)


def generated_bytes(locations):
    unique = {}
    count = total = 0
    paths = {p for places in locations.values() for key, p in places.items() if not key.startswith("compiler")}
    for path in paths:
        tree = Path(path)
        for file in tree.rglob("*"):
            if "dist" in file.relative_to(tree).parts and not file.is_symlink() and file.is_file():
                content = file.read_bytes()
                unique[sha(content)] = len(content)
                count += 1
                total += len(content)
    return count, total, unique


def retained(label, native, daemon, only=None):
    if not daemon["kept"]:
        raise SystemExit(f"{label} requires qualify --keep")
    root = Path(daemon["kept"])
    assert root.parent == LAB and root.name.startswith(label + "-") and root.suffix == ".noindex"
    assert root.resolve(strict=True) == root
    batch = Batch(native["kind"], native["size"], native["uneven"])
    assert batch.name == label and batch.inputs() == native["inputs"]
    assert identifier(batch.base) == native["projected"] and sha(batch.base["pnpm-lock.yaml"]) == native["focusedLock"]
    selected, inventories = {}, {}
    if only is not None and only not in batch.cases:
        raise SystemExit(f"unknown worktree {only}")
    for arm, data in daemon["arms"].items():
        home = root / arm
        roots = home / "roots"
        assert roots.resolve(strict=True) == roots
        env = dict(PATH=os.environ["PATH"], HOME=str(LAB / "home"), TMPDIR=str(LAB), LC_ALL="C",
                   CLOT_ROOTS=str(roots), NIX_REMOTE="daemon", NIX_USER_CONF_FILES="/dev/null",
                   NIX_CONFIG="experimental-features = nix-command\nallow-import-from-derivation = false\n"
                              "substituters =\nbuilders =\naccept-flake-config = false")
        name = "clot" if arm == "direct" else arm
        cli = (LAB / "tools" / name / "bin/clot").resolve(strict=True)
        assert str(cli) == daemon["tools"][arm]
        job = SimpleNamespace(work=home, roots=roots, cli=cli, env=env)
        if only is not None:
            selected[arm] = branch(batch, only, native, daemon, arm, job)
            continue
        projects = {k: home / k for k in batch.cases}
        assert all(p.resolve(strict=True) == p for p in projects.values())
        live, frozen = dict.fromkeys(projects, data["live"]), data["targets"]
        layered = arm == "layered"
        held = store_audit(batch, layered, data["live"], frozen, data["outputs"])
        assert held == data["held"]
        records, writable = attest(batch, job, projects, native, live, frozen, data["outputs"], data["parent"])
        assert records == daemon["branches"] and identity(records) == data["git"]
        assert writable == data["writable"]
        actual, stats, _ = verify(batch, layered, projects, data["initial"], native)
        assert actual == data["outputs"] and stats == data["stats"]
        rows = [observation(p, batch.cases[k][2], uneven=batch.uneven)
                for k, folder in projects.items() for p in (folder, folder / ".clot-ci")]
        assert inspect(home, env, rows) == data["probes"]
        if batch.kind == "mixed":
            redirects(home, env, projects["edit-004"], projects["edit-008"])
        if batch.kind == "types":
            first, second, *_ = projects
            swapped = [observation(projects[first], batch.cases[second][2])]
            execute(home, env, swapped, reject="Assignment diagnostics [positive=TS2322,exact=TS2322,negative=TS2322]")
        count, total, inventory = generated_bytes(actual)
        inventories[arm] = inventory
        print(label, arm, len(projects), "live and frozen pairs checked,", held["paths"], "Nix paths verified.")
        print(count, "generated files,", total, "bytes,", len(inventory), "unique hashes,", sum(inventory.values()),
              "unique bytes.")
    if only is None:
        assert inventories["direct"] == inventories["layered"]
    else:
        assert selected["direct"]["observed"] == selected["layered"]["observed"]
        print(json.dumps(selected, sort_keys=True, indent=2))
