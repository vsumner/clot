"""A scripts-off Floating UI production filter and its focused TypeScript build inputs."""
import base64
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory

from fixture import REGISTRY, ROOT, pinned_file
from linked import git
from ts_fixture import MIRROR, identity, sha

REPO = "https://github.com/floating-ui/floating-ui.git"
REV = "267c995f139f2beabf9d38a2e3c5fa2f02ddaddd"
TREE = "6a9f6b0e9bf1fa867b0179aaed9fb779166cec16"
LOCK = "3a84863a5d66be4cabb6d208f92831c74eb65a40abfba56ddfd5ebfc7ee3e61c"
INVENTORY = "470d21304d9e72c08040615daa882c4944da99b2e3ccb218f9f49aa678d8173c"
LAB = ROOT / ".lab/depth"
UPSTREAM = LAB / "floating.git"
PACKAGES = ("core", "dom", "utils")
EDGES = {"core": ["utils"], "dom": ["core", "utils"], "utils": []}
PINS = {
    "@types/node": ("20.10.6", "sha512-Vac8H+NlRNNlAmDfGUP7b5h/KA+AtWIzuXy0E6OyP8f1tCLYAtPvKRRDJjAPqhpCb0t6U2j7/xqAuLEebW2kiw=="),
    "typescript": ("5.6.3", "sha512-hjcS1mhfuyi4WW8IWtjP7brDrG2cuDZukyrYrSauoXGNgx0S7zceP07adYkJycEr56BOUTNPzbInooiN3fn1qw=="),
    "undici-types": ("5.26.5", "sha512-JlCMO+ehdEIKqlFxk6IfVoAUVmgz7cU7zD/h9XZ0qzeosSHmUJVOzSQvvYSYWXkFXC+IfLKSIffhv0sVZup6pA=="),
    "pnpm": ("9.6.0", "sha512-ONxvuo26NbOTQLlwARLC/h4S8QsXE0cVpKqYzPe7A152/Zgc8Ls4TfqY+NavVIHCvvL0Jmokv6IMNOtxR84LXg=="),
}


def encode(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode()


def identifier(files):
    return identity({key: sha(value) for key, value in files.items()})


def upstream(fetch):
    if fetch and not UPSTREAM.exists():
        LAB.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=LAB) as temp:
            repo = Path(temp) / "source.git"
            git(Path(temp), "init", "--bare", "--template=", repo)
            git(repo, "-c", "http.followRedirects=false", "fetch", "--depth=1", "--no-tags",
                "--no-recurse-submodules", REPO, REV + ":refs/heads/pinned")
            git(repo, "fsck", "--strict")
            assert git(repo, "rev-parse", "pinned^{tree}").decode() == TREE
            repo.rename(UPSTREAM)
    assert not UPSTREAM.is_symlink() and git(UPSTREAM, "rev-parse", "pinned").decode() == REV
    assert git(UPSTREAM, "rev-parse", "pinned^{tree}").decode() == TREE
    wanted = ["LICENSE", "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml",
              "config/tsconfig.base.json", "config/package.json"]
    wanted.extend(f"packages/{p}/{k}" for p in PACKAGES for k in ("package.json", "tsconfig.lib.json", "src"))
    with tarfile.open(fileobj=io.BytesIO(git(UPSTREAM, "archive", REV, "--", *wanted))) as archive:
        assert all(p.isfile() or p.isdir() for p in archive)
        raw = {p.name: archive.extractfile(p).read() for p in archive if p.isfile()}
    assert len(raw) == 56 and identifier(raw) == INVENTORY and sha(raw["pnpm-lock.yaml"]) == LOCK
    return raw


def tarball(name):
    return f"{name}/-/{name.split('/')[-1]}-{PINS[name][0]}.tgz"


def reviewed(name, path):
    counts = {"pnpm": 880, "typescript": 121, "@types/node": 125, "undici-types": 35}
    prefix = "node/" if name == "@types/node" else "package/"
    files = {}
    with tarfile.open(path, "r:gz") as archive:
        assert len(archive.getmembers()) == counts[name] and sum(m.size for m in archive) < 100 << 20
        for member in archive:
            assert member.isfile() or member.isdir()
            if member.isdir():
                continue
            key = member.name.removeprefix(prefix)
            assert member.name.startswith(prefix) and not set(key.split("/")) & {"", "..", "."} and key not in files
            if key.endswith(".node"):
                assert name == "pnpm" and key.startswith("dist/reflink.")
                continue
            files[key] = archive.extractfile(member).read()
    meta = json.loads(files["package.json"])
    assert meta["name"] == name and meta["version"] == PINS[name][0]
    assert not (meta.get("scripts", {}).keys() & {"preinstall", "postinstall", "install"})
    assert meta.get("dependencies", {}) == ({"undici-types": "~5.26.4"} if name == "@types/node" else {})
    return files


def prepare(fetch=False):
    raw = upstream(fetch)
    if fetch:
        MIRROR.mkdir(parents=True, exist_ok=True)
    archives = {}
    for name, (version, sri) in PINS.items():
        if name == "pnpm":
            assert json.loads(raw["package.json"])["packageManager"] == f"pnpm@{version}"
            dest = LAB / f"pnpm-{version}.tgz"
        else:
            assert sri.encode() in raw["pnpm-lock.yaml"]
            dest = MIRROR / (base64.b64decode(sri[7:], validate=True).hex() + ".tgz")
        pinned_file(dest, REGISTRY + tarball(name), sri, fetch)
        if fetch:
            reviewed(name, dest)
        archives[name] = dest
    return raw, archives


def stanza(section, key):
    start = f"  {key}:\n"
    lines = [line for line in section.split("\n\n") if line.startswith(start) or line == start.rstrip() + " {}"]
    only, = lines
    return only


def selected_lock(raw):
    assert sha(raw) == LOCK
    # Only cut exact records out of this already pinned document. Never parse arbitrary YAML here.
    imports, tail = raw.decode().split("\npackages:\n")
    packages, snapshots = tail.split("\nsnapshots:\n")
    head, root = imports.split("\n  .:\n", 1)
    parts = [head, "  .:\n    devDependencies:"]
    for key in ("'@types/node'", "typescript"):
        item = "\n      " + key + ":"
        base = root.split("\n\n", 1)[0]
        assert base.count(item) == 1
        parts.append(item[1:] + "\n".join(base.split(item)[1].splitlines()[:3]))
    for name in PACKAGES:
        section = stanza(imports, "packages/" + name).split("\n    devDependencies:", 1)[0]
        parts.append("\n" + section + (" {}" if not EDGES[name] else ""))
    keys = ("'@types/node@20.10.6'", "typescript@5.6.3", "undici-types@5.26.5")
    for label, section in (("packages", packages), ("snapshots", snapshots)):
        parts.append(f"\n{label}:")
        parts.extend("\n" + stanza(section.strip("\n"), k) for k in keys)
    return ("\n".join(parts) + "\n").encode()


def project(deps):
    refs = [dict(path="../" + k) for k in sorted(deps)]
    return encode(dict(extends="../../tsconfig.base.json", compilerOptions=dict(rootDir="./src", outDir="./dist"),
                       references=refs, include=["./src"], exclude=["node_modules", "**/*.spec.ts"]))


def solution(names):
    return encode(dict(extends="./tsconfig.base.json", files=[],
                       references=[dict(path="./packages/" + m) for m in sorted(names)]))


def member(name, version, deps, subpath=False):
    exports = {".": {"types": "./dist/index.d.ts", "default": "./dist/index.js"}}
    if subpath:
        exports["./dom"] = {"types": "./dist/dom.d.ts", "default": "./dist/dom.js"}
    pkg = dict(name=name, version=version, private=True, type="commonjs", main="./dist/index.js",
               types="./dist/index.d.ts", exports=exports)
    if deps:
        pkg["dependencies"] = deps
    return encode(pkg)


def focus(raw):
    assert identifier(raw) == INVENTORY
    files = {k: data for k, data in raw.items() if "/src/" in k}
    assert len(files) == 44 and all(k.endswith(".ts") for k in files)
    files["pnpm-lock.yaml"] = selected_lock(raw["pnpm-lock.yaml"])
    files["pnpm-workspace.yaml"] = b"packages:\n  - 'packages/*'\n"
    root = json.loads(raw["package.json"])
    files["package.json"] = encode(dict(name=root["name"], version=root["version"], private=True,
                                        devDependencies={k: root["devDependencies"][k] for k in ("typescript", "@types/node")}))
    options = json.loads(raw["config/tsconfig.base.json"])["compilerOptions"]
    opts = {k: options[k] for k in ("lib", "target", "strict", "declaration", "composite", "esModuleInterop", "noEmitOnError")}
    opts.update(module="Node16", moduleResolution="Node16", types=["node"], declarationMap=True,
                sourceMap=True, exactOptionalPropertyTypes=True, skipLibCheck=True)
    files["tsconfig.base.json"] = encode(dict(compilerOptions=opts))
    files["tsconfig.json"] = solution(PACKAGES)
    for name, deps in EDGES.items():
        prefix = f"packages/{name}/"
        meta = json.loads(raw[prefix + "package.json"])
        assert meta["name"] == "@floating-ui/" + name
        assert meta.get("dependencies", {}) == {"@floating-ui/" + k: "workspace:^" for k in deps}
        files[prefix + "tsconfig.json"] = project(deps)
        files[prefix + "package.json"] = member(meta["name"], meta["version"], meta.get("dependencies"), name == "utils")
    return files
