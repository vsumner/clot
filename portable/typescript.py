"""Bounded TypeScript project references over a frozen pnpm resolution."""
import os
from pathlib import Path
import re
import stat

from inputs import ENGINE, SYSTEM, component, digest, parse, read, require
from pnpm_workspace import inode

SRI = "sha512-p1diW6TqL9L07nNxvRMM7hMMw4c5XOo/1ibL4aAIGmSAt9slTE1Xgw5KWuof2uTOvCg9BY7ZRi+GaF+7sfgPeQ=="
BASE = "6165547b63c0551f8f4b7ef81ac0f02ea10459c1ac736905ea926b11b0b24e60"
ROOT_FILES = ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "tsconfig.base.json", "tsconfig.json")
PACKAGE_FILES = ("package.json", "tsconfig.json")
BINS = ("tsc", "tsserver")
EXTENSIONS = (".js", ".js.map", ".d.ts", ".d.ts.map")


def children(folder, limit):
    require(stat.S_ISDIR(folder.lstat().st_mode), f"expected a local directory at {folder.name}")
    names = []
    with os.scandir(folder) as entries:
        for entry in entries:
            require(len(names) < limit, f"too many entries under {folder.name}")
            names.append(entry.name)
    return sorted(names)


def sources(folder):
    pending, found = ["src"], []
    while pending:
        parent = pending.pop()
        names = children(folder / parent, 32)
        require(names and len(pending) + len(found) + len(names) <= 32, "unsupported project size")
        for name in names:
            path = parent + "/" + name
            require(re.fullmatch(r"[a-z0-9][a-z0-9._-]*", name) and not name.endswith(".")
                    and name != "node_modules" and path.count("/") < 8 and len(path) <= 200,
                    "unsupported TypeScript source path")
            mode = (folder / path).lstat().st_mode
            if stat.S_ISDIR(mode):
                pending.append(path)
            else:
                require(stat.S_ISREG(mode) and name.endswith(".ts") and not name.endswith((".spec.ts", ".d.ts")),
                        "unsupported TypeScript input")
                found.append(path)
    require("src/index.ts" in found, "missing project entry source")
    return sorted(found)


def snapshot(folder, names):
    directory = inode(folder)
    ids = {key: inode(folder / key) for key in names}
    raw = {}
    for key in names:
        p = folder / key
        raw[key] = read(p, 65536)
        require(p.lstat().st_nlink == 1 and inode(p) == ids[key], "aliased or replaced project input")
        require(b"\0" not in raw[key], "NUL in TypeScript project")
        raw[key].decode()
    require(inode(folder) == directory, "project directory changed")
    return dict(raw, directory=directory, ids=ids)


def writable_outputs(folder):
    pending = ["dist", "tsconfig.tsbuildinfo"]
    visited = 0
    while pending:
        key = pending.pop()
        path = folder / key
        if not os.path.lexists(path):
            continue
        visited += 1
        require(visited <= 512 and key.count("/") < 10, "too many generated paths")
        st = path.lstat()
        if stat.S_ISDIR(st.st_mode) and key != "tsconfig.tsbuildinfo":
            pending.extend(key + "/" + name for name in children(path, 128))
        else:
            require(key != "dist" and stat.S_ISREG(st.st_mode) and st.st_nlink == 1,
                    "foreign or aliased compiler output " + key)


def project_config(raw):
    manifest = parse(raw["package.json"])
    peers = sorted(manifest.get("dependencies", {}))
    require(manifest.get("type") == "module" and (peers or manifest.get("devDependencies")),
            "expected an ESM project with dependencies")
    exports = {".": {"types": "./dist/index.d.ts", "import": "./dist/index.js"}}
    if "exports" in manifest:
        require(manifest["exports"] == exports, "unsupported project exports")
    else:
        require(manifest.get("main") == "index.js" and "types" not in manifest, "unsupported project entry")
    require(parse(raw["tsconfig.json"]) == {
        "extends": "../../tsconfig.base.json",
        "compilerOptions": {"outDir": "./dist", "rootDir": "./src"},
        "references": [{"path": "../" + name} for name in peers],
        "include": ["./src"], "exclude": ["node_modules", "**/*.spec.ts"]
    }, "project references or compiler options differ from the supported dependency layout")


def capture_solution(root, mode):
    allowed = {*ROOT_FILES, ".git", ".gitignore", "README.md", "packages", "node_modules", ".clot-ci"}
    require(set(children(root, len(allowed))) <= allowed, "unexpected solution root files")
    root_files = snapshot(root, ROOT_FILES)
    parse(root_files["package.json"])
    require(root_files["pnpm-workspace.yaml"] == b"packages:\n  - 'packages/*'\n", "unsupported package selection")
    require(digest(root_files["tsconfig.base.json"]) == BASE, "unsupported base compiler options")
    names = children(root / "packages", 8)
    require(parse(root_files["tsconfig.json"]) == {
        "extends": "./tsconfig.base.json", "files": [],
        "references": [{"path": "./packages/" + name} for name in names]
    }, "incomplete TypeScript solution")
    files = {"root": root_files}
    members = []
    size = 0
    for name in names:
        require(component(name) not in ENGINE["builtins"] and name not in ("root", "compiler", "typescript"),
                "reserved project name")
        origin = "packages/" + name
        folder = root / origin
        allowed = {*PACKAGE_FILES, "src", "node_modules", "dist", "tsconfig.tsbuildinfo"}
        require(set(children(folder, len(allowed))) <= allowed, "unexpected TypeScript project inputs")
        if mode == "live":
            writable_outputs(folder)
        paths = sources(folder)
        raw = files[origin] = snapshot(folder, [*PACKAGE_FILES, *paths])
        if mode == "frozen":
            for path in paths:
                require(not re.search(rb"@ts-(ignore|nocheck|expect-error)", raw[path], re.I),
                        "unsupported TypeScript diagnostic suppression in " + origin + "/" + path)
        size += sum(len(raw[k]) for k in raw["ids"])
        require(size <= 524288, "solution inputs too large")
        project_config(raw)
        members.append(dict(id=name, manifest=raw["package.json"].decode(), sources=paths))
    document = dict(mode=mode, manifest=root_files["package.json"].decode(),
                    upstream=root_files["pnpm-lock.yaml"].decode(), members=members)
    observations = [dict(key=k, present=True, digest=digest(v)) for k, v in contents(files).items()]
    return dict(system=SYSTEM, entry="root", members=[], wiring=[], observations=observations, solution=[document]), files


def contents(files):
    return {key if owner == "root" else owner + "/" + key: raw[key]
            for owner, raw in files.items() for key in raw["ids"]}


def check_solution(mode, answer, files):
    product = answer["product"]
    spec, = product["solution"]
    reads = [r for r in answer["evidence"] if mode == "frozen" or not r["key"].endswith(".ts")]
    expected_spec = dict(mode=mode, files=reads, upstream=digest(files["root"]["pnpm-lock.yaml"]),
                         config=digest(files["root"]["pnpm-workspace.yaml"]))
    zones = {z["id"]: z for z in product["zones"]}
    require(len(zones) == len(product["zones"]) == len(files) + 1 and
            set(zones) == {"compiler", *(Path(owner).name for owner in files)}, "solution inventory mismatch")
    tool = zones["compiler"]
    plan = tool["packages"]
    pin, = plan["archives"]
    slot, = plan["instances"]
    require(tool["name"] == "typescript" and tool["origin"] == "root" and not tool["imports"]
            and plan["adapter"] == "pnpm-v9-compiler" and plan["layout"] == [slot["id"]] == ["node_modules/typescript"]
            and pin == dict(name="typescript", version="5.8.3", integrity=SRI) and slot["archive"] == SRI
            and not slot["links"] and slot["bins"] == [dict(name=x, path="bin/" + x) for x in BINS],
            "compiler selection mismatch")
    consumers = {}
    for owner, raw in files.items():
        key = Path(owner).name
        zone = zones[key]
        meta = parse(raw["package.json"])
        expected = {name: name for name in meta.get("dependencies", {})}
        if expected:
            consumers[key] = sorted(expected)
        for name in expected:
            require("exports" in parse(files["packages/" + name]["package.json"]), "link to unexported member")
        if meta.get("devDependencies"):
            expected["typescript"] = "compiler"
        edges = [dict(owner=key, name=k, target=v) for k, v in sorted(expected.items())]
        require(zone["origin"] == owner and zone["imports"] == edges and zone["name"] == meta["name"]
                and zone["manifest"] == digest(raw["package.json"]) and not zone["source"]
                and zone["packages"]["adapter"] == "pnpm-v9-project" and not zone["packages"]["archives"],
                "solution binding mismatch")
    if mode == "frozen" and consumers and all(consumers.keys().isdisjoint(v) for v in consumers.values()):
        expected_spec["compilations"] = [dict(consumer=k, providers=v) for k, v in sorted(consumers.items())]
    require(spec == expected_spec, "solution input mismatch")


def live_routes(graph, gen, source):
    links = {}
    for zone in graph["zones"]:
        if zone["id"] == "compiler":
            continue
        dest = gen / "view"
        if zone["id"] != "root":
            dest = dest / ".clot" / zone["id"]
        for edge in zone["imports"]:
            if edge["target"] == "compiler":
                for path in ("typescript", ".bin"):
                    links[dest / path] = gen / "lease/node_modules" / path
            else:
                links[dest / edge["name"]] = source / "packages" / edge["target"]
    return links


def artifacts(project, names, *, local):
    expected = {Path("dist") / (k[4:-3] + ext) for k in names if k.startswith("src/") for ext in EXTENSIONS}
    folders = {parent for k in expected for parent in k.parents if parent != Path(".")}
    result = {}
    for folder in sorted(folders):
        for name in children(project / folder, 128):
            k = folder / name
            if k in folders:
                continue
            require(k in expected, "unexpected generated output " + str(k))
            if local:
                require((project / k).lstat().st_nlink == 1, "aliased generated output")
            result[str(k)] = digest(read(project / k, 1 << 20))
    require(len(result) == len(expected), "incomplete TypeScript output")
    return result


def inventory(graph, paths, *, local=None):
    spec, = graph["solution"]
    require(spec["mode"] == "frozen", "expected frozen TypeScript solution")
    result = {}
    for zone in graph["zones"]:
        key = zone["id"]
        if key not in ("root", "compiler"):
            prefix = zone["origin"] + "/"
            names = [r["key"][len(prefix):] for r in spec["files"] if r["key"].startswith(prefix)]
            project = (local or Path(paths[key])) / zone["origin"]
            for name, value in artifacts(project, names, local=bool(local)).items():
                result[prefix + name] = value
    return result


def providers(graph):
    spec, = graph["solution"]
    consumers = {s["consumer"] for s in spec["compilations"]}
    return {z["id"] for z in graph["zones"]} - consumers - {"root", "compiler"}


def retained_projection(graph, tree):
    row = {}
    for name in providers(graph):
        member = Path("packages") / name
        target = os.readlink(tree / member)
        root = Path(target).parent.parent
        require(target == str(root / member), "wrong retained provider target")
        row[name] = str(root)
    return declaration_files(graph, row)


def projection(graph, row, info):
    require(row.keys() == providers(graph) and all(p in info for p in row.values()), "missing or extra provider")
    return declaration_files(graph, row)


def declaration_files(graph, row):
    from host import STORE

    spec, = graph["solution"]
    result = {}
    for name, path in row.items():
        root = Path(path)
        require(root.parent == STORE and root.name.partition("-")[2] == "clot-zone-" + name,
                "unverified declaration provider")
        prefix = "packages/" + name + "/"
        declarations = {}
        for item in spec["files"]:
            key = item["key"]
            if key.startswith(prefix):
                require(digest(read(root / key, 65536)) == item["digest"], "wrong declaration provider inputs")
                if key.startswith(prefix + "src/"):
                    decl = prefix + "dist/" + key[len(prefix) + 4:-3] + ".d.ts"
                    declarations[decl] = read(root / decl, 1 << 20).decode()
        result[name] = declarations
    return result


def check_compilation(tree, name, providers, spec, emitted, artifact):
    from host import directory_entries

    prefix = "packages/" + name + "/"
    inputs = {r["key"]: r["digest"] for r in spec["files"]
              if r["key"] == "tsconfig.base.json" or r["key"].startswith(prefix)}
    for provider in providers:
        owner = "packages/" + provider + "/"
        for key in PACKAGE_FILES:
            inputs[owner + key] = digest(read(tree / owner / key, 65536))
        inputs.update((k, v) for k, v in emitted.items() if k.startswith(owner) and k.endswith(".d.ts"))
    require(directory_entries(artifact) == {"inputs.json", "dist"} and
            parse(read(artifact / "inputs.json", 1 << 20)) == inputs, "wrong retained compiler inputs")
    files = [key[len(prefix):] for key in inputs if key.startswith(prefix)]
    compiled = artifacts(artifact, files, local=False)
    require(all(emitted[prefix + key] == v for key, v in compiled.items()), "wrong bound compiler output")


def verified_paths(tree, graph, info):
    from host import STORE, check_layout, directory_entries

    def link(path, label, member=None):
        target = os.readlink(path)
        if member:
            base = Path(target).parent.parent
            require(target == str(base / "packages" / member), "wrong project target")
            target = str(base)
        require(target in info and Path(target).parent == STORE and Path(target).name.partition("-")[2] == label,
                "unexpected solution output")
        return target

    spec, = graph["solution"]
    frozen = spec["mode"] == "frozen"
    names = {z["id"] for z in graph["zones"]} - {"compiler", "root"} if frozen else set()
    paths = {"root": str(tree), "compiler": link(tree / "node_modules/typescript", "clot-pkg-typescript-5.8.3")}
    compiler = Path(paths["compiler"])
    tool = parse(read(compiler / "package.json", 65536))
    require(tool["name"] == "typescript" and tool["version"] == "5.8.3"
            and not info[str(compiler)]["references"], "wrong compiler package")
    top = {"node_modules", ".clot-plan.json"}
    stages = {s["consumer"]: s["providers"] for s in spec.get("compilations", [])}
    if frozen:
        top.update((*ROOT_FILES, "packages"))
        require(directory_entries(tree / "packages") == names, "wrong project inventory")
        if stages:
            top.add(".clot-compile")
            require(directory_entries(tree / ".clot-compile") == stages.keys(), "wrong retained compilations")
        for name in names:
            if name in stages:
                require(not (tree / "packages" / name).is_symlink(), "foreign terminal project")
                paths[name] = str(tree)
                paths["compile:" + name] = link(tree / ".clot-compile" / name, "clot-ts-compile-" + name)
            else:
                paths[name] = link(tree / "packages" / name, "clot-zone-" + name, name)
        for item in spec["files"]:
            require(digest(read(tree / item["key"], 65536)) == item["digest"], "wrong frozen project bytes")
        emitted = inventory(graph, paths)
        for name, providers in stages.items():
            path = paths["compile:" + name]
            require(not info[path]["references"], "runtime binding inside compilation")
            check_compilation(tree, name, providers, spec, emitted, Path(path))
    require(directory_entries(tree) == top and info.keys() == set(paths.values()), "unexpected solution closure")
    for zone in graph["zones"]:
        key = zone["id"]
        if key not in names | {"root"}:
            continue
        output = Path(paths[key])
        base = output if key == "root" else output / zone["origin"]
        modules = base / "node_modules"
        edges = {e["name"]: e["target"] for e in zone["imports"]}
        bins = BINS if "typescript" in edges else ()
        check_layout(modules, edges, bins)
        if key != "root" and key not in stages:
            require(directory_entries(output) == {"tsconfig.base.json", "node_modules", "packages"} and
                    digest(read(output / "tsconfig.base.json")) == BASE, "unexpected project root")
            siblings = set(edges) - {"typescript"}
            require(directory_entries(output / "packages") == siblings | {key}, "wrong project siblings")
            check_layout(output / "node_modules", ["typescript"], BINS)
            require(os.readlink(output / "node_modules/typescript") == str(compiler), "wrong root compiler")
            for name in BINS:
                require((output / "node_modules/.bin" / name).resolve(strict=True) == compiler / "bin" / name,
                        "wrong root executable")
        if key != "root":
            require(directory_entries(base) == {"node_modules", *PACKAGE_FILES, "src", "dist"},
                    "wrong frozen project layout")
            require(set(sources(base)) == {r["key"].removeprefix(zone["origin"] + "/") for r in spec["files"]
                                           if r["key"].startswith(zone["origin"] + "/src/")},
                    "unexpected project source inventory")
        for name, target in edges.items():
            dest = compiler if target == "compiler" else Path(paths[target]) / "packages" / target
            require(os.readlink(modules / name) == str(dest), "project module points to a different output")
            if target != "compiler":
                require(os.readlink(output / "packages" / name) == str(dest), "project sibling differs from link")
        for name in bins:
            require((modules / ".bin" / name).resolve(strict=True) == compiler / "bin" / name,
                    "wrong compiler executable")
        if key in stages:
            continue
        expected = {paths["compiler"], *(paths[target] for target in edges.values())}
        if key == "root":
            expected = set(paths.values()) - {str(tree)}
        require(expected == set(info[str(output)]["references"]), "wrong project references")
    return paths
