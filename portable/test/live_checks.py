"""Compare the packaged workspace CLI with pnpm's actual frozen choices."""
from contextlib import contextmanager
import json
import subprocess

import live_native as native
from reference import sha
from trials import BLOCK, DAEMON


def call(run, *args, fast=False, reject=None):
    env = dict(run.env, PATH="/no-programs") if fast else run.env
    prefix = BLOCK if fast or env["NIX_REMOTE"] != "daemon" else DAEMON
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
    return 2 * len(cases)


def planning(run):
    store = run.work / "oracle"
    refused = 0
    cases = [dict(injected=False), {}, dict(anchor="binding"), dict(anchor="binding", patch=11), dict(dedupe=False)]
    for i, options in enumerate(cases):
        root = run.work / f"plan-{i}"
        lock = native.seed(root, store, **options)
        if not options:
            refused = invalid(run, root)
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
