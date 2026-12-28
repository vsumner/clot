"""Check independently resolved sibling projects against full and retained Nix graphs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from fixture import HERE, host
from reference import sha
import zones_reference as npm


class Experiment:
    def __init__(self, cli, work):
        self.cli = cli.resolve(strict=True)
        self.work = work
        self.roots = work / "roots"
        self.roots.mkdir(mode=0o700)
        self.env = dict(os.environ, CLOT_ROOTS=str(self.roots), TMPDIR=str(work))

    def call(self, project, op, *options, reject=None, fast=False):
        env = dict(self.env)
        if fast:
            env["PATH"] = "/no-nix"
        p = subprocess.run([self.cli, op, project / "app", *options], env=env, capture_output=True, timeout=120)
        if reject:
            assert p.returncode == 2 and reject.encode() in p.stderr and not p.stdout, (op, p)
            return
        if p.returncode:
            raise RuntimeError(f"{op} {options} {p.stderr.decode()}")
        return json.loads(p.stdout)

    def install(self, project, mode="--tracked", **opts):
        return self.call(project, "install", mode, **opts)

    def proof(self, project, outcome):
        proof = self.call(project, "proof")
        assert proof["target"] == outcome["target"] and len(proof["paths"]) == 5
        return proof


def sources(source, destination):
    return shutil.copytree(source, destination, ignore=shutil.ignore_patterns("node_modules", ".git"))


def behavior(folder, expected):
    actual = npm.observe(folder)
    assert actual == expected, (actual, expected)
    for zone in ("binding", "lib"):
        owner = folder / "app/node_modules/@zone" / zone
        for name in ("package.json", "index.js"):
            assert (owner / name).read_bytes() == (folder / zone / name).read_bytes()
        assert sorted(x.name for x in (owner / "node_modules").iterdir()) == [expected[zone].split("@")[0]]
    return actual


def packet_for(run, folder, mirror=None):
    product = run.call(folder, "plan")["product"]
    packet = {"plan": json.dumps(product, indent=2) + "\n", "files": {}}
    if mirror is not None:
        packet["registry"] = str(mirror.resolve(strict=True))
    for zone in product["zones"]:
        name = zone["id"]
        d = folder / name
        main = d / ("app.js" if zone["packages"]["adapter"] == "npm-v3-flat" else "index.js")
        packet["files"][name] = dict(manifest=(d / "package.json").read_bytes().decode(),
                                      source=main.read_bytes().decode() if name != product["entry"] else "")
    return packet


def independent_eval(run, folder, result, mirror=None):
    packet = packet_for(run, folder, mirror)
    cmd = ["nix", "--extra-experimental-features", "nix-command", "--option", "allow-import-from-derivation", "false",
           "--option", "substituters", "", "--option", "builders", "", "build", "--offline", "--no-substitute",
           "--no-link", "--json", "--file", HERE / "default.nix", "--arg-from-stdin", "snapshot",
           "--argstr", "mirror", folder, "tree"]
    direct, = json.loads(subprocess.check_output(cmd, env=run.env, input=json.dumps(packet).encode(), timeout=90))
    assert direct["outputs"] == dict(out="/nix/store/" + result["target"]["root"])
    assert direct["drvPath"] == "/nix/store/" + result["target"]["drv"]
    return dict(root=Path(direct["outputs"]["out"]).name, drv=Path(direct["drvPath"]).name)


def altered(a, b):
    return sorted(zone for zone in a if a[zone] != b[zone])


def projected(proof):
    return {name: pin["output"] for name, pin in proof["pins"].items()}


def root_snapshot(path):
    return {k: sha((path / "app" / k).read_bytes()) for k in npm.INPUTS}


def checks(run):
    system = host()
    native = "darwin" if system == "aarch64-darwin" else "linux"
    base = run.work / "base"
    npm.generate(base)
    npm.npm_ci(base)
    expected = npm.observe(base)
    live = sources(base, run.work / "working")
    fresh = sources(base, run.work / "sibling")
    initial = run.install(live, "--nix")
    independent_eval(run, live, initial)
    original = run.proof(live, initial)
    assert run.install(fresh, fast=True) == dict(initial, route="tracked")
    assert run.proof(fresh, initial) == original
    behavior(live, expected)
    assert len(original["observed"]) == 12
    assert [r["key"] for r in original["observed"] if not r["present"]] == [
        "app/clot.lock", "binding/clot.lock", "clot.zones.json", "lib/clot.lock"]
    app = root_snapshot(base)
    report = dict(system=system, app=app, original=original, variants={})
    for edit in ("leaf", "darwin", "linux"):
        owner = "lib" if edit == "leaf" else "binding"
        package = "leaf" if edit == "leaf" else "native-" + edit
        variant = run.work / edit
        npm.generate(variant, **{edit: 1})
        npm.npm_ci(variant)
        wanted = npm.observe(variant)
        assert app == root_snapshot(variant)
        for path in ("package-lock.json", f"vendor/{package}.tgz"):
            shutil.copyfile(variant / owner / path, live / owner / path)
        moved = edit in ("leaf", native)
        tracked = run.install(live, fast=not moved)
        assert tracked["route"] == ("nix" if moved else "tracked")
        assert tracked["changed"] == moved
        evidence = run.proof(live, tracked)
        direct = sources(variant, run.work / ("explicit-" + edit))
        explicit = run.install(direct, "--nix")
        independent_eval(run, direct, explicit)
        assert evidence == run.proof(direct, explicit)
        assert evidence["target"] == explicit["target"]
        changed = altered(projected(original), projected(evidence))
        assert changed == (["app", owner] if moved else [])
        changed_pins = altered(original["pins"], evidence["pins"])
        assert changed_pins == (["app", owner] if moved else [owner])
        if moved:
            assert original["pins"]["app"]["imports"] != evidence["pins"]["app"]["imports"]
        assert behavior(direct, wanted) == behavior(live, wanted)
        behavior(fresh, expected)
        assert root_snapshot(live) == app and not (live / "app/clot.lock").exists()
        report["variants"][edit] = dict(route=tracked["route"], changed=changed, changedPins=changed_pins,
                                          actual=wanted, proof=evidence)
        for path in ("package-lock.json", f"vendor/{package}.tgz"):
            shutil.copyfile(base / owner / path, live / owner / path)
        assert run.install(live, fast=True)["target"] == initial["target"]
    controls(run, live, expected, initial, original)
    return report


def controls(run, live, expected, initial, original):
    link = live / "app/node_modules"
    inode = link.lstat().st_ino

    def unchanged():
        assert link.lstat().st_ino == inode and link.resolve().name == initial["target"]["root"]

    def refused(reason):
        for mode in ("--nix", "--tracked"):
            run.install(live, mode, reject=reason)
            unchanged()

    comp = live / "clot.zones.json"
    rule = dict(version=1, edges=[dict(owner="app", name="@zone/" + n, target=n) for n in ("lib", "binding")])
    comp.write_text(json.dumps(rule))
    same = run.install(live, fast=True)
    assert not same["changed"] and same["target"] == initial["target"]
    valid = run.proof(live, same)
    assert original["pins"] == valid["pins"] and valid["observed"] != original["observed"]
    for owner in ("lib", "binding"):
        scoped = json.loads(subprocess.check_output([run.cli, "plan", live / owner], env=run.env))
        assert len(scoped["product"]["zones"]) == 1 and scoped["product"]["entry"] == owner
    rule["edges"].pop()
    comp.write_text(json.dumps(rule))
    refused("composition conflicts")
    comp.unlink()
    optional = live / "lib/clot.lock"
    optional.write_text("{}")
    refused("unsupported zone companion")
    optional.unlink()
    lock = live / "lib/package-lock.json"
    raw = lock.read_bytes()
    lock.write_bytes(raw + b"\n")
    same = run.install(live, fast=True)
    assert not same["changed"] and same["target"] == initial["target"]
    formatted = run.proof(live, same)
    assert formatted["paths"] == original["paths"] and altered(original["pins"], formatted["pins"]) == ["lib"]
    assert run.install(live, "--nix")["target"] == initial["target"]
    lock.write_bytes(raw)
    unchanged()

    entry = live / "app/package.json"
    data = entry.read_bytes()
    entry.write_bytes(data + b"\n")
    same = run.install(live, fast=True)
    assert not same["changed"] and same["target"] == initial["target"]
    reformatted = run.proof(live, same)
    assert reformatted["paths"] == original["paths"]
    assert altered(original["pins"], reformatted["pins"]) == ["app"]
    assert run.install(live, "--nix")["target"] == initial["target"]
    entry.write_bytes(data)
    unchanged()

    manifest = live / "lib/package.json"
    first = manifest.read_bytes()
    manifest.write_bytes(first + b"\n")
    copied = run.install(live)
    assert altered(projected(original), projected(run.proof(live, copied))) == ["app", "lib"]
    behavior(live, expected)
    manifest.write_bytes(first)
    assert run.install(live, fast=True)["target"] == initial["target"]
    unchanged()
    manifest.write_bytes(first.replace(b"1.0.0", b"2.0.0"))
    refused("stale zone manifest")
    lock.write_bytes(raw.replace(b"1.0.0", b"2.0.0", 2))
    refused("stale producer binding")
    manifest.write_bytes(first)
    lock.write_bytes(raw)
    # The lock and SRI agree on the bytes but the archive declares a different version.
    wrong = json.loads(raw)
    wrong["packages"]["node_modules/leaf"]["version"] = "1.0.1"
    lock.write_text(json.dumps(wrong))
    assert run.call(live, "plan")["product"] != run.call(run.work / "sibling", "plan")["product"]
    refused("package identity mismatch")
    lock.write_bytes(raw)
    archive = live / "lib/vendor/leaf.tgz"
    data = archive.read_bytes()
    archive.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    refused("stale local archive")
    archive.write_bytes(data)
    gone = (live / "lib").rename(live / "missing")
    refused("missing or invalid producer")
    gone.rename(live / "lib")
    assert run.proof(live, initial) == original
    behavior(live, expected)

    source = live / "lib/index.js"
    saved = source.read_bytes()
    source.write_text('module.exports = require("leaf") + "-edit"\n')
    changed = run.install(live)
    changed_proof = run.proof(live, changed)
    assert altered(projected(original), projected(changed_proof)) == ["app", "lib"]
    behavior(live, dict(expected, lib=expected["lib"] + "-edit"))
    source.write_bytes(saved)
    restored = run.install(live, fast=True)
    assert run.proof(live, restored) == original
    behavior(live, expected)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run zones.py CLOT_ZONES without -O")
    with tempfile.TemporaryDirectory() as name:
        print(json.dumps(checks(Experiment(Path(sys.argv[1]), Path(name).resolve())), indent=2))
