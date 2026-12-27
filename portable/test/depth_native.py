"""Reference installs use the pinned workspace manager and never invoke a project script."""
import json
from pathlib import Path

from depth_fixture import EDGES, PACKAGES, PINS, encode, reviewed, tarball
from formats import ORACLE
from live_native import PATH, TOOLS
from trials import BLOCK
from ts_fixture import emitted, invoke, sha, unmodified, write


def check_edges(folder, edges):
    for name, providers in edges.items():
        modules = folder / "packages" / name / "node_modules"
        assert sorted(p.name for p in (modules / "@floating-ui").glob("*")) == sorted(providers)
        for provider in providers:
            target = modules / "@floating-ui" / provider
            assert target.is_symlink() and target.resolve(strict=True) == (folder / "packages" / provider).resolve(strict=True)


def build(folder, env, failure=None):
    return invoke(folder, [TOOLS / "node", "node_modules/typescript/bin/tsc", "--build",
                           "--pretty", "false", "--force"], env, failure=failure)


def forwarders(folder):
    paths = set()
    for name in PACKAGES:
        base = folder / "packages" / name
        (base / "dist").mkdir()
        exports = json.loads((base / "package.json").read_bytes())["exports"]
        for sub, entry in exports.items():
            if sub == "./package.json":
                continue
            leaf = {".": "index", "./dom": "dom"}[sub]
            for field, contents in (("types", f'export * from "./{leaf}";\n'),
                                    ("default", f'module.exports = require("./{leaf}.js");\n')):
                path = base / entry[field]
                with path.open("x") as channel:
                    channel.write(contents)
                paths.add(str(path.relative_to(folder)))
    assert len(paths) == 8
    return paths


class Native:
    def __init__(self, work, focused, archives):
        home = work / "home"
        self.env = ORACLE.environment(home)
        self.env.update(PATH=PATH, TMPDIR=str(home), PNPM_HOME=str(home / "pm"))
        pnpm = write(work / "pnpm", reviewed("pnpm", archives["pnpm"]))
        pm = [TOOLS / "node", pnpm / "bin/pnpm.cjs"]
        self.version = invoke(work, [*pm, "--version"], self.env).strip()
        assert self.version == PINS["pnpm"][0]
        self.args = [*pm, "install", "--frozen-lockfile", "--ignore-scripts", "--ignore-pnpmfile",
                     "--config.fetch-retries=0", "--config.fetch-timeout=5000", "--reporter=append-only",
                     "--registry=" + ORACLE.REGISTRY, "--store-dir", work / "store", "--package-import-method=copy"]
        feed, self.tools = {}, {}
        for name, archive in archives.items():
            if name == "pnpm":
                continue
            files = reviewed(name, archive)
            self.tools[name] = {k: sha(v) for k, v in files.items()}
            version, sri = PINS[name]
            meta = json.loads(files["package.json"])
            meta["dist"] = dict(integrity=sri, tarball=ORACLE.REGISTRY + "/" + tarball(name))
            spec = {"name": name, "dist-tags": {"latest": version}, "versions": {version: meta}}
            feed["/" + name.replace("/", "%2F")] = feed["/" + name] = encode(spec)
            feed["/" + tarball(name)] = archive.read_bytes()
        self.seed = write(work / "prime", focused)
        profile = BLOCK[-1] + f'(allow network-outbound (remote ip "localhost:{ORACLE.PORT}"))'
        with ORACLE.registry(feed):
            invoke(self.seed, self.args, self.env, prefix=[*BLOCK[:-1], profile])
        unmodified(self.seed, focused)
        self.verify(self.seed, full=True)

    def verify(self, folder, *, full=False):
        modules = folder / "node_modules"
        types = (modules / "@types/node").resolve(strict=True)
        for name, entries in self.tools.items():
            location = (types.parent.parent if name == "undici-types" else modules) / name
            package = location.resolve(strict=True)
            assert package.is_relative_to(modules / ".pnpm")
            if full:
                assert {str(f.relative_to(package)): sha(f.read_bytes())
                        for f in package.rglob("*") if f.is_file()} == entries
            else:
                for key in (("package.json", "bin/tsc", "lib/tsc.js", "lib/typescript.js")
                            if name == "typescript" else ("index.d.ts", "package.json")):
                    assert sha((package / key).read_bytes()) == entries[key]

    def install(self, folder, files, edges=EDGES):
        invoke(folder, [*self.args, "--offline"], self.env)
        unmodified(folder, files)
        self.verify(folder)
        check_edges(folder, edges)

    def filtered(self, folder, raw, files):
        selected = dict(raw)
        for k, data in files.items():
            if k.endswith(".ts") and k in raw:
                selected[k] = data
        write(folder, selected)
        out = invoke(folder, [*self.args, "--offline", "--prod", "--filter-prod", "@floating-ui/dom..."], self.env)
        assert "3 of 5 workspace projects" in out and "resolution step is skipped" in out
        check_edges(folder, EDGES)
        for name in ("typescript", "@types/node"):
            link = folder / "node_modules" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(self.seed / "node_modules" / name)
        for key, data in files.items():
            if Path(key).name in ("tsconfig.json", "tsconfig.base.json") and ("/" not in key or key in
                    {f"packages/{p}/tsconfig.json" for p in PACKAGES}):
                (folder / key).write_bytes(data)
        extra = forwarders(folder)
        build(folder, self.env)
        unmodified(folder, selected)
        check_edges(folder, EDGES)
        return {k: v for k, v in emitted(folder, PACKAGES).items() if k not in extra}
