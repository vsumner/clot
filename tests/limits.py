import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile

from bench import measure
from install import paths
from plans import invoke
from proof import CLI, inspect
from recovery import command
from reference import ISOLATED, LOCKS, REGISTRY, ROOT, archive, check_tree, encode


def generate(folder, width):
    pins = {f"clot-wide-{i:03}": "1.0.0" for i in range(width)}
    root = dict(name="wide", version="1.0.0", dependencies=pins)
    npm = dict(name="wide", version="1.0.0", lockfileVersion=3, requires=True, packages={"": root})
    bun = dict(lockfileVersion=2, configVersion=1, workspaces={"": dict(name="wide", dependencies=pins)}, packages={})
    entries = {name: dict(specifier=v, version=v) for name, v in pins.items()}
    pnpm = dict(lockfileVersion="9.0", settings=dict(autoInstallPeers=True, excludeLinksFromLockfile=False),
                importers={".": dict(dependencies=entries)}, packages={}, snapshots={})
    mirror = folder / "archives"
    mirror.mkdir()
    for name, version in pins.items():
        data = archive(dict(name=name, version=version), f'module.exports = "{name}";\n', 0)
        filename = f"{name}-{version}.tgz"
        (mirror / filename).write_bytes(data)
        sri = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        url = f"{REGISTRY}/{name}/-/{filename}"
        npm["packages"]["node_modules/" + name] = dict(version=version, resolved=url, integrity=sri)
        bun["packages"][name] = [f"{name}@{version}", url, {}, sri]
        pnpm["packages"][f"{name}@{version}"] = dict(resolution=dict(integrity=sri))
        pnpm["snapshots"][f"{name}@{version}"] = {}
    (folder / "package.json").write_bytes(encode(dict(root, private=True)))
    for lock, content in (("npm", npm), ("bun", bun), ("pnpm", pnpm)):
        (folder / LOCKS[lock]).write_bytes(encode(content))
    return list(pins), mirror


def qualify(folder):
    for count in (0, 1, 127, 128, 129):
        project = folder / str(count)
        project.mkdir()
        names, mirror = generate(project, count)
        shared = None
        for adapter in LOCKS:
            result = invoke(CLI, adapter, project)
            if count == 129:
                assert result.returncode == 2 and not result.stdout
                error = {"npm": "mapping exceeds prototype limit", "pnpm": "expected a small YAML map",
                         "bun": "more than 128 instances"}[adapter]
                assert result.stderr == f"clot: {error}\n".encode(), (adapter, result.stderr)
                continue
            result.check_returncode()
            plan = json.loads(result.stdout)
            assert len(plan["archives"]) == len(plan["instances"]) == count
            suffix = "@1.0.0" if adapter == "pnpm" else ""
            assert plan["roots"] == [dict(name=name, target=name + suffix) for name in names]
            if count not in (0, 128):
                continue
            (project / (adapter + ".plan.json")).write_bytes(result.stdout)
            measured = measure(command(CLI, project, adapter, mirror), project, os.environ)
            assert measured["builds"] == (count + 1 if shared is None else 1)
            check_tree(project, "wide", os.environ)
            outputs = paths(project)
            assert sorted(outputs) == names and (shared is None or outputs == shared)
            shared = outputs
            receipt = json.loads(inspect(project))
            assert receipt["adapter"] == adapter and len(receipt["instances"]) == count
            assert {item["path"] for item in receipt["instances"]} == {p.name for p in outputs.values()}
            print(adapter, count, "installed, resolved and loaded", measured["builds"], "new builds")
        print("all three adapters at", count, "rejected" if count > 128 else "accepted")


if __name__ == "__main__":
    if not __debug__ or not ISOLATED:
        raise RuntimeError("requires a fresh disposable store, run ./check --isolated without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="limits-") as scratch:
        qualify(Path(scratch))
