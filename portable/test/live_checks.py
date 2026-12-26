"""Compare the packaged workspace CLI with pnpm's actual frozen choices."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess

import live_native as native
from reference import sha
from trials import BLOCK, DAEMON


def call(run, *args, fast=False, reject=None):
    env = dict(run.env, PATH="/no-programs") if fast else run.env
    prefix = BLOCK if fast else DAEMON if env["NIX_REMOTE"] == "daemon" else []
    p = subprocess.run([*prefix, run.cli, *args], capture_output=True, env=env, timeout=240)
    if reject is not None:
        assert p.returncode == 2 and not p.stdout and reject.encode() in p.stderr, (args, p)
        return
    if p.returncode:
        raise RuntimeError(f"{args} failed ({p.returncode}) {p.stderr.decode()[-1600:]}")
    return json.loads(p.stdout)


@contextmanager
def change(path, old, new):
    before = path.read_bytes()
    assert old in before and old != new
    path.write_bytes(before.replace(old, new, 1))
    try:
        yield
    finally:
        path.write_bytes(before)


def plan(run, root, mode, options):
    result = call(run, "plan", root, mode, fast=True)
    product = result["product"]
    spec, = product["workspace"]
    assert spec == dict(mode=mode[2:], reader="reader", peer="provider", anchor=options.get("anchor", "lib"),
                        upstream=sha((root / native.LOCK).read_bytes()),
                        config=sha((root / "pnpm-workspace.yaml").read_bytes()))
    zones = {z["id"]: z for z in product["zones"]}
    assert len(zones) == len(product["zones"]) == 7 + options.get("injected", True)
    assert len(result["evidence"]) == 11 and len(result["selected"]) == 2
    for key, z in zones.items():
        source = root if key == "root" else root / z["origin"]
        if key.startswith("pin-"):
            archive = z["packages"]["archives"][0]
            assert result["selected"][z["origin"] + "/vendor/provider.tgz"] == archive["integrity"]
        else:
            assert z["manifest"] == sha((source / "package.json").read_bytes())
            mutable = mode == "--live" or key == "root"
            assert z["source"] == ("" if mutable else sha((source / "index.js").read_bytes()))
    for owner in native.CONSUMERS:
        edges = {e["name"]: e["target"] for e in zones[owner]["imports"]}
        contextual = options.get("injected", True) and (options.get("dedupe") is False or owner != spec["anchor"])
        target = "ctx-" + owner if contextual else "reader"
        assert edges == dict(reader=target, provider="pin-" + owner)
        context = owner if contextual else spec["anchor"]
        assert zones[target]["imports"] == [dict(owner=target, name="provider", target="pin-" + context)]
        assert zones[target]["origin"] == "reader"
    return result


def invalid(run, root):
    lock = root / native.LOCK
    wrong = b"file:reader(provider@file:binding/vendor/provider.tgz)"
    cases = [
        (lock, wrong, wrong.replace(b"binding", b"lib"), "wrong workspace peer context"),
        (lock, wrong, b"link:../reader", "collapsed"),
        (lock, b"provider: file:binding/", b"provider: file:lib/", "wrong injected snapshot"),
        (lock, b"directory: reader", b"directory: app", "wrong injected directory"),
        (lock, b"link:../lib", b"link:../binding", "wrong workspace link"),
        (lock, b"version: 1.0.1", b"version: 1.0.4", "archive identity"),
        (lock, b"9.0", b"10.0", "expected pnpm"),
        (lock, b"importers:", b"importers: {}\nimporters:", "YAML"),
        (lock, b"snapshots:", b"snapshots:\n  stale: {}", "inventory"),
        (root / "pnpm-workspace.yaml", b"  - reader", b"  - *", "unsupported"),
        (root / "reader/package.json", b"^1.0.0", b"^2.0.0", "incompatible"),
        (root / "reader/package.json", b"../lib/", b"../binding/", "stale"),
        (root / "binding/package.json", b'"injected": true', b'"injected": false', "metadata"),
        (root / "lib/vendor/provider.tgz", b"\x1f\x8b", b"xx", "stale local archive"),
    ]
    for path, old, new, why in cases:
        with change(path, old, new):
            for mode in ("--live", "--frozen"):
                call(run, "plan", root, mode, fast=True, reject=why)
    extras = ["app", "reader"]
    for project in extras:
        vendor = root / project / "vendor"
        vendor.mkdir()
        for mode in ("--live", "--frozen"):
            call(run, "plan", root, mode, fast=True, reject="unexpected workspace vendor")
        vendor.rmdir()
    return 2 * (len(cases) + len(extras))


def planning(run):
    store = run.work / "oracle"
    refused = 0
    cases = [dict(injected=False), {}, dict(anchor="binding"), dict(anchor="binding", patch=11), dict(dedupe=False)]
    for i, options in enumerate(cases):
        root = run.work / f"plan-{i}"
        lock = native.seed(root, store, **options)
        if not options:
            refused = invalid(run, root)
        if options.get("injected") is False:
            # A linked reader sees its own development provider, even with another version in its consumer.
            with change(root / "reader/package.json", b"^1.0.0", b"1.0.0"):
                native.install(root, store)
                assert native.observe(root / "app") == native.expected(injected=False)
                for mode in ("--live", "--frozen"):
                    plan(run, root, mode, options)
        live = plan(run, root, "--live", options)
        frozen = plan(run, root, "--frozen", options)
        native.edit(root / "reader/index.js", "edit")
        edited = plan(run, root, "--live", options)
        assert live["evidence"] != edited["evidence"] and live["product"] == edited["product"]
        assert frozen["product"] != plan(run, root, "--frozen", options)["product"]
        assert (root / native.LOCK).read_bytes() == lock
    assert not any(run.roots.iterdir())
    print(f"{len(cases)} native lock shapes, {refused} invalid plans refused. Live source excluded only from backing.")
    return refused


def frozen(run):
    from linked import Linked, zone_files

    source = run.work / "source"
    native.seed(source, run.work / "store")
    repo = Linked(source, zone_files(source))
    projects = [repo.create(run.work / key) for key in ("left", "right")]
    left, right = projects
    foreign = right / ".clot-ci"
    foreign.mkdir()
    for op in ("install", "proof"):
        call(run, op, right, "--frozen", fast=True, reject="foreign .clot-ci")
        assert foreign.is_dir() and not any(foreign.iterdir())
    foreign.rmdir()
    baseline, repeated = call(run, "install-many", "--frozen", *projects)["installs"]
    assert baseline == repeated and baseline["changed"] and baseline["route"] == "nix"
    expected = baseline["target"]
    app = Path(baseline["app"])
    old = call(run, "proof", right, "--frozen")
    assert len(old["paths"]) == 8 and old["target"] == expected
    pin = ("--expect", expected["root"])
    for path in projects:
        repo.check(path)
        assert not os.path.lexists(path / "node_modules")
        assert os.path.samestat((path / ".clot-ci").lstat(), (run.roots / expected["root"]).lstat())
        assert call(run, "proof", path, "--frozen") == old
        assert native.observe(path / ".clot-ci/@zone/app") == native.expected()
    confirmed = call(run, "install", right, "--frozen", "--nix", *pin)
    assert not confirmed["changed"] and confirmed["target"] == expected
    native.edit(left / "reader/index.js", "experiment")
    call(run, "proof", left, "--frozen", reject="admission")
    call(run, "install", left, "--frozen", *pin, reject="differs")
    assert (left / ".clot-ci").resolve() == app.parents[1]
    assert native.observe(app) == native.expected()
    changed = call(run, "install", left, "--frozen")
    after = call(run, "proof", left, "--frozen")
    assert after["target"] == changed["target"] != expected
    assert native.observe(Path(changed["app"])) == native.expected("experiment")
    reused = {name for name, path in old["outputs"].items() if after["outputs"].get(name) == path}
    assert reused == {"pin-lib", "pin-binding"}
    call(run, "install", left, "--frozen", *pin, fast=True, reject="different frozen snapshot")
    assert call(run, "proof", left, "--frozen") == after
    assert call(run, "proof", right, "--frozen") == old
    before = (left / "app/index.js").read_bytes()
    (left / "app/index.js").write_bytes(before + b"\n")
    call(run, "proof", left, "--frozen", reject="admission")
    call(run, "install", left, "--frozen")
    app_edit = call(run, "proof", left, "--frozen")
    assert {k for k in after["outputs"] if after["outputs"][k] != app_edit["outputs"][k]} == {"root", "app"}
    (left / "app/index.js").write_bytes(before)
    native.edit(left / "reader/index.js", "base")
    restored = call(run, "install", left, "--frozen", *pin, fast=True)
    assert restored["route"] == "tracked" and restored["changed"] and restored["target"] == expected
    assert call(run, "proof", left, "--frozen") == old
    for path in projects:
        repo.check(path)
        path.rename(path.with_suffix(".away"))
    assert native.observe(app) == native.expected()
    print("Frozen app runs without checkout. Two identical pins, two providers retained, two pin mismatches refused.")
    return dict(initial=old, readerEdit=after, entryEdit=app_edit)
