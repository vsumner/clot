"""Independent, scripts-off checks of unmodeled files and owner identity."""
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from fixture import prepare
import mixed
import reference as registry
from zones import Experiment, sources
import zones_reference as npm


def siblings(fixture, work):
    native = work / "siblings"
    expected = mixed.generate(fixture, native)
    producer = native / "typescript"
    (producer / "tag.json").write_text('"initial"\n')
    script = producer / "app.js"
    script.write_text(script.read_text().replace('"initial"', 'require("./tag.json")'))
    copy = sources(native, work / "sibling-copy")
    mixed.install_native(native)
    assert mixed.observe(fixture, native, expected)["app"] == expected
    return copy


def owners(fixture, work, *, registry_packages):
    native = work / ("double" if registry_packages else "vendored")
    native.mkdir()
    for key, owner in (("first", "lib"), ("second", "binding")):
        if registry_packages:
            registry.project(fixture, native / key)
            (native / key / "app.js").write_text('module.exports = require("esbuild")\n')
            name = mixed.PUBLIC
            spec = "file:../" + key
            npm.execute(native, key, *registry.NPM_CI)
            registry.observe(fixture, work, native / key)
        else:
            name = "plain"
            (native / owner / "vendor").mkdir(parents=True)
            npm.archive(native / owner, name, 0, entry="module.exports = {}\n")
            spec = "file:vendor/plain.tgz"
        mixed.package(native, owner, f'module.exports = require("{name}")', dependencies={name: spec})
        npm.execute(native, owner, *registry.NPM_CI)
    mixed.package(native, "app", 'module.exports = require("@zone/lib") === require("@zone/binding")',
                  dependencies={"@zone/lib": "file:../lib", "@zone/binding": "file:../binding"})
    npm.execute(native, "app", *registry.NPM_CI)
    assert npm.execute(native, "app", "node", "-p", 'require(".")') == "false"
    return sources(native, work / (native.name + "-copy"))

def check(cli, fixture):
    prepare(fixture)
    with TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        registry.seed_cache(fixture, work)
        run = Experiment(cli, work)
        for root, reason in ((siblings(fixture, work), "unsupported producer files"),
                             (owners(fixture, work, registry_packages=True), "multiple registry producers")):
            run.call(root, "plan", reject=reason)
            for mode in ("--nix", "--tracked"):
                run.call(root, "install", mode, "--mirror", fixture / "mirror", reject=reason)
            assert not list(run.roots.iterdir()) and not (root / "app/node_modules").is_symlink()
        root = owners(fixture, work, registry_packages=False)
        record = run.install(root)
        proof = run.call(root, "proof")
        assert proof["target"] == record["target"] and len(proof["paths"]) == 5
        assert npm.execute(root, "app", "node", "-p", 'require(".")') == "false"
        assert not run.install(root, fast=True)["changed"]
    print("Independent CommonJS objects matched npm. Extra producer files and a second registry owner were refused.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit("run identities.py CLI FIXTURE without -O")
    check(*[Path(x).resolve(strict=True) for x in sys.argv[1:]])
