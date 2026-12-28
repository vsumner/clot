"""Bounded TypeScript project references over a frozen pnpm resolution."""
import os
from pathlib import Path
import re
import stat

from inputs import ENGINE, SYSTEM, component, digest, parse, read, require
from pnpm_workspace import inode

SRI = "sha512-p1diW6TqL9L07nNxvRMM7hMMw4c5XOo/1ibL4aAIGmSAt9slTE1Xgw5KWuof2uTOvCg9BY7ZRi+GaF+7sfgPeQ=="
BASE = "6165547b63c0551f8f4b7ef81ac0f02ea10459c1ac736905ea926b11b0b24e60"
NODE = parse(Path(__file__).with_name("node16.json").read_bytes())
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


def sources(folder, scoped=False):
    pending, found = ["src"], []
    while pending:
        parent = pending.pop()
        names = children(folder / parent, 32)
        require(names and len(pending) + len(found) + len(names) <= 32, "unsupported project size")
        for name in names:
            path = parent + "/" + name
            key = name.lower() if scoped else name
            require(name.isascii() and re.fullmatch(r"[a-z0-9][a-z0-9._-]*", key) and not key.endswith(".")
                    and key != "node_modules" and path.count("/") < 8 and len(path) <= 200,
                    "unsupported TypeScript source path")
            mode = (folder / path).lstat().st_mode
            if stat.S_ISDIR(mode):
                pending.append(path)
            else:
                require(stat.S_ISREG(mode) and name.endswith(".ts") and not key.endswith((".spec.ts", ".d.ts")),
                        "unsupported TypeScript input")
                found.append(path)
    require(len(set(k.lower() for k in found)) == len(found), "ambiguous project paths")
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


def project_config(raw, scoped):
    manifest = parse(raw["package.json"])
    peers = sorted(manifest.get("dependencies", {}))
    if scoped:
        peers = sorted(component(key.rsplit("/", 1)[-1]) for key in peers)
        require(manifest.get("type") == "commonjs" and manifest.get("private") is True, "expected a private project")
    else:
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
    base = digest(root_files["tsconfig.base.json"])
    scoped = base == NODE["base"]
    require(scoped or base == BASE, "unsupported base compiler options")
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
        paths = sources(folder, scoped)
        raw = files[origin] = snapshot(folder, [*PACKAGE_FILES, *paths])
        if mode == "frozen":
            for path in paths:
                require(not re.search(rb"@ts-(ignore|nocheck|expect-error)", raw[path], re.I),
                        "unsupported TypeScript diagnostic suppression in " + origin + "/" + path)
        size += sum(len(raw[k]) for k in raw["ids"])
        require(size <= 524288, "solution inputs too large")
        project_config(raw, scoped)
        members.append(dict(id=name, manifest=raw["package.json"].decode(), sources=paths))
    document = dict(mode=mode, manifest=root_files["package.json"].decode(),
                    upstream=root_files["pnpm-lock.yaml"].decode(), members=members)
    if scoped and ENGINE["layered"]:
        document["layered"] = True
    observations = [dict(key=k, present=True, digest=digest(v)) for k, v in contents(files).items()]
    return dict(system=SYSTEM, entry="root", members=[], wiring=[], observations=observations, solution=[document]), files


def contents(files):
    return {key if owner == "root" else owner + "/" + key: raw[key]
            for owner, raw in files.items() for key in raw["ids"]}


def scoped_solution(graph):
    spec, = graph["solution"]
    return any(r["key"] == "tsconfig.base.json" and r["digest"] == NODE["base"] for r in spec["files"])


def expected_packages(compiler, scoped):
    plan = dict(schema=2, adapter="pnpm-v9-compiler" if compiler else "pnpm-v9-project", system=SYSTEM,
                archives=[], layout=[], instances=[], dependencies=[], devDependencies=[])
    if not compiler:
        return plan
    pins = NODE["archives"] if scoped else [dict(name="typescript", version="5.8.3", integrity=SRI)]
    plan["archives"] = pins
    for pin in pins:
        key = "node_modules/" + pin["name"]
        bins = [dict(name=x, path="bin/" + x) for x in BINS] if pin["name"] == "typescript" else []
        links = ["node_modules/undici-types"] if pin["name"] == "@types/node" else []
        deps = [dict(name="undici-types", spec="~5.26.4")] if links else []
        plan["layout"].append(key)
        plan["instances"].append(dict(id=key, archive=pin["integrity"], bins=bins, links=links,
                                      dependencies=deps, optionalDependencies=[], os=[], cpu=[]))
    return plan


def transitive(edges, key):
    seen, pending = set(), list(edges[key])
    while pending:
        name = pending.pop()
        require(name != key, "cyclic project dependency")
        if name not in seen:
            seen.add(name)
            pending.extend(edges.get(name, []))
    return sorted(seen)


def check_solution(mode, answer, files):
    product = answer["product"]
    require(product.keys() == {"version", "system", "entry", "zones", "solution"} and product["version"] == 2,
            "unexpected solution schema")
    spec, = product["solution"]
    reads = [r for r in answer["evidence"] if mode == "frozen" or not r["key"].endswith(".ts")]
    expected_spec = dict(mode=mode, files=reads, upstream=digest(files["root"]["pnpm-lock.yaml"]),
                         config=digest(files["root"]["pnpm-workspace.yaml"]))
    zones = {z["id"]: z for z in product["zones"]}
    require(len(zones) == len(product["zones"]) == len(files) + 1 and
            set(zones) == {"compiler", *(Path(owner).name for owner in files)}, "solution inventory mismatch")
    scoped = digest(files["root"]["tsconfig.base.json"]) == NODE["base"]
    require(zones["compiler"] == dict(id="compiler", name="typescript", origin="root", imports=[], source="",
                                      manifest="", policy="", packages=expected_packages(True, scoped)),
            "compiler selection mismatch")
    empty = expected_packages(False, scoped)
    consumers = {}
    for owner, raw in files.items():
        key = Path(owner).name
        zone = zones[key]
        meta = parse(raw["package.json"])
        expected = {name: name.split("/")[-1] for name in meta.get("dependencies", {})}
        if expected:
            consumers[key] = sorted(expected.values())
        for name, target in expected.items():
            dep = parse(files["packages/" + target]["package.json"])
            require("exports" in dep and dep["name"] == name, "wrong or unexported member")
        if meta.get("devDependencies"):
            expected["typescript"] = "compiler"
        edges = [dict(owner=key, name=k, target=v) for k, v in sorted(expected.items())]
        require(zone == dict(id=key, origin=owner, name=meta["name"], imports=edges, policy="", source="",
                             manifest=digest(raw["package.json"]), packages=empty), "solution binding mismatch")
    split = ENGINE["layered"] if scoped else all(consumers.keys().isdisjoint(v) for v in consumers.values())
    if mode == "frozen" and consumers and split:
        expected_spec["compilations"] = [dict(consumer=k, providers=transitive(consumers, k)) for k in sorted(consumers)]
    require(spec == expected_spec, "solution input mismatch")


def live_routes(graph, gen, source):
    links = {}
    for zone in graph["zones"]:
        if zone["id"] == "compiler":
            continue
        dest = gen / "view"
        if zone["id"] != "root":
            dest = dest / ".clot" / zone["id"]
        if not zone["imports"]:
            links[dest] = None
        for edge in zone["imports"]:
            if edge["target"] == "compiler":
                if scoped_solution(graph):
                    links[dest / "@types/node"] = gen / "lease/node_modules/@types/node"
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


def compilations(graph):
    spec, = graph["solution"]
    return {s["consumer"]: s["providers"] for s in spec.get("compilations", [])}


def providers(graph):
    stages = compilations(graph)
    leaves = {z["id"] for z in graph["zones"]} - stages.keys() - {"root", "compiler"}
    return leaves.union(*stages.values())


def retained_projection(graph, tree):
    row = {}
    stages = compilations(graph)
    for name in providers(graph):
        if name in stages:
            row[name] = os.readlink(tree / ".clot-compile" / name)
        else:
            member = Path("packages") / name
            target = os.readlink(tree / member)
            root = Path(target).parent.parent
            require(target == str(root / member), "wrong retained provider target")
            row[name] = str(root)
    return declaration_files(graph, row, {})


def projection(graph, row, info, known):
    stages = compilations(graph)
    remaining = providers(graph) - known.keys()
    ready = {name for name in remaining if set(stages.get(name, [])) <= known.keys()}
    require(ready and row.keys() == ready and all(p in info for p in row.values()), "missing or extra provider")
    return declaration_files(graph, row, known)


def compilation_inputs(name, providers, spec, declarations):
    prefix = "packages/" + name + "/"
    inputs = {r["key"]: r["digest"] for r in spec["files"]
              if r["key"] == "tsconfig.base.json" or r["key"].startswith(prefix)}
    for provider in providers:
        owner = "packages/" + provider + "/"
        inputs.update((r["key"], r["digest"]) for r in spec["files"] if r["key"] in
                      {owner + key for key in PACKAGE_FILES})
        inputs.update((k, v) for k, v in declarations.items() if k.startswith(owner) and k.endswith(".d.ts"))
    return inputs


def declaration_files(graph, row, known):
    from host import STORE

    spec, = graph["solution"]
    stages, result = compilations(graph), {}
    root_pin = next(r["digest"] for r in spec["files"] if r["key"] == "package.json")
    for name, path in row.items():
        root = Path(path)
        label = "clot-ts-compile-" if name in stages else "clot-zone-"
        require(root.parent == STORE and root.name.partition("-")[2] == label + name, "unverified declaration provider")
        if name not in stages and scoped_solution(graph):
            require(digest(read(root / "package.json", 65536)) == root_pin, "wrong provider root manifest")
        prefix = "packages/" + name + "/"
        declarations = {}
        for item in spec["files"]:
            key = item["key"]
            if key.startswith(prefix):
                if name not in stages:
                    require(digest(read(root / key, 65536)) == item["digest"], "wrong declaration provider inputs")
                if key.startswith(prefix + "src/"):
                    decl = "dist/" + key[len(prefix) + 4:-3] + ".d.ts"
                    base = root if name in stages else root / prefix
                    declarations[prefix + decl] = read(base / decl, 1 << 20).decode()
        result[name] = declarations
    if row.keys() & stages.keys():
        digests = {k: digest(v.encode()) for d in (known | result).values() for k, v in d.items()}
        for name in row.keys() & stages.keys():
            path = Path(row[name]) / "inputs.json"
            require(parse(read(path, 1 << 20)) == compilation_inputs(name, stages[name], spec, digests),
                    "wrong intermediate compiler inputs")
    return result


def check_compilation(tree, name, providers, spec, emitted, artifact):
    from host import directory_entries

    prefix = "packages/" + name + "/"
    inputs = compilation_inputs(name, providers, spec, emitted)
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
    scoped = scoped_solution(graph)
    version = "5.6.3" if scoped else "5.8.3"
    paths = {"root": str(tree), "compiler": link(tree / "node_modules/typescript", "clot-pkg-typescript-" + version)}
    ambient = {}
    if scoped:
        types = link(tree / "node_modules/@types/node", "clot-pkg-types-node-20.10.6")
        undici = link(Path(types) / "node_modules/undici-types", "clot-pkg-undici-types-5.26.5")
        require(info[types]["references"] == [undici] and not info[undici]["references"], "wrong Node type closure")
        for k, path in (("@types/node", types), ("undici-types", undici)):
            pin = next(a for a in NODE["archives"] if a["name"] == k)
            pkg = parse(read(Path(path) / "package.json", 65536))
            require(pkg["name"] == k and pkg["version"] == pin["version"], "wrong ambient package")
            paths["compiler:" + k] = path
        ambient["@types/node"] = types
    compiler = Path(paths["compiler"])
    tool = parse(read(compiler / "package.json", 65536))
    require(tool["name"] == "typescript" and tool["version"] == version
            and not info[str(compiler)]["references"], "wrong compiler package")
    top = {"node_modules", ".clot-plan.json"}
    stages = compilations(graph)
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
        check_layout(modules, [*edges, *(ambient if key == "root" else {})], bins)
        if key != "root" and key not in stages:
            wanted = {"tsconfig.base.json", "node_modules", "packages"}
            if scoped:
                wanted.add("package.json")
                require(read(output / "package.json", 65536) == read(tree / "package.json", 65536),
                        "wrong project root manifest")
            require(directory_entries(output) == wanted and
                    digest(read(output / "tsconfig.base.json")) == (NODE["base"] if scoped else BASE),
                    "unexpected project root")
            siblings = {target for target in edges.values() if target != "compiler"}
            if scoped:
                imports = {z["id"]: [e["target"] for e in z["imports"]] for z in graph["zones"]}
                siblings = set(transitive(imports, key))
                for sibling in siblings:
                    require(os.readlink(output / "packages" / sibling) == str(Path(paths[sibling]) / "packages" / sibling),
                            "wrong project reference view")
            require(directory_entries(output / "packages") == siblings | {key}, "wrong project siblings")
            check_layout(output / "node_modules", ["typescript", *ambient], BINS)
            require(os.readlink(output / "node_modules/typescript") == str(compiler), "wrong root compiler")
            for name in BINS:
                require((output / "node_modules/.bin" / name).resolve(strict=True) == compiler / "bin" / name,
                        "wrong root executable")
        if key not in stages:
            for package, path in ambient.items():
                require(os.readlink(output / "node_modules" / package) == path, "wrong ambient link")
        if key != "root":
            require(directory_entries(base) == {"node_modules", *PACKAGE_FILES, "src", "dist"},
                    "wrong frozen project layout")
            require(set(sources(base, scoped)) == {r["key"].removeprefix(zone["origin"] + "/") for r in spec["files"]
                                           if r["key"].startswith(zone["origin"] + "/src/")},
                    "unexpected project source inventory")
        for name, target in edges.items():
            dest = compiler if target == "compiler" else Path(paths[target]) / "packages" / target
            if scoped and key in stages:
                route = os.path.relpath(output / "packages" / target, (modules / name).parent)
                require(os.readlink(modules / name) == route and (modules / name).resolve(strict=True) == dest,
                        "wrong bound module")
            else:
                require(os.readlink(modules / name) == str(dest), "project module points to a different output")
                if target != "compiler":
                    require(os.readlink(output / "packages" / target) == str(dest), "project sibling differs from link")
        for name in bins:
            require((modules / ".bin" / name).resolve(strict=True) == compiler / "bin" / name,
                    "wrong compiler executable")
        if key in stages:
            continue
        expected = {paths["compiler"], *ambient.values(), *(paths[target] for target in edges.values())}
        if scoped and key != "root":
            expected.update(paths[other] for other in siblings)
        if key == "root":
            expected = set(paths.values()) - {str(tree)}
            if scoped:
                expected.discard(paths["compiler:undici-types"])
        require(expected == set(info[str(output)]["references"]), "wrong project references")
    return paths
