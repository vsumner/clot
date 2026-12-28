"""One immutable graph behind multiple independently frozen npm projects."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from fixture import FILES, ROOT, expected, host, prepare
from harness import POLICY
from linked import Linked, replace_leaf, zone_files
from retention import exercise
import mixed
import reference as registry
from zones import Experiment, independent_eval, sources


def outputs(project, proof):
    paths = {row["path"]: row for row in proof["paths"]}
    labels = {name: row["output"] for name, row in proof["pins"].items()}
    assert labels["app"] == str((project / "app/node_modules").resolve(strict=True))
    for name in mixed.OWNERS:
        entry = project / "app/node_modules" / mixed.name(name)
        assert labels[name] == str(entry.resolve(strict=True))
        directory = entry / "node_modules"
        if name in ("lib", "binding"):
            packages = {"provider", "reader"}
        elif name == "spare":
            packages = {"native-" + sys.platform}
        else:
            packages = expected(host())
        for package in packages:
            labels[name + "/" + package] = str((directory / package).resolve(strict=True))
    assert len(labels) == len(paths) == 10 + len(expected(host()))
    assert set(labels.values()) == paths.keys()
    return dict(sorted(labels.items()))


def changed(edit):
    if edit in ("base", "opposite"):
        return set()
    result = {"app", edit}
    if edit == "spare":
        result.add("spare/native-" + sys.platform)
    elif edit in ("lib", "binding"):
        result.update(edit + "/" + pkg for pkg in ("reader", "provider"))
    return result


def reference_paths():
    data = json.loads((ROOT / "docs/portable/proofs.json").read_bytes())
    rows = data["targets"][host()]["public"]["proof"]["closure"]
    packages = {row["path"]: row for row in rows if "-clot-pkg-" in row["path"]}
    assert len(packages) == len(expected(host()))
    return packages


def assert_proof(run, project, record, native, fixture):
    proof = run.call(project, "proof")
    assert proof["target"] == record["target"]
    labels = outputs(project, proof)
    registry_paths = {row["path"]: row for row in proof["paths"] if "-clot-pkg-" in row["path"]}
    assert registry_paths == reference_paths()
    assert mixed.observe(fixture, project, native["app"]) == native
    return proof, labels


def controls(run, project, fixture, base):
    lock = project / "typescript/package-lock.json"
    entry = project / "app/node_modules"
    original = entry.lstat()
    admitted = {p.name: p.lstat().st_ino for p in run.roots.iterdir()}
    mirror = fixture / "mirror"
    refused = 0

    def reject(path, raw, reason):
        nonlocal refused
        before = path.read_bytes() if path.exists() else None
        path.write_bytes(raw)
        try:
            for mode in ("--tracked", "--nix"):
                run.call(project, "install", mode, "--mirror", mirror, reject=reason)
                assert os.path.samestat(original, entry.lstat())
                assert admitted == {p.name: p.lstat().st_ino for p in run.roots.iterdir()}
                refused += 1
        finally:
            if before is None:
                path.unlink()
            else:
                path.write_bytes(before)

    raw = lock.read_bytes()
    stale = json.loads(raw)
    stale["packages"][""]["devDependencies"]["esbuild"] = "0.25.4"
    reject(lock, json.dumps(stale).encode(), "stale producer binding")
    wrong = json.loads(raw)
    engine = wrong["packages"]["node_modules/esbuild"]
    engine["version"] = "0.26.0"
    reject(lock, json.dumps(wrong).encode(), "invalid archive URL")
    engine["resolved"] = engine["resolved"].replace("0.25.5", "0.26.0")
    reject(lock, json.dumps(wrong).encode(), "locked version mismatch")
    reject(lock.parent / "clot.lock", b"{}", "unsupported zone companion")
    reject(project / "clot.zones.json", b'{"version":1,"edges":[]}', "composition conflicts")
    reject(project / "lib/vendor/provider.tgz", b"changed", "stale local archive")
    reject(project / "spare/vendor" / ("native-" + sys.platform + ".tgz"), b"changed", "stale local archive")
    local = project / "lib/package-lock.json"
    conflicting = json.loads(local.read_bytes())
    packages = conflicting["packages"]
    packages["node_modules/reader"]["integrity"] = packages["node_modules/provider"]["integrity"]
    reject(local, json.dumps(conflicting).encode(), "conflicting archive metadata")
    lock.write_bytes(raw + b"\n")
    same = run.install(project, fast=True)
    updated = run.call(project, "proof")
    assert not same["changed"] and updated["target"] == base["target"]
    assert updated["observed"] != base["observed"] and updated["paths"] == base["paths"]
    assert updated["pins"]["typescript"]["upstream"] == registry.sha(raw + b"\n")
    lock.write_bytes(raw)
    assert run.call(project, "proof") == base and os.path.samestat(original, entry.lstat())
    return refused


def standalone(run, fixture, selected, expected):
    origin = run.work / "public"
    origin.mkdir()
    project = origin / "app"
    registry.project(fixture, project)
    frozen = mixed.inputs(project)
    entry = ("--from", "npm")
    plan = run.call(origin, "plan", *entry, fast=True)
    assert plan["product"] == selected
    result = run.call(origin, "install", *entry, "--mirror", fixture / "mirror")
    assert result["changed"] and result["route"] == "nix"
    proof = run.call(origin, "proof", *entry)
    legacy = run.call(origin, "proof", POLICY, "--local")
    assert proof["target"] == result["target"] == legacy["target"]
    assert proof["observed"] == plan["evidence"] and len(proof["observed"]) == 5
    assert proof["paths"] == legacy["closure"]
    assert registry.observe(fixture, run.work, project) == expected
    assert not run.call(origin, "install", *entry, fast=True)["changed"]
    target = (project / "node_modules").lstat()
    lock = project / "package-lock.json"
    original = lock.read_bytes()
    lock.write_bytes(original + b"\n")
    assert run.call(origin, "plan", *entry, fast=True)["product"] == selected
    run.call(origin, "install", *entry, reject="first realization requires", fast=True)
    mixed_origin = json.loads(original)
    row = mixed_origin["packages"]["node_modules/esbuild"]
    row["resolved"] = row["resolved"].replace("https://registry.npmjs.org", "http://127.0.0.1:48737")
    lock.write_bytes(json.dumps(mixed_origin).encode())
    run.call(origin, "install", *entry, reject="invalid archive URL", fast=True)
    lock.write_bytes(original)
    companion = project / "clot.lock"
    companion.write_bytes(b"{}")
    run.call(origin, "install", *entry, reject="unsupported zone companion", fast=True)
    companion.unlink()
    assert mixed.inputs(project) == frozen and os.path.samestat(target, (project / "node_modules").lstat())
    assert run.call(origin, "proof", *entry) == proof
    second = run.work / "public-copy"
    second.mkdir()
    registry.project(fixture, second / "app")
    shared = json.loads(subprocess.check_output(
        [run.cli, "activate-many", "--tracked", *entry, project, second / "app"],
        env=dict(run.env, PATH="/no-programs"), timeout=30))
    assert shared == dict(action="activate-many", total=2, changed=1, target=result["target"])
    assert run.call(second, "proof", *entry) == proof
    assert registry.observe(fixture, run.work, second / "app") == expected
    print("The public project matched the standalone plan, first admission, legacy proof and Node results.")
    return result["target"]


def hold_check(cli, fixture, work):
    """Exercise real leases in the current store. Only the separate scratch test runs collection."""
    run = Experiment(cli, work)
    base, change = work / "base", work / "change"
    original = mixed.generate(fixture, base)
    edited = mixed.generate(fixture, change, edit="lib")
    repo = Linked(base, zone_files(base))
    return exercise(run, None, repo, lambda p: replace_leaf(p, change, name="provider"), original, edited,
                    lambda project, app: mixed.observe(fixture, project, app),
                    10 + len(expected(host())), 4, fixture / "mirror")


def check(cli, fixture, work):
    prepare(fixture)
    registry.seed_cache(fixture, work)
    run = Experiment(cli, work)
    selected = json.loads(subprocess.check_output(
        [run.cli, "select", host(), fixture / "package.json", fixture / "package-lock.json", POLICY],
        env=run.env, timeout=30))
    public, = selected["zones"]
    cases = {}
    for edit in mixed.CASES:
        source, native = mixed.native(fixture, work, edit)
        frozen = mixed.inputs(source)
        if edit == "base":
            seed = sources(source, work / "seed-project")
            repo = Linked(seed, zone_files(seed))
            active, retained, explicit = [repo.create(work / n) for n in ("active", "retained", "explicit")]
            app_lock = frozen["app/package-lock.json"]
        assert frozen["app/package-lock.json"] == app_lock
        for name, sha in FILES.items():
            assert registry.sha(frozen["typescript/" + name]) == sha
        for project in (active, explicit):
            for key, content in frozen.items():
                if (project / key).read_bytes() != content:
                    (project / key).write_bytes(content)
        plan = run.call(active, "plan", fast=True)
        owners = {o["id"]: o for o in plan["product"]["zones"]}
        assert owners["typescript"]["packages"] == public["packages"]
        assert len(plan["evidence"]) == 21 and len(plan["selected"]) == len(expected(host())) + 5
        for name in ("lib", "binding"):
            reader, = (i for i in owners[name]["packages"]["instances"] if i.get("peers"))
            peer, = reader["peers"]
            assert peer["name"] + "@" + peer["version"] == native["app"][name]
        record = run.call(active, "install", "--tracked", "--mirror", fixture / "mirror")
        assert record["route"] == ("tracked" if edit == "opposite" else "nix")
        proof, paths = assert_proof(run, active, record, native, fixture)
        assert proof["observed"] == plan["evidence"] and proof["selected"] == plan["selected"]
        direct = run.call(explicit, "install", "--nix", "--mirror", fixture / "mirror")
        assert direct["target"] == record["target"] and direct["route"] == "nix"
        assert run.call(explicit, "proof") == proof
        independent_eval(run, explicit, direct, fixture / "mirror")
        assert mixed.observe(fixture, explicit, native["app"]) == native
        assert mixed.inputs(active) == mixed.inputs(explicit) == frozen
        assert not run.install(active, fast=True)["changed"]
        if edit == "base":
            base, initial, baseline = proof, paths, native
            sibling = run.install(retained, fast=True)
            assert sibling["target"] == record["target"] and sibling["route"] == "tracked"
            assert run.call(retained, "proof") == proof
        delta = {k for k in initial if paths[k] != initial[k]}
        assert delta == changed(edit), (edit, delta)
        assert (native == baseline) == (not delta)
        assert (record["target"] == base["target"]) == (not delta)
        assert mixed.observe(fixture, retained, baseline["app"]) == baseline
        repo.check(retained)
        additions = {key: paths[key] for key in sorted(delta)}
        cases[edit] = dict(changed=sorted(delta), route=record["route"], target=record["target"],
                           app=native["app"], outputs=additions,
                           paths=[p for p in proof["paths"] if p["path"] in additions.values()])
        print(f"{edit:>10}   {len(delta)}/{len(paths)} new outputs   {record['route']}", file=sys.stderr)
    public_target = standalone(run, fixture, selected, baseline["public"])
    refused = controls(run, retained, fixture, base)
    assert mixed.observe(fixture, retained, baseline["app"]) == baseline
    with TemporaryDirectory() as tmp:
        leases = hold_check(cli, fixture, Path(tmp).resolve())
    assert leases["before"] == base["target"] and leases["after"] == cases["lib"]["target"]
    assert leases["old"] == baseline["app"] and leases["new"] == cases["lib"]["app"]
    assert set(leases["shared"]) == {path for name, path in initial.items() if name not in changed("lib")}
    print("Killed and retried a staged writer, moved the original worktree and released leases independently.")
    return dict(system=host(), cli=str(run.cli), commonLock=registry.sha(app_lock), cases=cases, retention=leases,
                base=base, npm=baseline, labels=initial, refused=refused, standalone=public_target)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit("run unified.py CLI FIXTURE without -O")
    cli, fixture = [Path(x).resolve(strict=True) for x in sys.argv[1:]]
    with TemporaryDirectory() as temp:
        print(json.dumps(check(cli, fixture, Path(temp).resolve()), indent=2))
