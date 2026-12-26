import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import fixture as public
import mixed
import reference as npm
import zones_reference as local

HERE = Path(__file__).parent
PINS = json.loads((HERE / "ts_releases.json").read_bytes())
BASE = "4.10.0"
DEFAULT = (BASE, BASE)
SLOT = "node_modules/get-tsconfig"
SIDES = {"typescript": ("lib", mixed.PUBLIC), "report": ("binding", "branch-report")}
PROJECTS = (*SIDES, "lib", "binding", "spare", "app")
ENTRY = """module.exports = require("esbuild")\n"""
EXTRA = {"@restatedev/restate-sdk", "@restatedev/restate-sdk-core", "zod"}


def package_names(owner):
    return public.expected(public.host()) - (EXTRA if owner == "report" else set())


def release(item, version):
    assert item["version"] == BASE
    if version == BASE:
        return item
    url = f"{public.REGISTRY}get-tsconfig/-/get-tsconfig-{version}.tgz"
    return dict(item, version=version, resolved=url, integrity=PINS[version])


def prepare(fixture, fetch=False):
    public.prepare(fixture, fetch=fetch)
    packages = json.loads((fixture / "package-lock.json").read_bytes())["packages"]
    assert packages["node_modules/tsx"]["dependencies"]["get-tsconfig"] == "^4.7.5"
    files = []
    for version in PINS:
        doc = release(packages[SLOT], version)
        path = npm.tarball(fixture, doc)
        public.pinned_file(path, doc["resolved"], doc["integrity"], fetch)
        audit = public.audit(path, "get-tsconfig", doc)
        assert not any(audit[key] for key in ("bin", "native", "install"))
        files.append(path)
    assert len(set(files)) == len(PINS) == 10
    return files


def write(path, doc):
    path.write_text(json.dumps(doc, indent=2) + "\n")


def author(folder):
    local.execute(folder.parent, folder.name, "npm", "install", "--package-lock-only", *local.FLAGS)


def projects(fixture, root, *, peer=0, opposite=0):
    root.mkdir()
    for index, (owner, (shell, name)) in enumerate(SIDES.items()):
        app = root / owner
        npm.project(fixture, app)
        if owner == "report":
            table = json.loads((app / "package-lock.json").read_bytes())["packages"]
            tools = {n: table["node_modules/" + n]["version"] for n in ("@types/node", "esbuild", "tsx", "typescript")}
            write(app / "package.json", dict(name=name, version="1.0.0", main="app.js", type="commonjs",
                                             devDependencies=tools))
            author(app)
            other = json.loads((app / "package-lock.json").read_bytes())["packages"]
            assert table.keys() - other.keys() == {"node_modules/" + n for n in EXTRA}
            assert other[""] == dict(name=name, version="1.0.0", devDependencies=tools)
            assert all(k == "" or v == table[k] for k, v in other.items())
        (app / "app.js").write_text(ENTRY)
        consumer = root / shell
        (consumer / "vendor").mkdir(parents=True)
        local.archive(consumer, "reader", 0, entry='module.exports = require("provider")\n',
                      peerDependencies={"provider": "^1.0.0"})
        local.archive(consumer, "provider", index if index else peer)
        deps = {name: "file:../" + owner, "reader": "file:vendor/reader.tgz", "provider": "file:vendor/provider.tgz"}
        mixed.package(root, shell, 'module.exports = {engine: require("' + name + '"), peer: require("reader")}',
                      dependencies=deps)
    spare = root / "spare"
    (spare / "vendor").mkdir(parents=True)
    options = {}
    for system, cpu in public.TARGETS.values():
        name = "native-" + system
        local.archive(spare, name, 0 if system == sys.platform else opposite, os=[system], cpu=[cpu])
        options[name] = "file:vendor/" + name + ".tgz"
    mixed.package(root, "spare", 'module.exports = require("native-" + process.platform)', optionalDependencies=options)
    mixed.package(root, "app", 'module.exports = [require("@zone/lib"), require("@zone/binding")]',
                  dependencies={"@zone/" + n: "file:../" + n for n in ("lib", "binding", "spare")})
    for name in ("orders.ts", "report.ts"):
        shutil.copyfile(HERE / name, root / "app" / name)


def variants(seed, work):
    locks = {}
    staging = work / "versions"
    staging.mkdir()
    for owner in SIDES:
        app = staging / owner
        app.mkdir()
        shutil.copyfile(seed / owner / "package.json", app / "package.json")
        path = app / "package-lock.json"
        initial = (seed / owner / path.name).read_bytes()
        locks[owner] = {BASE: initial}
        for version in PINS:
            doc = json.loads(initial)
            table = doc["packages"]
            table[SLOT] = release(table[SLOT], version)
            write(path, doc)
            author(app)
            data = path.read_bytes()
            assert json.loads(data) == doc, "npm changed an entry outside the intended transitive release"
            locks[owner][version] = data
    return locks


def apply(project, locks, versions):
    for owner, version in zip(SIDES, versions, strict=True):
        path = project / owner / "package-lock.json"
        if path.read_bytes() != locks[owner][version]:
            path.write_bytes(locks[owner][version])


def install_native(root):
    for owner in PROJECTS:
        local.execute(root, owner, *npm.NPM_CI)


def producer(root, owner):
    shell, name = SIDES[owner]
    return (root / "app/node_modules/@zone" / shell / "node_modules" / name).resolve(strict=True)


def inventory(modules, names):
    packages = set()
    for entry in modules.iterdir():
        if entry.name == ".package-lock.json":
            assert entry.is_file() and not entry.is_symlink()
        elif entry.name.startswith("@"):
            assert entry.is_dir() and not entry.is_symlink()
            packages.update(entry.name + "/" + item.name for item in entry.iterdir())
        elif entry.name != ".bin":
            packages.add(entry.name)
    assert packages == names, ("unexpected modules", packages ^ names)
    commands = {}
    for name in names:
        package = modules / name
        bins = json.loads((package / "package.json").read_bytes()).get("bin", {})
        if isinstance(bins, str):
            bins = {name.split("/")[-1]: bins}
        for command, relative in bins.items():
            assert command not in commands
            commands[command] = (package / relative).resolve(strict=True)
    folder = modules / ".bin"
    assert {f.name for f in folder.iterdir()} == set(commands) == {"esbuild", "tsc", "tsserver", "tsx"}, "unexpected commands"
    for name, target in commands.items():
        assert (folder / name).resolve(strict=True) == target and os.access(target, os.X_OK), "wrong executable " + name


def observe(fixture, root, locks, versions=DEFAULT, *, peer=0, edited=False, orders=None):
    packages = {}
    for owner, version in zip(SIDES, versions, strict=True):
        target = producer(root, owner)
        assert (target / "app.js").read_text() == ENTRY
        assert (target / "package.json").read_bytes() == (root / owner / "package.json").read_bytes()
        table = json.loads(locks[owner][version])["packages"]
        packages[owner] = npm.compare_files(fixture, target, table, package_names(owner))
        inventory(target / "node_modules", package_names(owner))
    for file in ("orders.ts", "report.ts"):
        trusted = (HERE / file).read_bytes()
        if edited and file == "orders.ts":
            trusted = trusted.replace(b"price: 12", b"price: 14")
        assert (root / "app" / file).read_bytes() == trusted
    js = (HERE / "two_apps.cjs").read_text()
    for order in (("lib", "binding"), ("binding", "lib")):
        record = json.loads(local.execute(root, "app", "node", "-e", js, *order))
        assert record["lib"] == [versions[0], f"provider@1.0.{peer}", 48 if edited else 42]
        assert record["binding"] == [versions[1], "provider@1.0.1", "2 invoices"]
        assert record["spare"] == "native-" + sys.platform + "@1.0.0"
        if orders is not None:
            orders["/".join(order)] = record
    return dict(payload=packages, result=record)


def wrong_layout(root):
    modules = root / "report/node_modules"
    tsc = modules / ".bin/tsc"
    for name, destination, reason in (
        ("zod", root / "typescript/node_modules/zod", "unexpected modules"),
        (".bin/alias", tsc, "unexpected commands"),
        (".bin/tsc", modules / ".bin/tsserver", "wrong executable"),
    ):
        path = modules / name
        saved = path.rename(root / "saved-command") if path == tsc else None
        try:
            path.symlink_to(destination)
            try:
                inventory(modules, package_names("report"))
            except AssertionError as error:
                assert reason in str(error), error
            else:
                raise AssertionError("missed bad layout " + name)
        finally:
            path.unlink(missing_ok=True)
            if saved:
                saved.rename(path)


def collapsed_engine(root):
    target = root / "report/node_modules/esbuild"
    saved = target.rename(target.with_name("saved-engine"))
    try:
        target.symlink_to(root / "typescript/node_modules/esbuild")
        js = (HERE / "two_apps.cjs").read_text()
        try:
            local.execute(root, "app", "node", "-e", js, "lib", "binding")
        except RuntimeError as error:
            assert "collapsed engine" in str(error), error
        else:
            raise AssertionError("module alias escaped the native comparison")
    finally:
        target.unlink(missing_ok=True)
        saved.replace(target)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run two_apps.py FIXTURE without -O")
    fixture = Path(sys.argv[1]).resolve(strict=True)
    with TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        npm.seed_cache(fixture, work, prepare(fixture))
        source = work / "native"
        projects(fixture, source)
        locks = variants(source, work)
        first, *_, last = PINS
        for pair in (DEFAULT, (first, BASE), (BASE, last)):
            apply(source, locks, pair)
            frozen = mixed.inputs(source)
            install_native(source)
            print(observe(fixture, source, locks, pair)["result"], flush=True)
            assert mixed.inputs(source) == frozen
            if pair == DEFAULT:
                collapsed_engine(source)
                print("The native control rejected a shared esbuild cache entry.")
