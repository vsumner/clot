"""Compile scoped TypeScript projects with an explicit compiler and ambient declarations."""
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
compiler, ambient, undici = (Path(env[k]) for k in ("compiler", "ambient", "undici"))
files = json.loads(Path(env["packet"]).read_bytes())


def require(ok, message):
    if not ok:
        raise ValueError(message)


def project(name):
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name), "invalid project id")
    return Path("packages") / name


def put(root, key, data):
    require(key in ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "tsconfig.json", "tsconfig.base.json")
            or re.fullmatch(r"packages/[a-z][a-z0-9-]{0,39}/(?:package\.json|tsconfig\.json|"
                            r"(?:src|dist)/(?:[a-zA-Z0-9][a-zA-Z0-9._-]*/)*[a-zA-Z0-9][a-zA-Z0-9._-]*\.ts)", key),
            "invalid project path")
    dest = root / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as output:
        output.write(data.encode())


def tools(root):
    modules = root / "node_modules"
    (modules / ".bin").mkdir(parents=True)
    (modules / "@types").mkdir()
    (modules / "@types/node").symlink_to(ambient)
    (modules / "typescript").symlink_to(compiler)
    for name in ("tsc", "tsserver"):
        (modules / ".bin" / name).symlink_to("../typescript/bin/" + name)


def dependencies(base, name, locations, *, relative=False):
    directory = base / project(name)
    pkg = json.loads((directory / "package.json").read_bytes())
    modules = directory / "node_modules"
    modules.mkdir()
    for dep in pkg.get("dependencies", {}):
        require(re.fullmatch(r"@[a-z0-9][a-z0-9._-]*/[a-z][a-z0-9-]{0,39}", dep), "invalid module")
        link = modules / dep
        link.parent.mkdir(exist_ok=True)
        target = locations[dep.split("/")[1]]
        link.symlink_to(os.path.relpath(target, link.parent) if relative else target)


def providers(base, table):
    targets = {}
    for name, store in table.items():
        package = project(name)
        target = Path(store) / package
        require(Path(store).parent == out.parent and target.is_dir(), "missing project")
        (base / package).parent.mkdir(exist_ok=True)
        (base / package).symlink_to(target)
        targets[name] = target
    return targets


def tsc(work, owner, inputs, surface=None):
    directory = work / project(owner)
    allowed = sorted({str(work), str(compiler), str(ambient), str(undici), *inputs})
    args = [env["node"], "--permission", *("--allow-fs-read=" + k for k in allowed),
            "--allow-fs-write=" + str(directory), compiler / "bin/tsc", "--project", project(owner) / "tsconfig.json",
            "--listFiles", "--pretty", "false"]
    built = subprocess.run(args, cwd=work, stdout=subprocess.PIPE, text=True, timeout=90)
    if built.returncode:
        errors = [s for s in built.stdout.splitlines() if "error TS" in s or not s.startswith("/")]
        sys.stderr.write("\n".join(errors) + "\n")
        raise ValueError(f"project compilation failed for {owner}")
    units = {Path(line).resolve(strict=True) for line in built.stdout.splitlines()}
    expected = {work / key for key in files if key.startswith("packages/" + owner + "/src/")}
    require(expected <= units and all(str(p).endswith(".d.ts") for p in units - expected),
            "unexpected compiler source")
    if surface is not None:
        require(all(p in expected or p in surface or any(p.is_relative_to(d) for d in (compiler, ambient, undici))
                    for p in units), "consumer read beyond its declaration inputs")
    (directory / "tsconfig.tsbuildinfo").unlink()


def member():
    work = Path.cwd() / "solution"
    owner = env["id"]
    for key, text in files.items():
        require(key in ("tsconfig.base.json", "package.json") or key.startswith("packages/" + owner + "/"),
                "foreign source")
        put(work, key, text)
    tools(work)
    references = json.loads(env["references"])
    targets = providers(work, references)
    links = json.loads(env["links"])
    meta = json.loads(files[f"packages/{owner}/package.json"])
    require(links == {key: references[key.split("/")[1]] for key in meta.get("dependencies", {})},
            "undeclared project link")
    dependencies(work, owner, targets)
    tsc(work, owner, references.values())
    shutil.copytree(work, out, symlinks=True)


def solution():
    out.mkdir()
    tools(out)
    shutil.copyfile(env["plan"], out / ".clot-plan.json")
    for key, text in files.items():
        require("/" not in key, "unexpected member input")
        put(out, key, text)
    providers(out, json.loads(env["projects"]))


def fingerprints(packet):
    return {key: hashlib.sha256(text.encode()).hexdigest() for key, text in packet.items()}


def compile_project():
    owner = env["id"]
    work = Path.cwd() / "solution"
    surface, names = set(), set()
    for key, text in files.items():
        put(work, key, text)
        if key.endswith(".d.ts"):
            name = key.split("/")[1]
            names.add(name)
            surface.add(work / key)
            source = key.replace("/dist/", "/src/", 1)[:-5] + ".ts"
            put(work, source, "")
    tools(work)
    targets = {name: work / project(name) for name in names}
    for name in sorted(names | {owner}):
        dependencies(work, name, targets)
    tsc(work, owner, [], surface)
    out.mkdir()
    (out / "inputs.json").write_text(json.dumps(fingerprints(files), sort_keys=True))
    shutil.copytree(work / project(owner) / "dist", out / "dist")


def bind():
    spec, = json.loads(Path(env["plan"]).read_bytes())["solution"]
    require(fingerprints(files) == {r["key"]: r["digest"] for r in spec["files"]}, "wrong frozen files")
    compiled = json.loads(env["compiled"])
    projects = json.loads(env["projects"])
    out.mkdir()
    tools(out)
    shutil.copyfile(env["plan"], out / ".clot-plan.json")
    for key, text in files.items():
        if "/" not in key or key.split("/")[1] in compiled:
            put(out, key, text)
    providers(out, projects)
    holds = out / ".clot-compile"
    holds.mkdir()
    targets = {name: out / project(name) for name in projects.keys() | compiled.keys()}
    for name, path in compiled.items():
        artifact = Path(path)
        require(artifact.parent == out.parent, "compilation outside store")
        (holds / name).symlink_to(artifact)
        shutil.copytree(artifact / "dist", targets[name] / "dist")
        dependencies(out, name, targets, relative=True)
    for stage in spec["compilations"]:
        name = stage["consumer"]
        own = {k: v for k, v in files.items() if k == "tsconfig.base.json" or k.startswith(str(project(name)) + "/")}
        for provider in stage["providers"]:
            package = targets[provider]
            for path in (package / "package.json", package / "tsconfig.json", *(package / "dist").rglob("*.d.ts")):
                own[str(path.relative_to(out))] = path.read_bytes().decode()
        require(fingerprints(own) == json.loads((holds / name / "inputs.json").read_bytes()),
                "compiler inputs differ from bound declarations")


{"member": member, "solution": solution, "compile": compile_project, "bind": bind}[sys.argv[1]]()
