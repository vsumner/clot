"""Counterexample to sharing a peer-dependent instance by archive alone."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from zones import Experiment, sources
import zones_reference as npm


def graph(root, patch):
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
            npm.archive(home, "provider", patch if zone == "binding" else 0)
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
    expected = dict(lib="provider@1.0.0", binding=f"provider@1.0.{patch}")
    assert npm.observe(root) == expected
    return files, expected


def check(cli, work):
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
    run = Experiment(cli, work)
    for folder in (first, second):
        frozen = sources(folder, folder.with_name(folder.name + "-candidate"))
        run.call(frozen, "plan", fast=True, reject="unsupported fields")
        for mode in ("--tracked", "--nix"):
            run.install(frozen, mode, fast=True, reject="unsupported fields")
        assert not os.path.lexists(frozen / "app/node_modules") and not list(run.roots.iterdir())
        assert npm.inputs(frozen) == npm.inputs(folder)
    print("One reader archive, two peer providers. Sharing its realpath resolved the wrong provider.")
    print("Hard-linked files in separate directories matched both peers. Only the binding lock and archive changed.")
    print("Six unsupported operations refused before publishing or calling Nix.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run peer_context.py ZONES without -O")
    with TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]), Path(tmp).resolve())
