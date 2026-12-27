"""Build a terminal consumer against declarations, then bind it in the final tree."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

env = os.environ
out = Path(env["out"])


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def project(name):
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,48}", name), "invalid project")
    return Path("packages") / name


def write(base, key, text):
    require(key in ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "tsconfig.json", "tsconfig.base.json")
            or re.fullmatch(r"packages/[a-z][a-z0-9-]{0,48}/(?:package\.json|tsconfig\.json|"
                            r"(?:src|dist)/(?:[a-z0-9][a-z0-9._-]*/)*[a-z0-9][a-z0-9._-]*\.ts)", key),
            "unexpected project file")
    path = base / key
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(text.encode())


def modules(root, links):
    dest = root / "node_modules"
    dest.mkdir()
    for name, target in links.items():
        project(name)
        (dest / name).symlink_to(target)
        if name == "typescript":
            (dest / ".bin").mkdir()
            for command in ("tsc", "tsserver"):
                (dest / ".bin" / command).symlink_to("../typescript/bin/" + command)


def fingerprints(files):
    return {key: hashlib.sha256(text.encode()).hexdigest() for key, text in files.items()}


def declarations(provider):
    return (p for p in (provider / "dist").rglob("*.d.ts") if p.is_file() and not p.is_symlink())


def compile_project(files, compiler):
    work = Path.cwd() / "solution"
    consumer = project(env["id"])
    package = work / consumer
    links = json.loads(env["links"])
    providers = {name: work / project(name) for name in links if name != "compiler"}
    for key, text in files.items():
        write(work, key, text)
    allowed = set()
    for name, provider in providers.items():
        modules(provider, {"typescript": compiler})
        # tsc uses source paths to redirect project references to emitted declarations.
        for declaration in declarations(provider):
            allowed.add(declaration)
            source = declaration.relative_to(provider / "dist").as_posix()[:-5] + ".ts"
            write(work, str(project(name) / "src" / source), "")
    modules(work, {"typescript": compiler})
    if "compiler" in links:
        providers["typescript"] = compiler
    modules(package, providers)
    args = [env["node"], "--permission", "--allow-fs-read=" + str(work), "--allow-fs-read=" + str(compiler),
            "--allow-fs-write=" + str(package), compiler / "bin/tsc", "--project", consumer / "tsconfig.json",
            "--pretty", "false", "--listFiles"]
    built = subprocess.run(args, cwd=work, stdout=subprocess.PIPE, text=True, timeout=90)
    if built.returncode:
        sys.stderr.write(built.stdout)
        raise ValueError("consumer compilation failed")
    sources = [Path(line).resolve(strict=True) for line in built.stdout.splitlines()]
    require(package / "src/index.ts" in sources and all(p.is_relative_to(package / "src") or
            p.is_relative_to(compiler) or p in allowed for p in sources),
            "consumer read a provider source")
    (out / "inputs.json").write_text(json.dumps(fingerprints(files), sort_keys=True))
    shutil.copytree(package / "dist", out / "dist")


def bind(files, compiler):
    graph = json.loads(Path(env["plan"]).read_bytes())
    projects = json.loads(env["projects"])
    compiled = json.loads(env["compiled"])
    spec, = graph["solution"]
    require(fingerprints(files) == {r["key"]: r["digest"] for r in spec["files"]}, "wrong frozen files")
    for key, text in files.items():
        if "/" not in key or key.split("/")[1] in compiled:
            write(out, key, text)
    modules(out, {"typescript": compiler})
    shutil.copyfile(env["plan"], out / ".clot-plan.json")
    holds = out / ".clot-compile"
    holds.mkdir()
    surfaces = {}
    for name, path in projects.items():
        location = project(name)
        provider = Path(path) / location
        require(Path(path).parent == out.parent and provider.is_dir(), "provider outside target store")
        (out / location).symlink_to(provider)
        selected = [provider / "package.json", provider / "tsconfig.json", *declarations(provider)]
        surfaces[name] = {str(location / p.relative_to(provider)): p.read_bytes().decode() for p in selected}
    imports = {z["id"]: z["imports"] for z in graph["zones"]}
    for stage in spec["compilations"]:
        name = stage["consumer"]
        artifact = Path(compiled[name])
        require(artifact.parent == out.parent, "compilation outside target store")
        location = project(name)
        own = {k: v for k, v in files.items() if k == "tsconfig.base.json" or k.startswith(str(location) + "/")}
        for provider in stage["providers"]:
            own.update(surfaces[provider])
        require(fingerprints(own) == json.loads((artifact / "inputs.json").read_bytes()),
                "compiler inputs differ from bound declarations")
        (holds / name).symlink_to(artifact)
        links = {e["name"]: compiler if e["target"] == "compiler" else Path(projects[e["target"]]) / project(e["target"])
                 for e in imports[name]}
        modules(out / location, links)
        # Node resolves imports from a module's real path, so a shared dist symlink would bind the wrong peers.
        shutil.copytree(artifact / "dist", out / location / "dist")


out.mkdir()
action = sys.argv[1]
if action == "index":
    (out / "index.json").write_text(env["projects"])
else:
    {"compile": compile_project, "bind": bind}[action](
        json.loads(Path(env["packet"]).read_bytes()), Path(env["compiler"]))
