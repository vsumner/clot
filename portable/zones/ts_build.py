"""Materialize a frozen project from its own inputs and the declared project outputs."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

env = os.environ
out = Path(env["out"])
compiler = Path(env["compiler"])
files = json.loads(Path(env["packet"]).read_bytes())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def link(directory, name, target):
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name), "bad project dependency")
    require(target.parent == out.parent and target.is_dir(), "missing project dependency")
    if name != "typescript":
        target = target / "packages" / name
        require(target.is_dir(), "missing declared project")
    directory.mkdir(exist_ok=True)
    (directory / name).symlink_to(target)


def modules(package, links):
    dest = package / "node_modules"
    for name, target in links.items():
        link(dest, name, Path(target))
        if name == "typescript":
            require(Path(target) == compiler, "different compiler")
            (dest / ".bin").mkdir()
            for tool in ("tsc", "tsserver"):
                (dest / ".bin" / tool).symlink_to("../typescript/bin/" + tool)


def member():
    owner = env["id"]
    prefix = "packages/" + owner + "/"
    work = Path.cwd() / "solution"
    package = work / "packages" / owner
    for key, text in files.items():
        path = key.removeprefix(prefix)
        require(key == "tsconfig.base.json" or (key.startswith(prefix) and
                (path in ("package.json", "tsconfig.json") or
                 re.fullmatch(r"src/(?:[a-z0-9][a-z0-9._-]*/)*[a-z0-9][a-z0-9._-]*\.ts", path))),
                "unexpected project input")
        dest = work / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(text.encode())
    links = json.loads(env["links"])
    modules(work, {"typescript": str(compiler)})
    modules(package, links)
    reads = {str(work), str(compiler)}
    for name, target in links.items():
        if name != "typescript":
            link(package.parent, name, Path(target))
            reads.add(target)
    args = [env["node"], "--permission", *("--allow-fs-read=" + k for k in sorted(reads)),
            "--allow-fs-write=" + str(package), compiler / "bin/tsc",
            "--project", prefix + "tsconfig.json", "--pretty", "false"]
    subprocess.run(args, check=True, cwd=work, timeout=90)
    (package / "tsconfig.tsbuildinfo").unlink()
    shutil.copytree(work, out, symlinks=True)


def solution():
    out.mkdir()
    modules(out, {"typescript": str(compiler)})
    shutil.copyfile(env["plan"], out / ".clot-plan.json")
    for key, text in files.items():
        require(key in ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml",
                        "tsconfig.json", "tsconfig.base.json"), "unexpected solution input")
        (out / key).write_bytes(text.encode())
    for name, target in json.loads(env["projects"]).items():
        link(out / "packages", name, Path(target))


{"member": member, "solution": solution}[sys.argv[1]]()
