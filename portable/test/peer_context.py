"""Verify frozen direct peers against scripts-off npm and a deliberately collapsed reader."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from zones import Experiment, independent_eval, sources
import zones_reference as npm


PROBE = r"""
const {createRequire} = require("node:module")
const assert = require("node:assert/strict")
const result = {}
const readers = new Set(), providers = new Set()
for (const id of process.argv.slice(1)) {
    const name = "@zone/" + id
    const load = createRequire(require.resolve(name))
    const reader = load.resolve("reader")
    const provider = load.resolve("provider")
    assert.equal(createRequire(reader).resolve("provider"), provider)
    result[id] = require(name)
    assert.equal(result[id], load("provider"))
    assert.equal(result[id], load("reader"))
    readers.add(require.cache[reader])
    providers.add(require.cache[provider])
}
assert.equal(readers.size, 2)
assert.equal(providers.size, 2)
console.log(JSON.stringify(result))
"""


def resolve(root, expected):
    for order in (("lib", "binding"), ("binding", "lib")):
        observed = json.loads(npm.execute(root, "app", "node", "-e", PROBE, *order))
        assert observed == expected
    return observed


def builtin(root, reader, provider):
    app = root / "app"
    (app / "vendor").mkdir(parents=True)
    npm.archive(app, reader, 0, entry=f'module.exports = require("{provider}")\n',
                peerDependencies={provider: "^1.0.0"})
    npm.archive(app, provider, 0)
    deps = {name: f"file:vendor/{name}.tgz" for name in (reader, provider)}
    package = dict(name="@zone/app", version="1.0.0", private=True, dependencies=deps)
    (app / "package.json").write_text(json.dumps(package, indent=2) + "\n")
    npm.execute(root, "app", "npm", "install", "--package-lock-only", *npm.FLAGS)
    npm.execute(root, "app", "npm", "ci", *npm.FLAGS)
    assert (app / "node_modules/path/package.json").is_file()
    assert npm.execute(root, "app", "node", "-p", "require.resolve('path')") == "path"
    assert npm.execute(root, "app", "node", "-p", f"require('{reader}') === require('node:path')") == "true"


def builtins(run, work):
    for reader, provider in (("reader", "path"), ("path", "provider")):
        source = work / ("builtin-" + reader)
        builtin(source, reader, provider)
        project = sources(source, work / ("blocked-" + reader))
        for mode in ("--nix", "--tracked"):
            run.install(project, mode, fast=True, reject="shadows a Node builtin")
            assert not os.path.lexists(project / "app/node_modules")
    assert not list(run.roots.iterdir())


def graph(root, patch, variant=False):
    root.mkdir()
    for zone in npm.ZONES:
        home = root / zone
        home.mkdir()
        if zone == "app":
            deps = {"@zone/lib": "file:../lib", "@zone/binding": "file:../binding"}
            entry = 'module.exports = {lib: require("@zone/lib"), binding: require("@zone/binding")}\n'
        else:
            (home / "vendor").mkdir()
            npm.archive(home, "reader", 0, entry='module.exports = require("provider")\n',
                        peerDependencies={"provider": "^1.0.0"})
            alternate = 'module.exports = "alternate"\n' if variant and zone == "binding" else None
            npm.archive(home, "provider", patch if zone == "binding" else 0, entry=alternate)
            deps = {"reader": "file:vendor/reader.tgz", "provider": "file:vendor/provider.tgz"}
            entry = 'module.exports = require("reader")\n'
        package = dict(name="@zone/" + zone, version="1.0.0", private=True, dependencies=deps)
        (home / "package.json").write_text(json.dumps(package, indent=2) + "\n")
        (home / "index.js").write_text(entry)
        npm.execute(root, zone, "npm", "install", "--package-lock-only", *npm.FLAGS)
    files = npm.inputs(root)
    readers = [json.loads(files[zone, "package-lock.json"])["packages"]["node_modules/reader"]
               for zone in ("lib", "binding")]
    assert readers[0] == readers[1] and readers[0]["peerDependencies"] == {"provider": "^1.0.0"}
    assert (root / "lib/vendor/reader.tgz").read_bytes() == (root / "binding/vendor/reader.tgz").read_bytes()
    npm.npm_ci(root)
    expected = dict(lib="provider@1.0.0", binding="alternate" if variant else f"provider@1.0.{patch}")
    resolve(root, expected)
    return files, expected


def counterexample(work):
    first, second = work / "one", work / "two"
    before, old = graph(first, 1)
    after, new = graph(second, 2)
    assert {key for key in before if before[key] != after[key]} == {("binding", "package-lock.json")}
    archives = {p.relative_to(first) for p in first.glob("*/vendor/*.tgz")}
    assert len(archives) == 4
    changed = {p for p in archives if (first / p).read_bytes() != (second / p).read_bytes()}
    assert changed == {Path("binding/vendor/provider.tgz")}
    assert old["lib"] == new["lib"] and old["binding"] != new["binding"]
    # Simulate a shared realpath without changing any archive, lock or provider.
    reader = first / "binding/node_modules/reader"
    saved = reader.with_name("unused")
    reader.rename(saved)
    other = first / "lib/node_modules/reader"
    reader.symlink_to(other)
    actual = npm.observe(first)
    assert actual == dict(lib=old["lib"], binding=old["lib"]) and actual != old
    reader.unlink()
    # Sharing the files while retaining a separate package directory preserves lookup.
    reader.mkdir()
    assert {p.name for p in other.iterdir()} == {"package.json", "index.js"}
    for file in other.iterdir():
        assert file.read_bytes() == (saved / file.name).read_bytes()
        os.link(file, reader / file.name)
        assert file.samefile(reader / file.name)
    assert reader.resolve() != other.resolve()
    assert npm.observe(first) == old and npm.observe(second) == new
    assert npm.inputs(first) == before and npm.inputs(second) == after
    resolve(first, old)
    print("A shared reader directory resolved the wrong provider. Separate directories with shared files matched npm.",
          file=sys.stderr)
    return (first, old), (second, new)


def nix(run, *args):
    cmd = ["nix", "--offline", "--extra-experimental-features", "nix-command", "--option", "substituters", "",
           "--option", "builders", "", *args]
    return subprocess.check_output(cmd, env=run.env, timeout=90)


def check_sources(run, readers):
    info = json.loads(nix(run, "path-info", "--json", "--json-format", "1", *readers))
    recipes = json.loads(nix(run, "derivation", "show", *(info[r]["deriver"] for r in readers)))
    sources = set()
    records = recipes.get("derivations", recipes)
    assert len(records) == len(readers)
    for recipe in records.values():
        env = recipe["env"]
        path = Path(env["out"])
        assert str(path) in readers
        files = Path(env["source"]).parent
        assert files.name.endswith("-clot-peer-source-reader-1.0.0")
        assert Path(env["manifest"]) == files / "package.json"
        for name in ("package.json", "index.js"):
            assert not (path / name).is_symlink() and (path / name).read_bytes() == (files / name).read_bytes()
        sources.add(str(files))
    source, = sources
    nix(run, "store", "verify", source)
    row = json.loads(nix(run, "path-info", "--json", "--json-format", "1", source))[source]
    assert not row["references"] and row["deriver"].endswith("-clot-peer-source-reader-1.0.0.drv")
    return dict(path=source, drv=row["deriver"], narHash=row["narHash"])


def payloads(project, oracle):
    for owner in ("lib", "binding"):
        deps = project / "app/node_modules/@zone" / owner / "node_modules"
        for package in ("reader", "provider"):
            actual = deps / package
            expected = oracle / owner / "node_modules" / package
            assert {p.name for p in expected.iterdir()} == {"index.js", "package.json"}
            assert {p.name for p in actual.iterdir()} == {"index.js", "package.json"} | (
                {"node_modules"} if package == "reader" else set())
            for p in expected.iterdir():
                assert (actual / p.name).read_bytes() == p.read_bytes()


def realized(run, project, expected, result):
    proof = run.call(project, "proof")
    assert result["target"] == proof["target"]
    paths = {row["path"]: row for row in proof["paths"]}
    assert len(paths) == 7
    readers, providers = [], []
    for owner in ("lib", "binding"):
        deps = project / "app/node_modules/@zone" / owner / "node_modules"
        reader, provider = (os.readlink(deps / k) for k in ("reader", "provider"))
        assert paths[reader]["references"] == [provider] and not paths[provider]["references"]
        assert os.readlink(Path(reader) / "node_modules/provider") == provider
        readers.append(reader)
        providers.append(provider)
    assert len(set(readers)) == len(set(providers)) == 2
    return dict(proof=proof, actual=resolve(project, expected), readers=readers, providers=providers)


def refusals(run, project, expected):
    lock = project / "lib/package-lock.json"
    raw = lock.read_bytes()
    key = "node_modules/reader"
    link = project / "app/node_modules"
    held = link.lstat()
    state = {p.name: p.lstat().st_ino for p in run.roots.iterdir()}

    def reject(doc, reason, *, during_build=False):
        lock.write_text(json.dumps(doc))
        try:
            for mode in ("--nix", "--tracked"):
                run.install(project, mode, fast=not during_build, reject=reason)
                assert os.path.samestat(held, link.lstat())
                assert {p.name: p.lstat().st_ino for p in run.roots.iterdir()} == state
        finally:
            lock.write_bytes(raw)

    for declarations, reason in (({"missing": "^1.0.0"}, "missing direct peer"),
                                 ({"reader": "^1.0.0"}, "chained or cyclic"),
                                 ({"provider": "^2.0.0"}, "incompatible peer range"),
                                 ({"provider": "*"}, "incompatible peer range"),
                                 ({"provider": "1.0.0", "extra": "1.0.0"}, "one mandatory peer")):
        doc = json.loads(raw)
        doc["packages"][key]["peerDependencies"] = declarations
        reject(doc, reason)
    doc = json.loads(raw)
    doc["packages"][key]["peerDependenciesMeta"] = {"provider": {"optional": True}}
    reject(doc, "unsupported fields")
    doc = json.loads(raw)
    doc["packages"]["node_modules/provider"]["peerDependencies"] = {"reader": "1.0.0"}
    reject(doc, "chained or cyclic")
    doc = json.loads(raw)
    doc["packages"][key]["peerDependencies"]["provider"] = "1.0.0"
    reject(doc, "nix refused", during_build=True)

    archive = project / "lib/vendor/reader.tgz"
    saved = archive.read_bytes()
    try:
        npm.archive(project / "lib", "reader", 0, peerDependencies={"provider": "^1.0.0"},
                    dependencies={"extra": "1.0.0"})
        reject(json.loads(raw), "stale local archive")
        doc = json.loads(raw)
        digest = base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
        doc["packages"][key]["integrity"] = "sha512-" + digest
        reject(doc, "nix refused", during_build=True)
    finally:
        archive.write_bytes(saved)
    resolve(project, expected)


def check(cli, work):
    (initial, old), (edit, new) = counterexample(work)
    run = Experiment(cli, work)
    builtins(run, work)
    live = sources(initial, work / "current")
    held = sources(initial, work / "kept")
    original = run.install(live, "--nix")
    independent_eval(run, live, original)
    base = realized(run, live, old, original)
    payloads(live, initial)
    assert run.install(held, fast=True) == dict(original, route="tracked")
    assert realized(run, held, old, original) == base
    refusals(run, live, old)
    cases = {"original": base}
    for key in ("edit", "alternate", "identical"):
        variant, expected = edit, new
        if key != "edit":
            variant = work / key
            _, expected = graph(variant, 0, variant=key == "alternate")
        for name in ("package-lock.json", "vendor/provider.tgz"):
            shutil.copyfile(variant / "binding" / name, live / "binding" / name)
        assert npm.inputs(live) == npm.inputs(variant)
        changed = run.install(live)
        assert changed["route"] == "nix" and changed["changed"]
        independent_eval(run, live, changed)
        actual = realized(run, live, expected, changed)
        payloads(live, variant)
        direct = sources(variant, work / ("direct-" + key))
        assert realized(run, direct, expected, run.install(direct, "--nix")) == actual
        assert actual["proof"]["pins"]["app"]["upstream"] == base["proof"]["pins"]["app"]["upstream"]
        fixed = {base["proof"]["pins"]["lib"]["output"], base["readers"][0], base["providers"][0]}
        before = {p["path"]: p for p in base["proof"]["paths"]}
        after = {p["path"]: p for p in actual["proof"]["paths"]}
        assert before.keys() & after.keys() == fixed and all(before[p] == after[p] for p in fixed)
        hashes = {after[p]["narHash"] for p in actual["providers"]}
        assert len(hashes) == (1 if key == "identical" else 2)
        assert realized(run, held, old, original) == base
        cases[key] = actual
    for name in ("package-lock.json", "vendor/provider.tgz"):
        shutil.copyfile(initial / "binding" / name, live / "binding" / name)
    reverted = run.install(live, fast=True)
    assert reverted["route"] == "tracked" and realized(run, live, old, reverted) == base
    readers = sorted({p for case in cases.values() for p in case["readers"]})
    assert len(readers) == 5
    shared = check_sources(run, readers)
    return dict(system=base["proof"]["target"]["system"], source=shared, cases=cases)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run peer_context.py ZONES without -O")
    with TemporaryDirectory() as tmp:
        print(json.dumps(check(Path(sys.argv[1]), Path(tmp).resolve()), indent=2))
