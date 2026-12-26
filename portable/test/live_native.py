"""Native pnpm workspace oracle, with local providers and no registry or lifecycle scripts."""
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from fixture import ROOT
from formats import ORACLE
from reference import sha
from trials import BLOCK
from zones_reference import archive

TOOLS = ROOT / ".clot/references/bin"
PATH = f"{TOOLS}:/usr/bin:/bin"
CONSUMERS = ("lib", "binding")
LOCK = "pnpm-lock.yaml"
PROBE = r"""
const assert = require("node:assert/strict")
const {createRequire} = require("node:module")
const {realpathSync} = require("node:fs")
const result = {}, readers = {}, providers = {}, peers = {}
for (const key of process.argv.slice(1)) {
    const name = "@zone/" + key
    const consumer = createRequire(require.resolve(name))
    assert.throws(() => consumer.resolve("@zone/app"), {code: "MODULE_NOT_FOUND"})
    const value = require(name)
    const reader = createRequire(consumer.resolve("reader"))
    assert.equal(value.own, consumer("provider"))
    assert.equal(value.reader, consumer("reader"))
    assert.equal(value.reader.peer, reader("provider"))
    readers[key] = realpathSync(consumer.resolve("reader"))
    providers[key] = realpathSync(consumer.resolve("provider"))
    peers[key] = realpathSync(reader.resolve("provider"))
    result[key] = {own: value.own, peer: value.reader.peer, edit: value.reader.edit}
}
const app = require(".")
assert.equal(app[0], require("@zone/lib"))
assert.equal(app[1], require("@zone/binding"))
assert.notEqual(providers.lib, providers.binding)
result.sameReader = app[0].reader === app[1].reader
assert.equal(result.sameReader, readers.lib === readers.binding)
for (const key of Object.keys(peers)) {
    assert(Object.values(providers).includes(peers[key]), "foreign reader provider")
    if (!result.sameReader) assert.equal(peers[key], providers[key])
}
console.log(JSON.stringify(result))
"""


def _pnpm(root, store, *, frozen):
    store = store.resolve()
    home = store / "home"
    env = ORACLE.environment(home)
    env.update(PATH=PATH, TMPDIR=str(home), PNPM_HOME=str(home / "pnpm"), npm_config_offline="true",
               pnpm_config_manage_package_manager_versions="false")
    flags = ["--frozen-lockfile"] if frozen else ["--lockfile-only", "--no-frozen-lockfile"]
    ORACLE.run([*BLOCK, TOOLS / "pnpm", "install", "--offline", "--ignore-scripts", "--ignore-pnpmfile",
                "--store-dir", store, *flags], root, env)


def edit(path, marker):
    path.write_text('module.exports = {edit: ' + json.dumps(marker) + ', peer: require("provider")}\n')


def versions(patch):
    values = patch if isinstance(patch, tuple) else (patch, patch + 1)
    return zip(CONSUMERS, values, strict=True)


def seed(root, store, *, anchor="lib", patch=0, injected=True, dedupe=None):
    """Resolve synthetic inputs once. Return the exact v9 lock without installing."""
    root.mkdir(exist_ok=True)
    assert not any(root.iterdir()) and anchor in CONSUMERS
    config = "packages:\n  - app\n  - lib\n  - binding\n  - reader\nautoInstallPeers: false\n"
    if dedupe is not None:
        config += f"dedupeInjectedDeps: {str(dedupe).lower()}\n"
    (root / "pnpm-workspace.yaml").write_text(config)

    def package(folder, name, **fields):
        folder.mkdir(exist_ok=True)
        manifest = dict(name=name, version="1.0.0", private=True, **fields)
        (folder / "package.json").write_text(json.dumps(manifest, indent=2) + "\n")

    package(root, "root")
    package(root / "app", "@zone/app", dependencies={"@zone/lib": "workspace:*", "@zone/binding": "workspace:*"})
    (root / "app/index.js").write_text('module.exports = [require("@zone/lib"), require("@zone/binding")]\n')
    package(root / "reader", "reader", peerDependencies={"provider": "^1.0.0"},
            devDependencies={"provider": f"file:../{anchor}/vendor/provider.tgz"})
    edit(root / "reader/index.js", "base")
    meta = {"dependenciesMeta": {"reader": {"injected": True}}} if injected else {}
    for owner, version in versions(patch):
        folder = root / owner
        package(folder, "@zone/" + owner, dependencies={"reader": "workspace:*", "provider": "file:vendor/provider.tgz"},
                **meta)
        (folder / "vendor").mkdir()
        archive(folder, "provider", version, entry=f'module.exports="provider@1.0.{version}"\n')
        (folder / "index.js").write_text('module.exports = {own: require("provider"), reader: require("reader")}\n')
    _pnpm(root, store, frozen=False)
    lock = (root / LOCK).read_bytes()
    assert lock.startswith(b"lockfileVersion: '9.0'") and not any(root.rglob("node_modules"))
    return lock


def install(root, store):
    before = (root / LOCK).read_bytes()
    try:
        _pnpm(root, store, frozen=True)
    finally:
        assert (root / LOCK).read_bytes() == before


def observe(app):
    """Read an app directory twice, with fresh Node processes and reversed consumer order."""
    env = dict(PATH=PATH, HOME="/dev/null")
    first, second = [json.loads(ORACLE.run([*BLOCK, TOOLS / "node", "-e", PROBE, *order], app, env))
                     for order in (CONSUMERS, CONSUMERS[::-1])]
    assert first == second
    return first


def expected(marker="base", *, anchor="lib", patch=0, injected=True, dedupe=None, stale=None):
    providers = {k: f"provider@1.0.{v}" for k, v in versions(patch)}
    result = dict(sameReader=not injected)
    for key, own in providers.items():
        contextual = injected and (dedupe is False or key != anchor)
        result[key] = dict(own=own, peer=own if contextual else providers[anchor],
                           edit=stale if contextual and stale is not None else marker)
    return result


def _refuse(check, message):
    try:
        check()
    except RuntimeError as error:
        assert message in str(error), error
    else:
        raise AssertionError(f"expected refusal: {message}")


def _controls(root, twin, store):
    # A reader from a different checkout can have the right values but the wrong provider path.
    peer = "binding/node_modules/reader"
    link = twin / peer
    saved = link.with_name("original")
    link.rename(saved)
    link.symlink_to((root / peer).resolve())
    try:
        _refuse(lambda: observe(twin / "app"), "foreign reader provider")
    finally:
        link.unlink()
        saved.rename(link)
    edit(root / "reader/index.js", "left")
    assert observe(root / "app") == expected("left")
    assert observe(twin / "app") == expected("rename")

    outdated = "ERR_PNPM_OUTDATED_LOCKFILE"
    for name, change, reason in (
        ("binding/package.json", lambda data: data.replace(b'"injected": true', b'"injected": false'), outdated),
        ("reader/package.json", lambda data: data.replace(b"^1.0.0", b"^2.0.0"), outdated),
        ("reader/package.json", lambda data: data.replace(b"../lib/", b"../binding/"), outdated),
        ("binding/vendor/provider.tgz", lambda data: data + b"\0", "ERR_PNPM_TARBALL_INTEGRITY"),
    ):
        path = twin / name
        raw = path.read_bytes()
        try:
            path.write_bytes(change(raw))
            _refuse(lambda: install(twin, store), reason)
        finally:
            path.write_bytes(raw)
    install(twin, store)
    assert observe(twin / "app") == expected("rename")


def reference(work):
    """Exercise fresh links, contextual hardlinks, editor replacement, refresh and frozen controls."""
    store, twin = work / "store", work / "twin"
    versions = {name: ORACLE.run([*BLOCK, TOOLS / name, "--version"], work, dict(PATH=PATH, HOME=str(work)))
                for name in ("pnpm", "node")}
    assert versions["pnpm"] == "12.9.0"
    locks = {}
    for name, options in (
        ("linked", dict(injected=False)), ("mixed", {}), ("separate", dict(dedupe=False)),
        ("reverse", dict(anchor="binding")), ("other", dict(anchor="binding", patch=11)),
    ):
        root = work / name
        lock = seed(root, store, **options)
        locks[name] = sha(lock)
        if name == "mixed":
            shutil.copytree(root, twin)
        source = root / "reader/index.js"
        install(root, store)
        assert observe(root / "app") == expected(**options)
        for key in CONSUMERS:
            reader = root / key / "node_modules/reader/index.js"
            assert source.samefile(reader)
            context = f"file:reader(provider@file:{key}/vendor/provider.tgz)".encode()
            assert lock.count(context) == (0 if source.resolve() == reader.resolve() else 2)
        edit(source, "write")
        assert observe(root / "app") == expected("write", **options)
        temporary = source.with_suffix(".new")
        edit(temporary, "rename")
        temporary.replace(source)
        assert observe(root / "app") == expected("rename", stale="write", **options)
        install(root, store)
        assert observe(root / "app") == expected("rename", **options)
        assert (root / LOCK).read_bytes() == lock
        if name == "mixed":
            edit(twin / "reader/index.js", "rename")
            install(twin, store)
            assert (twin / LOCK).read_bytes() == lock and observe(twin / "app") == expected("rename")
            _controls(root, twin, store)
    return dict(versions=versions, locks=locks)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run live_native.py without -O")
    with TemporaryDirectory() as tmp:
        print(json.dumps(reference(Path(tmp).resolve()), indent=2))
