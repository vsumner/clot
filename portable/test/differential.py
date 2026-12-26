"""Compare the offline Blood selector CLI with npm's own platform and version predicates."""
import base64
import hashlib
import itertools
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

MAC, LINUX = "aarch64-darwin", "x86_64-linux"
TARGETS = {MAC: dict(os="darwin", cpu="arm64"), LINUX: dict(os="linux", cpu="x64")}
PREFIX = "node_modules/"
ORACLE = """
const npm = require("node:module").createRequire(require("node:fs").realpathSync(process.argv[1]));
require("node:assert/strict").equal(npm("../package.json").version, "11.21.3");
const {checkPlatform} = npm("../node_modules/npm-install-checks");
const {satisfies} = npm("../node_modules/semver");
const {targets, tables, ranges} = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
function allowed(pkg, env) {
  try { checkPlatform(pkg, false, {...env, libc: "unused"}); return true; }
  catch (e) { if (e.code !== "EBADPLATFORM") throw e; return false; }
}
for (const table of tables) for (const p of Object.values(table)) {
  for (const deps of [p.dependencies, p.devDependencies, p.optionalDependencies])
    for (const [name, spec] of Object.entries(deps ?? {}))
      if (!satisfies(table["node_modules/" + name].version, spec)) throw Error(name + " " + spec);
}
const selected = tables.map(table => Object.fromEntries(Object.entries(targets).map(([system, env]) =>
  [system, Object.keys(table).filter(k => k && allowed(table[k], env)).sort()])));
console.log(JSON.stringify({selected, matches: ranges.map(([v,s]) => satisfies(v,s))}));
"""


def project(version="1.0.0", spec="1.0.0"):
    manifest = dict(name="sample", version="1.0.0", dependencies={"dep": spec})
    packages = {"": manifest, PREFIX + "dep": package("dep", version)}
    return manifest, dict(name="sample", version="1.0.0", lockfileVersion=3, requires=True, packages=packages)


def package(name, version, **extra):
    # Synthetic identities only. No archive acquisition or package execution.
    digest = hashlib.sha512((name + "@" + version).encode()).digest()
    return dict(version=version, integrity="sha512-" + base64.b64encode(digest).decode(),
                resolved=f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz", **extra)


def matrix():
    def lists(a, b):
        return [[], [a], [b], ["any"], ["!" + a], ["!" + b], ["!any"], [a, "!" + a],
                ["!" + b, b], ["any", b], ["!" + a, "!" + b]]

    manifest, lock = project()
    leaves = lock["packages"][PREFIX + "dep"]["optionalDependencies"] = {}
    for i, (os, cpu) in enumerate(itertools.product(lists("darwin", "linux"), lists("arm64", "x64"))):
        name = f"@native/p{i}"
        leaves[name] = "1.0.0"
        lock["packages"][PREFIX + name] = package(name, "1.0.0", optional=True, os=os, cpu=cpu)
    return manifest, lock


def expected(system, manifest, packages, layout):
    def pins(obj, key):
        return [dict(name=k, spec=v) for k, v in sorted(obj.get(key, {}).items())]

    archives, instances = [], []
    for path in layout:
        p = packages[path]
        deps, extras = pins(p, "dependencies"), pins(p, "optionalDependencies")
        links = sorted(PREFIX + pin["name"] for pin in deps + extras if PREFIX + pin["name"] in layout)
        bins = [dict(name=k, path=v) for k, v in sorted(p.get("bin", {}).items())]
        archives.append(dict(name=path[len(PREFIX):], version=p["version"], integrity=p["integrity"]))
        instances.append(dict(id=path, archive=p["integrity"], dependencies=deps, optionalDependencies=extras,
                              os=p.get("os", []), cpu=p.get("cpu", []), bins=bins, links=links))
    return dict(schema=2, adapter="npm-v3-flat", system=system, archives=archives, instances=instances,
                layout=layout, dependencies=pins(manifest, "dependencies"), devDependencies=pins(manifest, "devDependencies"))


def run(cli, fixture, policy, work):
    original = [fixture / "package.json", fixture / "package-lock.json", policy]
    manifest, lock, cfg = [json.loads(path.read_bytes()) for path in original]
    bare = dict(cfg, requiredOptional={MAC: [], LINUX: []})
    generated = matrix()
    versions = "0.0.0 0.0.1 0.0.2 0.1.0 0.1.2 0.2.1 1.0.0 1.1.1 1.2.0 2.0.0".split()
    specs = "0.0.1 ^0.0.0 ^0.0.1 ^0.1.0 ^0.1.1 ~0.0.0 ~0.1.2 ^1.1 ^1.1.0 ~1.1.1 1.1.1".split()
    ranges = list(itertools.product(versions, specs))
    tables = [lock["packages"], generated[1]["packages"]]
    assert subprocess.check_output(["node", "--version"], text=True).strip() == "v26.15.1"
    oracle = json.loads(subprocess.check_output(
        ["node", "-e", ORACLE, shutil.which("npm")], timeout=15,
        input=json.dumps(dict(targets=TARGETS, tables=tables, ranges=ranges)).encode()))

    rejected = 0

    def check(label, system, root, data, config, layout=None, files=None):
        nonlocal rejected
        if files is None:
            files = [work / f for f in ("package.json", "package-lock.json", "policy.json")]
            for path, obj in zip(files, (root, data, config)):
                path.write_text(json.dumps(obj))
        proc = subprocess.run([cli, "select", system, *files], capture_output=True, timeout=10)
        if layout is None:
            assert proc.returncode == 2 and not proc.stdout and proc.stderr.startswith(b"clot:"), (
                label, proc.returncode, proc.stderr)
            rejected += 1
        else:
            assert proc.returncode == 0, (label, proc.stderr)
            product = json.loads(proc.stdout)
            zone, = product["zones"]
            result = zone["packages"]
            assert product == dict(version=2, system=system, entry="root", zones=[
                dict(id="root", name=root["name"], manifest="", source="", imports=[], packages=result, policy="")
            ])
            want = expected(system, root, data["packages"], layout)
            assert result.keys() == want.keys(), (label, system, result.keys())
            for key, value in want.items():
                assert result[key] == value, (label, system, key)

    real, synthetic = oracle["selected"]
    for system in TARGETS:
        check("Restate", system, manifest, lock, cfg, real[system], original)
        check("selectors", system, *generated, bare, synthetic[system])
    for (version, spec), match in zip(ranges, oracle["matches"], strict=True):
        check((version, spec), MAC, *project(version, spec), bare, [PREFIX + "dep"] if match else None)

    negative_ranges = rejected
    off_target = "@esbuild/linux-x64"
    extras = lock["packages"][PREFIX + "esbuild"]["optionalDependencies"]
    failures = [
        ("zod", dict(os=["linux"])), ("zod", dict(cpu=["!arm64"])), ("zod", dict(dev=True)),
        ("zod", dict(optional=True)), ("zod", dict(dependencies={"zod": "^4.3"})),
        ("zod", dict(bin={"tsx": "cmd"})), ("zod", dict(bin={"cmd": "../outside"})),
        ("zod", dict(peerDependencies={})), ("zod", dict(resolved="file:local.tgz")),
        ("zod", dict(integrity="sha512-" + "a" * 88)),
        ("zod", dict(dependencies={"@restatedev/restate-sdk": "0.1.0"})),
        ("fsevents", dict(os=["linux"])), ("fsevents", dict(optional=False)),
        (off_target, dict(os="linux")), (off_target, dict(cpu=[None])),
        (off_target, dict(cpu=["!!x64"])), (off_target, dict(os=["linux", "linux"])),
        ("fsevents", dict(dependencies={"zod": "^4.3"})),
        (off_target, dict(libc=["musl"])), (off_target, dict(optional=False)),
        ("esbuild", dict(optionalDependencies={**extras, off_target: "0.25.4"})),
        ("tsx", dict(dependencies={"esbuild": "~0.25.0"})),  # now unreachable get-tsconfig
        ("zod", None), (off_target, None),  # even excluded leaves must be locked
    ]
    for name, changes in failures:
        entries = lock["packages"].copy()
        path = PREFIX + name
        if changes is None:
            del entries[path]
        else:
            entries[path] = {**entries[path], **changes}
        check((name, changes), MAC, manifest, dict(lock, packages=entries), cfg)
    for option in [dict(scripts="allow"), dict(includeDev=False), dict(requiredOptional={MAC: [], LINUX: ["../bad"]}),
                   dict(requiredOptional={MAC: ["zod"], LINUX: []}), dict(requiredOptional={MAC: ["missing"], LINUX: []})]:
        check(option, MAC, manifest, lock, {**cfg, **option})
    reserved, reserved_lock = project()
    reserved["dependencies"] = {"favicon.ico": "1.0.0"}
    reserved_lock["packages"] = {"": reserved, PREFIX + "favicon.ico": package("favicon.ico", "1.0.0")}
    check("reserved npm name", MAC, reserved, reserved_lock, bare)
    check("unsupported target", "aarch64-linux", manifest, lock, cfg)
    check("stale manifest", MAC, dict(manifest, dependencies={}), lock, cfg)
    check("unsupported spec", MAC, *project("1.0.0", ">=1.0.0"), bare)
    print(f"Restate {len(real[MAC])}/{len(real[LINUX])} packages, {len(tables[1])-2} selector pairs x 2 targets, "
          f"{sum(oracle['matches'])}/{len(ranges)} ranges satisfy, {rejected - negative_ranges} rejection controls passed")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 4:
        raise SystemExit("run differential.py CORE FIXTURE POLICY without -O")
    core, inputs, config = map(Path, sys.argv[1:])
    with tempfile.TemporaryDirectory() as workdir:
        run(core, inputs, config, Path(workdir))
