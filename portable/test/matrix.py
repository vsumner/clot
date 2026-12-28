"""Exhaust the six possible directed sibling edges, for every entry point."""
from collections import Counter
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from fixture import host
from reference import sha
from zones_reference import ZONES, generate

EDGES = list(permutations(ZONES, 2))


def graph(home, packages, locks, mask):
    edges = {z: set() for z in ZONES}
    for bit, (owner, target) in enumerate(EDGES):
        if mask & (1 << bit):
            edges[owner].add(target)
    declarations = {}
    for z in ZONES:
        manifest = packages[z].copy()
        deps = {k: v for k, v in manifest.pop("dependencies", {}).items() if not k.startswith("@zone/")}
        deps.update({"@zone/" + t: "file:../" + t for t in sorted(edges[z])})
        if deps:
            manifest["dependencies"] = deps
        (home / z / "package.json").write_text(json.dumps(manifest))
        del manifest["private"]
        declarations[z] = manifest
    wiring = []
    for z in ZONES:
        root = locks[z].copy()
        table = {k: v for k, v in root["packages"].items()
                 if k.startswith("node_modules/") and not k.startswith("node_modules/@zone/")}
        table[""] = declarations[z]
        for t in sorted(edges[z]):
            table["../" + t] = declarations[t]
            table["node_modules/@zone/" + t] = dict(resolved="../" + t, link=True)
            wiring.append(dict(owner=z, name="@zone/" + t, target=t))
        root["packages"] = table
        (home / z / "package-lock.json").write_text(json.dumps(root))
    (home / "clot.zones.json").write_text(json.dumps(dict(version=1, edges=wiring)))
    return edges


def oracle(edges, entry):
    reached = {entry}
    for _ in ZONES:
        reached |= set().union(*(edges[z] for z in reached))
    left = reached.copy()
    while left:
        sinks = {z for z in left if edges[z].isdisjoint(left)}
        if not sinks:
            return reached, True
        left -= sinks
    return reached, False


def check(cli, home, mask, edges, entry):
    wanted, cycle = oracle(edges, entry)
    p = subprocess.run([cli, "plan", home / entry], capture_output=True, timeout=30)
    if cycle:
        assert p.returncode == 2 and b"cyclic zone binding" in p.stderr and not p.stdout, (mask, entry, p)
        return "cycle"
    assert p.returncode == 0, (mask, entry, p)
    result = json.loads(p.stdout)
    product = result["product"]
    assert [z["id"] for z in product["zones"]] == sorted(wanted)
    assert product["entry"] == entry and product["system"] == host()
    files = {z + "/" + k for z in wanted for k in ("package.json", "package-lock.json")}
    files |= {z + "/index.js" for z in wanted - {entry}} | {"clot.zones.json"}
    observed = result["evidence"]
    assert len(observed) == len(files) + len(wanted)
    assert {x["key"]: x["digest"] for x in observed if x["present"]} == {
        k: sha((home / k).read_bytes()) for k in files}
    assert {x["key"] for x in observed if not x["present"]} == {z + "/clot.lock" for z in wanted}
    for zone in product["zones"]:
        z = zone["id"]
        assert zone["imports"] == [dict(owner=z, name="@zone/" + t, target=t) for t in sorted(edges[z])]
        manifest = (home / z / "package.json").read_bytes()
        if z == entry:
            package = json.loads(manifest)
            del package["private"]
            manifest = json.dumps(package, separators=(",", ":"), sort_keys=True).encode()
        assert zone["manifest"] == sha(manifest)
        assert zone["source"] == ("" if z == entry else sha((home / z / "index.js").read_bytes()))
    platform = "darwin" if host() == "aarch64-darwin" else "linux"
    paths = [f"binding/vendor/native-{platform}.tgz", "lib/vendor/leaf.tgz"]
    assert set(result["selected"]) == {p for p in paths if p.split("/")[0] in wanted}
    return str(len(wanted))


def matrix(cli, home):
    generate(home)
    packages = {z: json.loads((home / z / "package.json").read_bytes()) for z in ZONES}
    locks = {z: json.loads((home / z / "package-lock.json").read_bytes()) for z in ZONES}
    stats = Counter()
    for mask in range(1 << len(EDGES)):
        edges = graph(home, packages, locks, mask)
        for entry in ZONES:
            stats[check(cli, home, mask, edges, entry)] += 1
    assert stats == {"cycle": 105, "1": 48, "2": 24, "3": 15}
    return stats


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("run matrix.py CLOT_ZONES without -O")
    with tempfile.TemporaryDirectory() as temp:
        print(json.dumps(matrix(Path(sys.argv[1]).resolve(strict=True), Path(temp).resolve() / "projects")))
