"""A real npm workspace boundary. Each sibling keeps its own frozen v3 lock."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from fixture import FILES, TARGETS, host, prepare
from linked import zone_files
import peer_context as peer
import reference as registry
import zones_reference as npm

PUBLIC = "restate-ts-template"
OWNERS = ("lib", "binding", "spare", "typescript")
CASES = ("base", *OWNERS, "opposite")
PROBE = """
const assert = require("node:assert/strict")
const {createRequire} = require("node:module")
const app = require(".")
const producer = createRequire(require.resolve("restate-ts-template/package.json"))
assert.equal(app.engine, producer("esbuild"))
const {code, warnings} = app.engine.transformSync("const x: number = 42; export {x}",
  { loader: "ts", target: "es2020", format: "esm" })
app.engine.stop()
assert.deepEqual(warnings, [])
console.log(JSON.stringify({tag: app.tag, code, version: app.engine.version,
                          lib: app.lib, binding: app.binding, spare: app.spare}))
"""


def name(owner):
    return PUBLIC if owner == "typescript" else "@zone/" + owner


def package(root, owner, entry, **deps):
    home = root / owner
    home.mkdir(exist_ok=True)
    manifest = dict(name=name(owner), version="1.0.0", private=True, **deps)
    (home / "package.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (home / "index.js").write_text(entry + "\n")
    npm.execute(root, owner, "npm", "install", "--package-lock-only", *npm.FLAGS)


def generate(fixture, root, *, edit="base", patch=0):
    assert edit in CASES and type(patch) is int and patch >= 0
    root.mkdir()
    public = root / "typescript"
    registry.project(fixture, public)
    tag = "edited" if edit == "typescript" else "initial"
    (public / "app.js").write_text(f'module.exports = {{tag: "{tag}", engine: require("esbuild")}}\n')
    for index, owner in enumerate(("lib", "binding")):
        zone = root / owner
        (zone / "vendor").mkdir(parents=True)
        npm.archive(zone, "reader", 0, entry='module.exports = require("provider")\n',
                    peerDependencies={"provider": "^1.0.0"})
        npm.archive(zone, "provider", patch + index + 2 * (edit == owner))
        package(root, owner, 'module.exports = require("reader")',
                dependencies={k: f"file:vendor/{k}.tgz" for k in ("reader", "provider")})
    spare = root / "spare"
    (spare / "vendor").mkdir(parents=True)
    options = {}
    for platform, cpu in TARGETS.values():
        item = "native-" + platform
        changed = edit == ("spare" if platform == sys.platform else "opposite")
        npm.archive(spare, item, patch + int(changed), os=[platform], cpu=[cpu])
        options[item] = f"file:vendor/{item}.tgz"
    package(root, "spare", 'module.exports = require("native-" + process.platform)', optionalDependencies=options)
    package(root, "app", 'module.exports = {...require("restate-ts-template"), lib: require("@zone/lib"), '
            'binding: require("@zone/binding"), spare: require("@zone/spare")}',
            dependencies={name(owner): "file:../" + owner for owner in OWNERS})
    table = json.loads((root / "app/package-lock.json").read_bytes())["packages"]
    public_root = json.loads((public / "package-lock.json").read_bytes())["packages"][""]
    assert table["../typescript"] == public_root
    for owner in OWNERS:
        assert table["node_modules/" + name(owner)] == dict(resolved="../" + owner, link=True)
    return dict(tag=tag, lib=f"provider@1.0.{patch + 2 * (edit == 'lib')}",
                binding=f"provider@1.0.{patch + 1 + 2 * (edit == 'binding')}",
                spare=f"native-{sys.platform}@1.0.{patch + (edit == 'spare')}",
                version="0.25.5", code="const x = 42;\nexport {\n  x\n};\n")


def inputs(root):
    return {str(p): (root / p).read_bytes() for p in zone_files(root)}


def public_dir(root):
    return (root / "app/node_modules" / PUBLIC).resolve(strict=True)


def observe(fixture, root, expected):
    for owner in OWNERS:
        runtime = (root / "app/node_modules" / name(owner)).resolve(strict=True)
        for source in ("package.json", "app.js" if owner == "typescript" else "index.js"):
            assert (runtime / source).read_bytes() == (root / owner / source).read_bytes()
    # Check the pinned payloads before requiring any public packages.
    public = registry.observe(fixture, root.parent, root / "typescript", runtime=public_dir(root))
    pairs = peer.resolve(root, {key: expected[key] for key in ("lib", "binding")})
    app = json.loads(npm.execute(root, "app", "node", "-e", PROBE))
    assert app == expected, (app, expected)
    return dict(app=app, peers=pairs, public=public)


def install_native(root):
    for owner in (*OWNERS, "app"):
        npm.execute(root, owner, *registry.NPM_CI)


def native(fixture, work, edit="base", patch=0):
    root = work / ("native-" + edit)
    expected = generate(fixture, root, edit=edit, patch=patch)
    frozen = inputs(root)
    install_native(root)
    assert inputs(root) == frozen
    return root, observe(fixture, root, expected)


def matrix(fixture, work):
    prepare(fixture)
    registry.seed_cache(fixture, work)
    rows = {}
    for edit in CASES:
        root, result = native(fixture, work, edit)
        current = inputs(root)
        if edit == "base":
            original = current
            try:
                peer.resolve(root, dict(lib=result["app"]["lib"], binding=result["app"]["lib"]))
            except AssertionError:
                pass
            else:
                raise AssertionError("the independent oracle missed a crossed provider")
        assert original.keys() == current.keys()
        delta = sorted(k for k, v in original.items() if v != current[k])
        if edit == "base":
            assert delta == []
        elif edit == "typescript":
            assert delta == ["typescript/app.js"]
        else:
            owner = "spare" if edit == "opposite" else edit
            assert len(delta) == 2 and delta[0] == owner + "/package-lock.json" and delta[1].endswith(".tgz")
        assert all(registry.sha(current["typescript/" + k]) == value for k, value in FILES.items())
        rows[edit] = dict(files=delta, app=result["app"], lock=registry.sha(current["app/package-lock.json"]))
        if edit != "base":
            assert (rows["base"]["app"] == result["app"]) == (edit == "opposite")
    assert len({v["lock"] for v in rows.values()}) == 1
    return dict(system=host(), rows=rows, packages=len(result["public"]["packages"]))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run mixed.py PUBLIC_FIXTURE without -O")
    with TemporaryDirectory() as temp:
        print(json.dumps(matrix(Path(sys.argv[1]).resolve(), Path(temp).resolve()), indent=2))
