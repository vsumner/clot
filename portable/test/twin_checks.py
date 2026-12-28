import json
import os
import shutil
import sys

from fixture import host
import explanations
import group_inputs
from linked import Linked, git, zone_files
import mixed
import reference as npm
import two_apps as apps
from zones import Experiment, independent_eval, sources


def labels(root, proof):
    tree = (root / "app/node_modules").resolve(strict=True)
    assert tree.name == proof["target"]["root"]
    result = {"app": str(tree)}
    for owner, (shell, _) in apps.SIDES.items():
        path = (tree / "@zone" / shell).resolve(strict=True)
        result[shell] = str(path)
        for name in ("provider", "reader"):
            result[shell + "/" + name] = str((path / "node_modules" / name).resolve(strict=True))
        path = apps.producer(root, owner)
        result[owner] = str(path)
        for name in apps.package_names(owner):
            result[owner + "/" + name] = str((path / "node_modules" / name).resolve(strict=True))
    spare = (tree / "@zone/spare").resolve(strict=True)
    result["spare"] = str(spare)
    native = "native-" + sys.platform
    result["spare/" + native] = str((spare / "node_modules" / native).resolve(strict=True))
    assert all(result[key] == pin["output"] for key, pin in proof["pins"].items())
    assert len(result) == len(proof["paths"]) == 11 + sum(len(apps.package_names(k)) for k in apps.SIDES)
    assert set(result.values()) == {item["path"] for item in proof["paths"]}
    return dict(sorted(result.items()))


def changes(versions):
    delta = set()
    for name, version in zip(apps.SIDES, versions, strict=True):
        if version != apps.BASE:
            delta.update(("app", apps.SIDES[name][0], name, name + "/get-tsconfig", name + "/tsx"))
    return delta


def proof_of(run, project, record):
    proof = run.call(project, "proof")
    assert proof["target"] == record["target"]
    plan = run.call(project, "plan", fast=True)
    assert proof["observed"] == plan["evidence"] and proof["selected"] == plan["selected"]
    graph = (project / "app/node_modules/.clot-plan.json").read_bytes()
    assert json.loads(graph) == plan["product"] and npm.sha(graph) == record["target"]["plan_sha256"]
    return proof, labels(project, proof)


def unchanged(run, live, base, fixture):
    link = live / "app/node_modules"
    active = link.lstat()
    roots = {p.name: p.lstat().st_ino for p in run.roots.iterdir()}

    def refuse(path, data, reason):
        original = path.read_bytes() if path.exists() else None
        path.write_bytes(data)
        try:
            for mode in ("--tracked", "--nix"):
                run.call(live, "install", mode, "--mirror", fixture / "mirror", reject=reason)
                assert os.path.samestat(active, link.lstat())
                assert {p.name: p.lstat().st_ino for p in run.roots.iterdir()} == roots
        finally:
            if original is None:
                path.unlink()
            else:
                path.write_bytes(original)
    for owner in apps.SIDES:
        path = live / owner / "package-lock.json"
        stale = json.loads(path.read_bytes())
        stale["packages"][""]["devDependencies"]["tsx"] = "4.19.2"
        refuse(path, json.dumps(stale).encode(), "stale producer binding")
        refuse(path.parent / "clot.lock", b"{}", "unsupported zone companion")
    refuse(live / "binding/vendor/provider.tgz", b"bad", "stale local archive")
    path = live / "report/package-lock.json"
    for problem in ("version", "range", "selector"):
        bad = json.loads(path.read_bytes())
        table = bad["packages"]
        config = table[apps.SLOT]
        if problem == "version":
            config["version"] = "4.10.1"
            config["resolved"] = config["resolved"].replace("4.10.0", "4.10.1")
        elif problem == "range":
            config["dependencies"]["resolve-pkg-maps"] = "1.0.0"
        else:
            other = "linux-x64" if sys.platform == "darwin" else "darwin-arm64"
            table["node_modules/@esbuild/" + other]["os"] = ["!" + sys.platform]
        refuse(path, json.dumps(bad).encode(), "conflicting declarations for one archive")
    assert run.call(live, "proof") == base


def check(cli, fixture, work):
    npm.seed_cache(fixture, work, apps.prepare(fixture))
    run = Experiment(cli, work)
    source = work / "source"
    apps.projects(fixture, source)
    locks = apps.variants(source, work)
    native = sources(source, work / "native")
    repo = Linked(source, zone_files(source))
    if git(source, "branch", "--show-current") != b"main":
        git(source, "branch", "-m", "main")
    live, retained = (repo.create(work / key) for key in ("current", "original"))
    first, *_, last = apps.PINS
    summary = {}
    for action, pair in (("base", apps.DEFAULT), ("left", (first, apps.BASE)), ("right", (apps.BASE, last)),
                         ("both", (first, last)), ("restore", apps.DEFAULT)):
        for root in (live, native):
            apps.apply(root, locks, pair)
        frozen = mixed.inputs(live)
        apps.install_native(native)
        expected = apps.observe(fixture, native, locks, pair)
        record = run.call(live, "install", "--mirror", fixture / "mirror", fast=action == "restore")
        assert record["changed"] and record["route"] == ("tracked" if action == "restore" else "nix")
        proof, paths = proof_of(run, live, record)
        independent_eval(run, live, record, fixture / "mirror")
        assert apps.observe(fixture, live, locks, pair) == expected
        assert mixed.inputs(native) == mixed.inputs(live) == frozen
        if action == "base":
            base, initial = proof, paths
            apps.collapsed_engine(native)
            apps.wrong_layout(native)
            same = run.install(retained, fast=True)
            assert same["target"] == record["target"] == run.install(source, fast=True)["target"]
        if action == "left":
            group_inputs.pins(run, live, source, fixture)
        explanations.check(run, live, source, paths, initial, pair)
        assert run.call(retained, "proof") == base
        delta = {k for k in paths if paths[k] != initial[k]}
        assert delta == changes(pair)
        summary[action] = dict(pair=pair, changed=sorted(delta), target=record["target"], node=expected["result"])
        print(action, pair, len(delta), "changed paths of", len(paths), record["route"], flush=True)

    assert proof == base
    unchanged(run, live, base, fixture)
    group_inputs.frames(run, source, base["target"])
    explanations.refusals(run, live, source, repo)
    order = live / "app/orders.ts"
    order.write_bytes(order.read_bytes().replace(b"price: 12", b"price: 14"))
    assert not run.install(live, fast=True)["changed"] and run.call(live, "proof") == base
    assert not explanations.query(run, live, "diff", "main")["changed"]
    edited = apps.observe(fixture, live, locks, edited=True)
    assert edited["result"]["lib"][-1] == 48
    repo.check(retained)
    assert apps.observe(fixture, retained, locks)["result"]["lib"][-1] == 42

    changed = work / "other"
    apps.projects(fixture, changed, peer=2, opposite=1)
    off = "native-" + ("linux" if sys.platform == "darwin" else "darwin")
    for name in ("package-lock.json", f"vendor/{off}.tgz"):
        shutil.copyfile(changed / "spare" / name, live / "spare" / name)
    assert not run.install(live, fast=True)["changed"]
    offproof = run.call(live, "proof")
    assert not explanations.query(run, live, "diff", "main")["changed"]
    assert offproof["target"] == base["target"] and offproof["observed"] != base["observed"]
    for name in ("package-lock.json", "vendor/provider.tgz"):
        shutil.copyfile(changed / "lib" / name, live / "lib" / name)
    apps.install_native(changed)
    npm_peer = apps.observe(fixture, changed, locks, peer=2)
    shutil.copyfile(source / "app/orders.ts", order)
    peer = run.call(live, "install", "--mirror", fixture / "mirror")
    peer_proof, current = proof_of(run, live, peer)
    delta = {k for k in current if current[k] != initial[k]}
    assert delta == {"app", "lib", "lib/reader", "lib/provider"}
    difference = explanations.query(run, live, "diff", "main")
    assert {r["id"] for r in difference["changed"]} == delta
    assert {r["id"] for r in difference["changed"] if r["archiveChanged"]} == {"lib/provider"}
    assert apps.observe(fixture, live, locks, peer=2) == npm_peer
    assert run.call(retained, "proof") == base
    print("Source and off-platform edits kept the entire tree. A peer edit changed only four paths.")
    return dict(system=host(), cases=summary, labels=initial, peer=peer_proof["target"], checks=16)
