"""Pinned public project, script-free pnpm install and independent whole-solution build."""
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from fixture import REGISTRY, ROOT, audit, pinned_file
from formats import ORACLE
from linked import git
from live_native import PATH, TOOLS
from trials import BLOCK

REPOSITORY = "https://github.com/HaasStefan/my-pnpm-workspace.git"
REV = "ee8b2ed9e0a24ad0243947f42cefdd423743980c"
TREE = "3bb580596bbaa6ef89b09be15ca9ac3cfbf28ba0"
INVENTORY = "8e9301d474f386d2bce60a5db72b787a12a90ec5900be2c5120401650e77a264"
SRI = "sha512-p1diW6TqL9L07nNxvRMM7hMMw4c5XOo/1ibL4aAIGmSAt9slTE1Xgw5KWuof2uTOvCg9BY7ZRi+GaF+7sfgPeQ=="
BASE_OUTPUT = "96682cee5284f31627fadf77f47bd04cfa44482714c4bd1340c2c071907712fe"
LOCK = "26fe0f5bfbf6421bd75ac8ebc381c53a12cb94cf32257e2cd03223020433925d"
VERSION = "5.8.3"
TARBALL = f"typescript/-/typescript-{VERSION}.tgz"
LAB = ROOT / ".lab/portable"
UPSTREAM = LAB / "ts-fixture/upstream.git"
MIRROR = LAB / "fixture/mirror"
PROBE = Path(__file__).with_name("ts_probe.cjs").resolve()
MEMBERS = ("package-a", "package-b")
A = "packages/package-a/src/lib/hello-world.ts"
B = "packages/package-b/src/lib/bar.ts"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def identity(value):
    return sha(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def prepare(fetch=False):
    if not UPSTREAM.exists() and fetch:
        UPSTREAM.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=UPSTREAM.parent) as temp:
            checkout = Path(temp) / "project.git"
            git(Path(temp), "init", "--bare", "--template=", checkout)
            git(checkout, "-c", "http.followRedirects=false", "fetch", "--depth=1", "--no-tags",
                "--no-recurse-submodules", REPOSITORY, REV + ":refs/heads/pinned")
            git(checkout, "fsck", "--strict")
            assert git(checkout, "rev-parse", "pinned").decode() == REV
            assert git(checkout, "rev-parse", "pinned^{tree}").decode() == TREE
            checkout.rename(UPSTREAM)
    assert not UPSTREAM.is_symlink() and git(UPSTREAM, "rev-parse", "pinned").decode() == REV
    assert git(UPSTREAM, "rev-parse", "pinned^{tree}").decode() == TREE
    with tarfile.open(fileobj=io.BytesIO(git(UPSTREAM, "archive", REV))) as archive:
        assert all(p.isdir() or p.isfile() for p in archive)
        files = {p.name: archive.extractfile(p).read() for p in archive if p.isfile()}
    assert len(files) == 15 and identity({k: sha(v) for k, v in files.items()}) == INVENTORY
    assert sha(files["pnpm-lock.yaml"]) == LOCK and SRI.encode() in files["pnpm-lock.yaml"]
    mirror = MIRROR / (base64.b64decode(SRI[7:], validate=True).hex() + ".tgz")
    if fetch:
        MIRROR.mkdir(parents=True, exist_ok=True)
    pinned_file(mirror, REGISTRY + TARBALL, SRI, fetch)
    info = audit(mirror, "typescript", dict(version=VERSION))
    assert not info["install"] and not info["native"] and info["files"] == 130
    assert info["bin"] == {"tsc": "./bin/tsc", "tsserver": "./bin/tsserver"}
    return files, mirror


def write(folder, files):
    folder.mkdir()
    for key, data in files.items():
        dest = folder / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return folder


def unmodified(folder, files):
    assert all(not (folder / k).is_symlink() and (folder / k).read_bytes() == v for k, v in files.items())


def invoke(folder, args, env, *, prefix=BLOCK, failure=None):
    proc = subprocess.run([*prefix, *args], cwd=folder, env=env, capture_output=True, timeout=90)
    output = (proc.stdout + proc.stderr).decode()
    if failure is not None:
        assert proc.returncode != 0 and failure in output, output[-1500:]
    elif proc.returncode:
        raise RuntimeError((folder.name, args, proc.returncode, output[-1500:]))
    return proc.stdout.decode()


def emitted(folder, members=MEMBERS):
    result = {}
    for name in members:
        dist = folder / "packages" / name / "dist"
        assert dist.is_dir() and not dist.is_symlink()
        for file in sorted(dist.rglob("*")):
            assert not file.is_symlink()
            if file.is_dir():
                continue
            assert file.is_file()
            result[str(file.relative_to(folder))] = sha(file.read_bytes())
    return result


def expected(marker=None, *, first="Hello, World!", second="This is bar from package-b!", broad=False):
    return dict(logs=[second, first], returned=marker, fooType=("string" if broad else json.dumps(marker))
                if marker else "void", barType="void", negative=2322, main="index.js", mainResolved=False,
                versions={"package-a": "1.0.0", "package-b": "1.0.0", "typescript": VERSION},
                runtime="package-a/dist/index.js",
                declarations=["package-a/dist/index.d.ts", "package-a/dist/lib/hello-world.d.ts",
                              "package-b/dist/index.d.ts", "package-b/dist/lib/bar.d.ts"])


class Native:
    def __init__(self, work, files, archive):
        home = work / "home"
        self.env = ORACLE.environment(home)
        self.env.update(PATH=PATH, TMPDIR=str(home), PNPM_HOME=str(home / "pm"),
                        pnpm_config_manage_package_manager_versions="false")
        self.args = [TOOLS / "pnpm", "install", "--frozen-lockfile", "--ignore-scripts", "--ignore-pnpmfile",
                     "--config.fetch-retries=0", "--config.fetch-timeout=5000", "--reporter=append-only",
                     "--registry=" + ORACLE.REGISTRY, "--store-dir", work / "store"]
        self.pnpm = invoke(work, [TOOLS / "pnpm", "--version"], self.env).strip()
        self.node = invoke(work, [TOOLS / "node", "--version"], self.env).strip()
        with tarfile.open(archive, "r:gz") as tar:
            self.compiler = {p.name[8:]: sha(tar.extractfile(p).read()) for p in tar if p.isfile()}
            pkg = json.load(tar.extractfile("package/package.json"))
        pkg["dist"] = dict(integrity=SRI, tarball=ORACLE.REGISTRY + "/" + TARBALL)
        metadata = {"name": "typescript", "dist-tags": {"latest": VERSION}, "versions": {VERSION: pkg},
                    "time": {VERSION: "2025-04-05T00:17:37.851Z"}}
        feed = {"/typescript": json.dumps(metadata).encode(), "/" + TARBALL: archive.read_bytes()}
        seed = write(work / "prime", files)
        profile = BLOCK[-1] + f'(allow network-outbound (remote ip "localhost:{ORACLE.PORT}"))'
        with ORACLE.registry(feed):
            invoke(seed, self.args, self.env, prefix=[*BLOCK[:-1], profile])
        unmodified(seed, files)
        self.verify(seed, full=True)

    def verify(self, folder, *, full=False):
        compiler = (folder / "node_modules/typescript").resolve(strict=True)
        assert (folder / "packages/package-a/node_modules/typescript").resolve(strict=True) == compiler
        assert (folder / "packages/package-b/node_modules/package-a").resolve(strict=True) == (
            folder / "packages/package-a").resolve(strict=True)
        names = self.compiler if full else ("bin/tsc", "lib/tsc.js", "lib/_tsc.js", "lib/typescript.js")
        for name in names:
            assert sha((compiler / name).read_bytes()) == self.compiler[name], name

    def install(self, folder, files):
        invoke(folder, [*self.args, "--offline"], self.env)
        unmodified(folder, files)
        self.verify(folder)

    def build(self, folder, *, force=True, failure=None):
        self.verify(folder)
        args = [TOOLS / "node", "node_modules/typescript/bin/tsc", "--build", "--pretty", "false"]
        return invoke(folder, args + (["--force"] if force else []), self.env, failure=failure)

    def probe(self, folder, observation):
        self.verify(folder)
        result = json.loads(invoke(folder, [TOOLS / "node", PROBE, folder], self.env))
        assert result == observation, (folder, result, observation)
        return result


def baseline():
    files, archive = prepare()
    with TemporaryDirectory(dir=LAB) as temp:
        folder = Path(temp)
        native = Native(folder, files, archive)
        root = write(folder / "reference", files)
        native.install(root, files)
        native.build(root)
        unmodified(root, files)
        dist = emitted(root)
        assert identity(dist) == BASE_OUTPUT
        assert len(dist) == 16 and len([f for f in dist if f.endswith(".d.ts")]) == 4
        print(json.dumps(dict(upstream=REV, pnpm=native.pnpm, node=native.node, dist=identity(dist),
                              outputs=len(dist), probe=native.probe(root, expected())), sort_keys=True))
        source = root / A
        source.write_bytes(files[A].replace(b"() =>", b"(n: number) =>"))
        native.build(root, failure="TS2554")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    if sys.argv[1:] == ["--ts-fetch"]:
        files, archive = prepare(fetch=True)
        print(f"Verified {REV}, {len(files)} files and TypeScript {VERSION} ({archive.stat().st_size} bytes)")
    elif sys.argv[1:] == ["--ts-native"]:
        baseline()
    else:
        raise SystemExit("expected --ts-fetch or --ts-native")
