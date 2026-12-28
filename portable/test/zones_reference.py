"""Synthetic, offline npm oracle for three separately locked sibling projects."""
import gzip
import hashlib
import io
import json
import platform
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory

from reference import execute as run

ZONES = ("lib", "binding", "app")
INPUTS = ("package.json", "package-lock.json")
FLAGS = ("--offline", "--ignore-scripts", "--no-audit", "--no-fund")


def execute(directory, zone, *cmd):
    return run(directory.resolve().parent, directory / zone, *cmd)


def archive(zone, name, patch, *, entry=None, **selectors):
    if type(patch) is not int or patch < 0:
        raise ValueError("expected a nonnegative patch number")
    version = f"1.0.{patch}"
    package = dict(name=name, version=version, **selectors)
    files = {"package.json": json.dumps(package), "index.js": entry or f'module.exports = "{name}@{version}"\n'}
    with (zone / "vendor" / (name + ".tgz")).open("wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=9, mtime=0) as zipped:
            with tarfile.open(fileobj=zipped, mode="w", format=tarfile.USTAR_FORMAT) as tar:
                for path, text in files.items():
                    data = text.encode()
                    info = tarfile.TarInfo("package/" + path)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))


def generate(directory, leaf=0, darwin=0, linux=0):
    """Use a fresh directory. All three package-lock files are authored by npm."""
    directory.mkdir(exist_ok=True)
    if any(directory.iterdir()):
        raise ValueError("fixture directory must be empty")
    for zone in ZONES:
        (directory / zone).mkdir()
    lib, binding, app = (directory / name for name in ZONES)
    for zone in (lib, binding):
        (zone / "vendor").mkdir()
    archive(lib, "leaf", leaf)
    archive(binding, "native-darwin", darwin, os=["darwin"], cpu=["arm64"])
    archive(binding, "native-linux", linux, os=["linux"], cpu=["x64"])
    roots = {
        "lib": {"dependencies": {"leaf": "file:vendor/leaf.tgz"}},
        "binding": {"optionalDependencies": {
            "native-darwin": "file:vendor/native-darwin.tgz", "native-linux": "file:vendor/native-linux.tgz"}},
        "app": {"dependencies": {"@zone/lib": "file:../lib", "@zone/binding": "file:../binding"}},
    }
    (lib / "index.js").write_text('module.exports = require("leaf")\n')
    (binding / "index.js").write_text('module.exports = require("native-" + process.platform)\n')
    (app / "index.js").write_text('module.exports = {lib: require("@zone/lib"), binding: require("@zone/binding")}\n')
    for zone in ZONES:
        package = dict(name="@zone/" + zone, version="1.0.0", private=True, **roots[zone])
        (directory / zone / "package.json").write_text(json.dumps(package, indent=2) + "\n")
        execute(directory, zone, "npm", "install", "--package-lock-only", *FLAGS)
        assert json.loads((directory / zone / "package-lock.json").read_bytes())["lockfileVersion"] == 3


def inputs(directory):
    return {(zone, name): (directory / zone / name).read_bytes() for zone in ZONES for name in INPUTS}


def npm_ci(directory, zones=ZONES):
    frozen = inputs(directory)
    for zone in zones:
        execute(directory, zone, "npm", "ci", *FLAGS)
    assert frozen == inputs(directory)


def observe(directory):
    return json.loads(execute(directory, "app", "node", "-e", 'console.log(JSON.stringify(require(".")))'))


def reference(work):
    host = {("darwin", "arm64"): "darwin", ("linux", "x86_64"): "linux"}[sys.platform, platform.machine()]
    initial = dict(lib="leaf@1.0.0", binding=f"native-{host}@1.0.0")
    with TemporaryDirectory(dir=work) as tmp:
        root = Path(tmp)
        generate(root)
        frozen = inputs(root)
        npm_ci(root, ("app",))
        try:
            observe(root)
        except RuntimeError as error:
            assert "MODULE_NOT_FOUND" in str(error)
        else:
            raise AssertionError("app-only ci unexpectedly provided the missing producer dependencies")

        npm_ci(root)
        assert observe(root) == initial
        for owner in ("lib", "binding"):
            assert (root / "app/node_modules/@zone" / owner).samefile(root / owner)
        report = {"app": {k: hashlib.sha256(frozen["app", k]).hexdigest() for k in INPUTS},
                  "appFirst": "MODULE_NOT_FOUND", "base": initial}
        for edit in ("leaf", "darwin", "linux"):
            owner = "lib" if edit == "leaf" else "binding"
            package = "leaf" if edit == "leaf" else "native-" + edit
            with TemporaryDirectory(dir=work) as tmp:
                variant = Path(tmp)
                generate(variant, **{edit: 1})
                delta = {k for k, v in inputs(variant).items() if frozen[k] != v}
                assert delta == {(owner, "package-lock.json")}
                npm_ci(variant)
                installed = variant / "binding/node_modules"
                assert {p.name for p in installed.glob("native-*")} == {"native-" + host}
                expected = initial.copy()
                if edit in ("leaf", host):
                    expected[owner] = package + "@1.0.1"
                assert observe(variant) == expected

                # Replace the producer inputs under a fully installed, otherwise unchanged app.
                paths = [Path(owner) / "package-lock.json", Path(owner) / "vendor" / (package + ".tgz")]
                saved = {p: (root / p).read_bytes() for p in paths}
                for p in paths:
                    (root / p).write_bytes((variant / p).read_bytes())
                npm_ci(root, ("app",))
                stale = observe(root)
                assert stale == initial
                npm_ci(root, (owner,))
                refreshed = observe(root)
                assert refreshed == expected
                report[edit] = dict(afterAppCi=stale, afterOwnerCi=refreshed,
                                    ownerLock=hashlib.sha256((root / paths[0]).read_bytes()).hexdigest())
                for p, data in saved.items():
                    (root / p).write_bytes(data)
                npm_ci(root, (owner,))
                assert observe(root) == initial
        p = root / "lib/package.json"
        data = json.loads(p.read_bytes())
        data["version"] = "2.0.0"
        p.write_text(json.dumps(data, indent=2) + "\n")
        npm_ci(root, ("app", "lib"))
        assert json.loads((root / "app/package-lock.json").read_bytes())["packages"]["../lib"]["version"] == "1.0.0"
        assert json.loads((root / "lib/package-lock.json").read_bytes())["packages"][""]["version"] == "1.0.0"
        report["staleProducerAcceptedByNpm"] = True
        return report


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run zones_reference.py ISOLATED_WORK_DIR without -O")
    print(json.dumps(reference(Path(sys.argv[1]).resolve(strict=True)), indent=2))
