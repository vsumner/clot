"""Fixture-only identity experiment. The graph-only root deliberately omits upstream validation."""

import base64
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from isolated import release
from plans import POLICY, expected, invoke
from recovery import command
from reference import FIXTURES, LOCKS, ROOT, check_tree, run, seed, twins
from store import LocalStore, NIX, STORE

MIRROR = FIXTURES / "archives"


def encode(value):
    return (json.dumps(value, indent=2) + "\n").encode()


def graph_root(store, project):
    assert not any((project / name).exists() for name in LOCKS.values())
    entry = store.binary.parents[1] / "share/clot/nix/project.nix"
    keyword, module, hint = entry.read_text().split()
    assert keyword == "import"
    tree = Path(store.call(NIX, "build", "--offline", "--print-out-paths", "--out-link", project / "result",
                           "--file", ROOT / "tests/standalone.nix", "--argstr", "project", project,
                           "--argstr", "installer", Path(module).with_name("install.nix"), "--argstr", "hint", hint,
                           "--argstr", "mirror", MIRROR, "--argstr", "policy", POLICY))
    assert tree.parent == store.store and (project / "result").resolve(strict=True) == tree
    return tree


def evidence(store, tree, case):
    packages = sorted(store.closure(tree) - {tree})
    recipes = sorted(store.call(STORE, "--query", "--deriver", *packages).splitlines())
    assert len(recipes) == len(packages) and all(r.endswith(".drv") for r in recipes)
    return dict(root=tree.name, drv=Path(store.call(STORE, "--query", "--deriver", tree)).name,
                nar=store.call(STORE, "--query", "--hash", tree), node=json.loads(check_tree(tree, case, store.env)),
                packages=[p.name for p in packages], recipes=[Path(p).name for p in recipes])


def install(store, project, adapter, case, mirror=MIRROR):
    run(command(store.binary, project, adapter, mirror), project, store.env)
    tree = (project / "node_modules").resolve(strict=True).parent
    assert (project / ".clot/roots" / tree.name).resolve(strict=True) == tree
    assert check_tree(project, case, store.env) == check_tree(tree, case, store.env)
    return evidence(store, tree, case)


def compare(store, case, adapter, newline):
    folder = store.root / f"{case}-{adapter}-{int(newline)}"
    original, graph, embedded, stage = [folder / x for x in ("original", "graph", "embedded", "stage")]
    seed(original, adapter, case)
    lock = original / LOCKS[adapter]
    raw = lock.read_bytes() + b"\n" * newline
    lock.write_bytes(raw)
    result = invoke(store.binary, adapter, original)
    result.check_returncode()
    plan = result.stdout
    assert plan == (FIXTURES / case / f"{adapter}.plan.json").read_bytes()
    assert json.loads(plan) == expected(case, adapter)
    (original / f"{adapter}.plan.json").write_bytes(plan)
    for project in (graph, embedded, stage):
        project.mkdir()
        shutil.copyfile(original / "package.json", project / "package.json")
    (graph / "clot.lock").write_bytes(plan)
    bundle = encode(dict(schema=1, graph=json.loads(plan), upstream=raw.decode()))
    (embedded / "clot.lock").write_bytes(bundle)
    lock.unlink()
    missing = subprocess.run(command(store.binary, original, adapter), cwd=original, env=store.env,
                             capture_output=True, timeout=10)
    assert missing.returncode and not missing.stdout and not (original / "node_modules").is_symlink()
    direct = evidence(store, graph_root(store, graph), case)
    saved = json.loads((embedded / "clot.lock").read_bytes())
    (stage / LOCKS[adapter]).write_bytes(saved["upstream"].encode())
    (stage / f"{adapter}.plan.json").write_bytes(encode(saved["graph"]))
    replay = install(store, stage, adapter, case)
    assert not lock.exists() and not (embedded / LOCKS[adapter]).exists()
    lock.write_bytes(raw)
    companion = install(store, original, adapter, case)
    assert companion == replay
    assert direct["root"] != companion["root"] and direct["drv"] != companion["drv"]
    assert all(direct[k] == companion[k] for k in ("nar", "packages", "recipes", "node"))
    assert len(direct["packages"]) == len(saved["graph"]["instances"])
    if case == "peers" and not newline:
        contexts = [p for p in direct["packages"] if p.endswith("-clot-clot-adapter-1.0.0")]
        assert len(contexts) == 2 and contexts[0] != contexts[1]
        cross_peers(store, graph, saved["graph"])
    print(json.dumps(dict(case=case, adapter=adapter, newline=newline, raw_bytes=len(raw), plan_bytes=len(plan),
                          bundle_bytes=len(bundle), companion=companion, graph=direct, replay_matches=True)))
    return companion, direct


def cross_peers(store, graph, plan):
    edges = [edge for node in plan["instances"] for edge in node["links"] if edge["name"] == "clot-adapter"]
    a, b = edges
    a["target"], b["target"] = b["target"], a["target"]
    assert plan != expected("peers", "pnpm")
    (graph / "clot.lock").write_bytes(encode(plan))
    bad = graph_root(store, graph)
    try:
        check_tree(bad, "peers", store.env)
    except RuntimeError as exc:
        assert "AssertionError" in str(exc) and "'clot-red': '1.0.0/2.0.0'" in str(exc)
        print("graph-only linker accepted crossed peer bindings, Node detected the wrong leaf")
    else:
        raise AssertionError("crossed peer control was not detected")


def conflict(store, base):
    mirror = store.root / "repack"
    shutil.copytree(MIRROR, mirror)
    leaf = mirror / "clot-leaf-1.0.0.tgz"
    original = leaf.read_bytes()
    repacked = gzip.compress(gzip.decompress(original), mtime=1)
    assert original != repacked and gzip.decompress(original) == gzip.decompress(repacked)
    leaf.write_bytes(repacked)
    sri = "sha512-" + base64.b64encode(hashlib.sha512(repacked).digest()).decode()
    project = store.root / "alternate"
    seed(project, "npm", "base")
    lock = project / LOCKS["npm"]
    doc = json.loads(lock.read_bytes())
    doc["packages"]["node_modules/clot-leaf"]["integrity"] = sri
    lock.write_bytes(encode(doc))
    plan = invoke(store.binary, "npm", project)
    plan.check_returncode()
    (project / "npm.plan.json").write_bytes(plan.stdout)
    result = install(store, project, "npm", "base", mirror)
    assert result["node"] == base["node"] and result["root"] != base["root"]
    assert len(set(base["packages"]) & set(result["packages"])) == 2
    both = store.root / "conflict"
    twins(both)
    lock = both / LOCKS["npm"]
    doc = json.loads(lock.read_bytes())
    doc["packages"]["node_modules/clot-a/node_modules/clot-leaf"]["integrity"] = sri
    lock.write_bytes(encode(doc))
    rejected = invoke(store.binary, "npm", both)
    assert rejected.returncode == 2 and not rejected.stdout and b"conflicting archives" in rejected.stderr
    print("valid same-version repack changed two package paths, conflicting simultaneous declarations rejected")


def verify(store):
    store.binary = release(store) / "bin/clot"
    for case, adapter in [("base", key) for key in LOCKS] + [("peers", "pnpm")]:
        baseline, graph = compare(store, case, adapter, False)
        newline, same = compare(store, case, adapter, True)
        assert graph == same and baseline["root"] != newline["root"] and baseline["drv"] != newline["drv"]
        assert all(baseline[k] == newline[k] for k in ("nar", "node", "packages", "recipes"))
        if adapter == "npm":
            conflict(store, baseline)
    print("8 comparisons passed, no upstream locks in either standalone project")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        verify(LocalStore(Path(folder)))
