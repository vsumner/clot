import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from plans import JOBS, expected, invoke
from recovery import command, prepare, run
from reference import FIXTURES, PACKAGE, ROOT, archive, check_tree, twins

CLI = PACKAGE / "bin/clot"


def inspect(project, mode="proof", *args, error=None, env=None, binary=CLI):
    result = subprocess.run([binary, mode, project, *args], cwd=project, text=True, capture_output=True,
                            timeout=60, env=env)
    if error:
        if not result.returncode or error not in result.stderr or result.stdout:
            raise AssertionError((mode, result.returncode, result.stderr, result.stdout[:120]))
        return result.stderr
    if result.returncode:
        raise AssertionError((mode, result.returncode, result.stderr))
    return result.stdout


def digest(path):
    nar = subprocess.check_output(["nix-store", "--dump", path], timeout=20)
    return "sha256-" + base64.b64encode(hashlib.sha256(nar).digest()).decode()


def oracle(project, plan, case):
    check_tree(project, case, os.environ)
    root = (project / "node_modules").resolve(strict=True).parent
    nodes = {i["id"]: i for i in plan["instances"]}
    outputs = {}

    def visit(parent, links):
        children = parent / "node_modules"
        assert set(children.iterdir()) == {children / e["name"] for e in links}
        for edge in links:
            name, key = edge["name"], edge["target"]
            actual = (children / name).resolve(strict=True)
            item = nodes[key]
            manifest = json.loads((actual / "package.json").read_text())
            archive, = [a for a in plan["archives"] if a["integrity"] == item["archive"]]
            assert name == manifest["name"] == archive["name"] and manifest["version"] == archive["version"]
            row = dict(**item, name=name, version=manifest["version"], path=actual.name, entry="index.js", nar_hash=digest(actual))
            if key in outputs:
                assert outputs[key] == row
                continue
            outputs[key] = row
            visit(actual, item["links"])

    visit(root, plan["roots"])
    assert len(nodes) == len({r["path"] for r in outputs.values()})
    return dict(schema=2, verification="nix-contents-links-node-resolution",
                adapter=plan["adapter"], policy=plan["policy"], root=root.name, nar_hash=digest(root),
                roots=plan["roots"], instances=[outputs[k] for k in sorted(nodes)])


def repack(folder):
    project, mirror = folder / "repack", folder / "new-archives"
    prepare(project, "npm", "base")
    run(command(CLI, project, "npm"))
    before = json.loads(inspect(project))["root"]
    shutil.copytree(FIXTURES / "archives", mirror)
    leaf = mirror / "clot-leaf-2.0.0.tgz"
    data = archive(dict(name="clot-leaf", version="2.0.0"), "module.exports = '2.0.0';\n", 1720000000)
    assert data != leaf.read_bytes()
    leaf.write_bytes(data)
    lock = project / "package-lock.json"
    doc = json.loads(lock.read_bytes())
    pin = doc["packages"]["node_modules/clot-b/node_modules/clot-leaf"]
    pin["integrity"] = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    lock.write_text(json.dumps(doc))
    plan = invoke(CLI, "npm", project)
    plan.check_returncode()
    (project / "npm.plan.json").write_bytes(plan.stdout)
    run(command(CLI, project, "npm", mirror))
    check_tree(project, "base", os.environ)
    diff = json.loads(inspect(project, "diff", before))
    parent, child = diff["replaced"]
    assert diff["reused"] == ["clot-a", "clot-leaf"]
    assert child["id"] == "clot-b/clot-leaf" and child["archive_changed"] and not child["bytes_changed"]
    assert parent["id"] == "clot-b" and parent["targets_changed"] and parent["bytes_changed"]
    assert not child["targets_changed"] and not parent["archive_changed"]
    assert diff["bindings"] == [] and len(diff["reused_paths"]) == 2
    print("repacked leaf changed archive and path only, parent changed link and bytes only")


def bindings(folder):
    both = []
    for direct in (True, False):
        project = folder / ("direct" if direct else "relocate")
        prepare(project, "npm", "base")
        run(command(CLI, project, "npm"))
        initial = json.loads(inspect(project))
        manifest = project / "package.json"
        lock = project / "package-lock.json"
        doc = json.loads(lock.read_text())
        table = doc["packages"]
        if direct:
            root = json.loads(manifest.read_bytes())
            table[""]["dependencies"]["clot-leaf"] = root["dependencies"]["clot-leaf"] = "1.0.0"
            manifest.write_text(json.dumps(root))
        else:
            table["node_modules/clot-a/node_modules/clot-leaf"] = table.pop("node_modules/clot-leaf")
        lock.write_text(json.dumps(doc))
        plan = invoke(CLI, "npm", project)
        plan.check_returncode()
        (project / "npm.plan.json").write_bytes(plan.stdout)
        run(command(CLI, project, "npm"))
        check_tree(project, "base", os.environ)
        latest = json.loads(inspect(project))
        paths = {x["path"]: x["nar_hash"] for x in initial["instances"]}
        assert len(paths) == 4 and paths == {x["path"]: x["nar_hash"] for x in latest["instances"]}
        script = """
const parent = require("node:module").createRequire(require.resolve("clot-a"));
let root;
try { root = require.resolve("clot-leaf") } catch (error) { root = error.code }
console.log(JSON.stringify([root, parent.resolve("clot-leaf")]));
"""
        top, nested = json.loads(subprocess.check_output(["node", "-e", script], cwd=project))
        assert Path(nested).parent.name in paths
        assert top == (nested if direct else "MODULE_NOT_FOUND")
        delta = json.loads(inspect(project, "diff", initial["root"]))
        assert initial["root"] != latest["root"] and not delta["replaced"]
        assert delta["schema"] == 2 and delta["root_bytes_changed"]
        if direct:
            expected = dict(owner=".", before=initial["roots"], after=latest["roots"])
            assert len(delta["reused"]) == 4 and not delta["added"] and not delta["removed"]
        else:
            expected = dict(owner="clot-a", before=[dict(name="clot-leaf", target="clot-leaf")],
                            after=[dict(name="clot-leaf", target="clot-a/clot-leaf")])
            assert delta["added"] == ["clot-a/clot-leaf"] and delta["removed"] == ["clot-leaf"]
        print(project.name, "four identical package paths, root import", "found" if direct else top,
              "reported bindings", delta.get("bindings"))
        both.append((delta, expected, sorted(paths)))
    for delta, expected, paths in both:
        assert delta["bindings"] == [expected] and delta["reused_paths"] == paths


def entries(folder):
    project, mirror = folder / "entry-resolution", folder / "entry-archives"
    prepare(project, "npm", "base")
    shutil.copytree(FIXTURES / "archives", mirror)
    leaf = mirror / "clot-leaf-1.0.0.tgz"
    lock = project / "package-lock.json"
    doc = json.loads(lock.read_bytes())
    guard = folder / "forbidden.cjs"
    guard.write_text("throw new Error('preloads must not execute');\n")
    for main in ("missing.cjs", "actual.cjs"):
        manifest = dict(name="clot-leaf", version="1.0.0", main=main)
        data = archive(manifest, "throw new Error('dependency must not execute');\n", 0, entry="actual.cjs")
        leaf.write_bytes(data)
        pin = doc["packages"]["node_modules/clot-leaf"]
        pin["integrity"] = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        lock.write_text(json.dumps(doc))
        plan = invoke(CLI, "npm", project)
        plan.check_returncode()
        (project / "npm.plan.json").write_bytes(plan.stdout)
        run(command(CLI, project, "npm", mirror))
        probe = 'require("node:module").createRequire(require.resolve("clot-a")).resolve("clot-leaf")'
        node = subprocess.run(["node", "-e", probe], cwd=project, text=True, capture_output=True)
        if main == "missing.cjs":
            assert node.returncode != 0 and "MODULE_NOT_FOUND" in node.stderr
            inspect(project, error="unresolvable package entry")
            print("proof refused a complete Nix closure with a missing Node entry")
        else:
            assert node.returncode == 0
            env = dict(os.environ, NODE_OPTIONS=f"--require={guard}")
            result = json.loads(inspect(project, "why", "clot-leaf", env=env))
            assert result["instance"]["entry"] == "actual.cjs"
            print("resolved a non-default main without executing an ambient preload or the module")


def test(folder):
    prior = {}
    for case, adapter in JOBS:
        project = folder / adapter
        prepare(project, adapter, case)
        run(command(CLI, project, adapter))
        wanted = oracle(project, expected(case, adapter), case)
        actual = inspect(project)
        assert json.loads(actual) == wanted and inspect(project) == actual
        if case == "change":
            changes = json.loads(inspect(project, "diff", prior[adapter]))
            assert changes["previous"] == prior[adapter] and changes["current"] == wanted["root"]
            assert len(changes["reused"]) == 3
            if adapter == "pnpm":
                assert changes["added"] == ["clot-b@1.1.0"] and changes["removed"] == ["clot-b@1.0.0"]
                assert not changes["replaced"]
            else:
                row, = changes["replaced"]
                assert row["id"] == "clot-b" and row["archive_changed"] and row["bytes_changed"]
                assert row["before"] != row["after"] and not row["targets_changed"]
        if case == "peers":
            first, second = [x for x in wanted["instances"] if x["name"] == "clot-adapter"]
            assert first["path"] != second["path"] and first["archive"] == second["archive"]
            for item, parent in [(first, "clot-red"), (second, "clot-blue")]:
                why = json.loads(inspect(project, "why", item["id"]))
                assert why["instance"] == item and not why["direct"] and why["parents"] == [parent + "@1.0.0"]
        prior[adapter] = wanted["root"]
        print("verified NARs, links and Node imports", adapter, case, len(wanted["instances"]))

    project = folder / "twins"
    twins(project)
    plan = invoke(CLI, "npm", project)
    plan.check_returncode()
    selected = project / "npm.plan.json"
    selected.write_bytes(plan.stdout)
    run(command(CLI, project, "npm"))
    proof = inspect(project)
    assert json.loads(proof) == oracle(project, json.loads(plan.stdout), "twins")
    leaves = [x for x in json.loads(proof)["instances"] if x["name"] == "clot-leaf" and x["version"] == "1.0.0"]
    assert len(leaves) == 2 and leaves[0]["archive"] == leaves[1]["archive"]
    assert leaves[0]["path"] != leaves[1]["path"] and leaves[0]["nar_hash"] == leaves[1]["nar_hash"]
    assert json.loads(inspect(project, "why", "clot-a"))["direct"]
    inspect(project, "why", "missing", error="unknown installed instance")
    inspect(project, "diff", "../oops", error="expected a generation")
    selected.write_text("{}")
    assert inspect(project) == proof
    print("same bytes, separate output paths, proof still observes the live tree after a workspace edit")
    live = project / "node_modules"
    name = json.loads(proof)["root"]
    link = project / ".clot/roots" / name
    link.unlink()
    link.symlink_to(folder)
    inspect(project, error="invalid generation link")
    live.unlink()
    inspect(project, error="no published install")
    live.symlink_to(folder)
    inspect(project, error="unmanaged")
    print("rejected missing instance, invalid generation, retargeted root and absent or unmanaged publication")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="proof-") as folder:
        test(Path(folder))
        repack(Path(folder))
        bindings(Path(folder))
        entries(Path(folder))
