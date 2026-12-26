"""Recompute the archived observations offline, without the Mac, Nix or a network."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import median

from fixture import FILES, HERE, ROOT, REV, TARGETS, expected


DATA = ROOT / "docs/portable"
MAC = "aarch64-darwin"
LINUX = "x86_64-linux"


def read(name):
    return json.loads((DATA / name).read_bytes())


def digest(data):
    return sha256((json.dumps(data, indent=2) + "\n").encode()).hexdigest()


def stats(values):
    assert values and all(isfinite(x) and x > 0 for x in values)
    return dict(low=min(values), median=median(values), high=max(values))


def pair(reference, candidate):
    ratios = [a / b for a, b in zip(reference, candidate, strict=True)]
    return dict(reference=stats(reference), candidate=stats(candidate), ratio=stats(ratios),
                wins=sum(r > 1 for r in ratios), tenfold=sum(r >= 10 for r in ratios), pairs=len(ratios))


def baseline(name, variants):
    archive = json.loads((DATA.parent / "daemon.json").read_bytes())["cases"]
    assert len(archive) == 6
    assert len({p for c in archive.values() for p in c["hashes"]}) == 134
    with (DATA / name).open() as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == len(variants) * 60
    grouped = {}
    for row in rows:
        k = row["packages"] + "-" + row["adapter"]
        expected_case = archive[k]
        root = "/nix/store/" + row["root"]
        assert int(row["builds"]) == 0 and root == expected_case["root"]
        assert expected_case["derivations"][root] == "/nix/store/" + row["recipe"]
        assert row["proof"] == expected_case["proof"] and int(row["round"]) in range(10)
        table = grouped.setdefault((k, int(row["round"])), {})
        assert row["variant"] not in table
        table[row["variant"]] = row
    assert len(grouped) == 60 and all(set(t) == set(variants) for t in grouped.values())
    last = variants[-1]
    report = {}
    for metric in ("ms", "repeat_ms") if "retained" in variants else ("ms",):
        report[metric] = {}
        for first in variants[:-1]:
            report[metric][first] = pair([float(t[first][metric]) for t in grouped.values()],
                                         [float(t[last][metric]) for t in grouped.values()])
    if last == "retained":
        report["setup"] = stats([float(t[last]["setup_ms"]) for t in grouped.values()])
    return report


def closure(paths, row, count):
    assert digest(paths) == row["closure_sha256"]
    objects = {r["path"]: r for r in paths}
    root = "/nix/store/" + row["root"]
    assert len(paths) == len(objects) == count and root in objects
    for obj in objects.values():
        assert obj["narHash"].startswith("sha256-") and set(obj["references"]) <= objects.keys()
    seen = {root}
    for _ in paths:
        seen |= {p for member in seen for p in objects[member]["references"]}
    assert seen == objects.keys()
    return objects


def zone_paths(system, graph, outcome):
    index = closure(graph["paths"], graph["target"], 5)
    keys = {o["key"]: o for o in graph["observed"]}
    assert len(keys) == len(graph["observed"]) == 12
    assert {k for k, v in keys.items() if not v["present"]} == {
        "clot.zones.json", "app/clot.lock", "lib/clot.lock", "binding/clot.lock"}
    pins = graph["pins"]
    assert set(pins) == {"app", "lib", "binding"}
    assert all(v["system"] == system for v in pins.values())
    for owner, pin in pins.items():
        assert pin["manifest"] == keys[owner + "/package.json"]["digest"]
        assert pin["upstream"] == keys[owner + "/package-lock.json"]["digest"]
        if owner != "app":
            assert pin["source"] == keys[owner + "/index.js"]["digest"]
            leaf, = index[pin["output"]]["references"]
            assert leaf.endswith("-clot-leaf-" + outcome[owner].replace("@", "-"))
            assert not index[leaf]["references"] and not pin["imports"]
    assert set(index[pins["app"]["output"]]["references"]) == set(pins["app"]["imports"].values())
    return index


def prove_zones(system, results):
    run = results["graph"]
    oracle = results["native"]
    platform = TARGETS[system][0]
    assert run["system"] == system and run["app"] == oracle["app"] and oracle["appFirst"] == "MODULE_NOT_FOUND"
    assert oracle["staleProducerAcceptedByNpm"]
    base = run["original"]
    assert len(base["observed"]) == 12 and sum(not o["present"] for o in base["observed"]) == 4
    before = zone_paths(system, base, oracle["base"])
    assert set(run["variants"]) == {"leaf", "darwin", "linux"}
    for edit, trial in run["variants"].items():
        affected = edit in ("leaf", platform)
        owner = "lib" if edit == "leaf" else "binding"
        proof = trial["proof"]
        after = zone_paths(system, proof, trial["actual"])
        assert all(before[p] == after[p] for p in before.keys() & after.keys())
        assert len(after.keys() - before.keys()) == (3 if affected else 0)
        assert trial["changed"] == (["app", owner] if affected else [])
        assert trial["changedPins"] == (["app", owner] if affected else [owner])
        assert trial["changedPins"] == sorted(k for k in base["pins"] if base["pins"][k] != proof["pins"][k])
        assert trial["changed"] == sorted(k for k in base["pins"]
                                          if base["pins"][k]["output"] != proof["pins"][k]["output"])
        assert (base["selected"] != proof["selected"]) == affected
        assert trial["route"] == ("nix" if affected else "tracked")
        assert oracle[edit]["afterAppCi"] == oracle["base"]
        assert trial["actual"] == oracle[edit]["afterOwnerCi"]
        assert (trial["actual"] != oracle["base"]) == affected
        assert (proof["target"] != base["target"]) == affected
        assert proof["pins"][owner]["upstream"] == oracle[edit]["ownerLock"]
        for graph in (base, proof):
            pins = graph["pins"]
            assert pins["app"]["upstream"] == run["app"]["package-lock.json"]
            assert pins["app"]["manifest"] == run["app"]["package.json"]
            assert pins["app"]["output"] == "/nix/store/" + graph["target"]["root"]
            assert pins["app"]["imports"] == {"@zone/" + k: pins[k]["output"] for k in ("lib", "binding")}
            assert {p["output"] for p in pins.values()} <= {p["path"] for p in graph["paths"]}


def receipts(evidence):
    assert evidence["revision"] == REV and set(evidence["targets"]) == set(TARGETS)
    proof_counts = {}
    for system, result in evidence["targets"].items():
        report = result["public"]
        row, paths = report["proof"]["target"], report["proof"]["closure"]
        packages = expected(system)
        assert row["system"] == system == report["system"] and report["linkCount"] == 5
        assert row["plan_sha256"] == report["selector"]
        objects = closure(paths, row, 1 + len(packages))
        npm = report["npm"]
        assert npm["system"] == system and set(npm["observed"]) == set(npm["packages"]) == packages
        assert set(npm["bins"]) == {"tsc", "tsserver", "tsx", "esbuild"}
        assert len(npm["edges"]) == 1 + len(packages) and npm["observed"]["esbuild"] == "0.25.5"
        assert all((a == "." or a in packages) and b in packages for a, b, _ in npm["edges"])
        assert npm["javascript"] == "const answer = 6 * 7;\nexport {\n  answer\n};\n"
        for name, version in npm["observed"].items():
            suffix = "-clot-pkg-" + name.replace("@", "").replace("/", "-") + "-" + version
            path, = (p for p in objects if p.endswith(suffix))
            owners = {q["path"] for q in objects.values() if path in q["references"]}
            assert "/nix/store/" + row["root"] in owners
            assert len(owners) == 1 + sum(a != "." and b == name for a, b, _ in npm["edges"])
        files = sum(v[0] for v in npm["packages"].values())
        assert files == (1240 if system == MAC else 1234)
        proof_counts[system] = [len(packages), files, len(npm["edges"])]
        prove_zones(system, result)
    mac, linux = (evidence["targets"][s] for s in (MAC, LINUX))
    assert mac["graph"]["app"] == linux["graph"]["app"]
    for key in ("leaf", "darwin", "linux"):
        assert mac["native"][key]["ownerLock"] == linux["native"][key]["ownerLock"]
    metadata = evidence["comparison"]
    assert metadata["manifest"] == FILES["package.json"] and metadata["lock"] == FILES["package-lock.json"]
    assert metadata["policy"] == sha256((HERE / "policy.json").read_bytes()).hexdigest()
    shared = dict(adapter="npm-v3-flat", manifest_sha256=metadata["manifest"], upstream_sha256=metadata["lock"],
                  policy_sha256=metadata["policy"], recipe_sha256=metadata["recipe"])
    native = [v["public"]["proof"]["target"] for v in (mac, linux)]
    assert all(record["inputs_sha256"] == digest(shared) for record in native)
    combined = dict(schema=2, shared=shared, targets=native)
    assert metadata["bytes"] == len(json.dumps(combined, indent=2)) + 1 == 1361
    assert metadata["digests"][MAC] == metadata["digests"][LINUX] == digest(combined)
    gc = evidence["retention"]
    assert gc["collected"] and gc["dropDerivations"]["proofRestored"] and gc["dropDerivations"]["linkUnchanged"]
    frames = gc["checkpoints"]
    assert frames["afterKill"] == frames["both"]
    held, kept = set(frames["both"]["live"]), set(frames["one"]["live"])
    assert len(held) == 8 and len(kept) == 5 and set(gc["shared"]) < kept
    assert held - kept == set(frames["one"]["released"]) and len(held - kept) == 3
    assert not frames["none"]["live"] and set(frames["none"]["released"]) == kept
    return proof_counts


def samples(data, rounds, phases, arms):
    for point in (data["start"], data["end"]):
        assert point["daemon"]["url"] == "daemon" and point["daemon"]["version"] == "2.36.0"
        assert point["cores"] == 18 and point["node"] == "v26.15.1" and point["npm"] == "11.21.3"
    assert data["errors"] == 0 and len(data["samples"]) == rounds * len(phases) * len(arms)
    table = {}
    for row in data["samples"]:
        phase = row.get("phase", "group")
        arm = row["arm"]
        key = row["round"]
        assert phase in phases and arm in arms and key in range(rounds)
        assert isfinite(row["ms"]) and row["ms"] > 0
        order = row["order"]
        assert order in range(len(arms))
        frame = table.setdefault((key, phase), {})
        assert arm not in frame
        frame[arm] = row
    for phase in phases:
        rows = [table[i, phase] for i in range(rounds)]
        for group in rows:
            assert len(group) == len(arms) and {r["order"] for r in group.values()} == set(range(len(arms)))
        for arm in arms:
            assert set(Counter(g[arm]["order"] for g in rows).values()) == {rounds // len(arms)}
    return {phase: [table[i, phase] for i in range(rounds)] for phase in phases}


def compare(groups, ref, other, key="ms"):
    return pair([g[ref][key] for g in groups], [g[other][key] for g in groups])


def public(data, target):
    assert data["target"] == target
    table = samples(data, 16, ("fresh", "repeat"), ("npm", "full", "local", "locked"))
    assert len(data["setup"]) == 16 and not any(row["builds"] for row in data["samples"] + data["setup"])
    return dict(setup=stats([s["ms"] for s in data["setup"]]),
                **{phase: {arm: compare(group, arm, "local") for arm in ("npm", "full", "locked")}
                   for phase, group in table.items()})


def zones(data):
    phases = ("admit", "fresh", "repeat", "opposite", "edit", "revert")
    table = samples(data, 12, phases, ("nix", "tracked"))
    assert data["firstPatch"] == 7401 and len(data["targets"]) == 12
    for field in ("root", "drv", "plan_sha256", "closure_sha256"):
        assert len({trial[phase][field] for trial in data["targets"] for phase in ("admit", "edit")}) == 24
    builds = {"admit": 5, "edit": 3}
    for row in data["samples"]:
        phase = row["phase"]
        assert row["builds"] == (builds.get(phase, 0) if not row["order"] else 0)
        assert row["route"] == ("tracked" if row["arm"] == "tracked" and phase not in builds else "nix")
    result = {phase: compare(table[phase], "nix", "tracked") for phase in phases if phase not in builds}
    for phase in builds:
        result[phase] = {label: stats([r["ms"] for g in table[phase] for r in g.values() if r["order"] == order])
                         for order, label in enumerate(("new", "existing"))}
    result["builds"] = sum(r["builds"] for r in data["samples"])
    assert result["builds"] == 96
    return result


def cohort(data, one):
    assert data["target"] == one["target"] and data["size"] == 100 and data["cli"] == one["cli"]
    assert data["companionBytes"] == one["companionBytes"] == 904
    names = ("singles", "batch-local", "batch-locked")
    table = samples(data, 6, ("group",), names)["group"]
    assert len({tuple(sorted(names, key=lambda k: g[k]["order"])) for g in table}) == 6
    for row in data["samples"]:
        assert row["transforms"] == 100 and row["links"] == 101
        assert row["warmCommands"] == (99 if row["arm"] == "singles" else 1)
        assert row["builds"] == row["setup"]["builds"] == 0 and row["warmMs"] > 0
        assert 0 < row["ms"] - row["warmMs"] - row["setup"]["ms"] < 50
    report = {}
    for name in names[1:]:
        report[name] = {field: compare(table, "singles", name, field) for field in ("ms", "warmMs")}
    report["lockCost"] = compare(table, "batch-locked", "batch-local")
    report["setup"] = stats([r["setup"]["ms"] for r in data["samples"]])
    return report


def profiles(trials):
    assert len(trials) == 3
    result = {}
    for key in ("admit", "zoneAdmit", "full", "nix", "activate", "tracked"):
        observations = [t[key] for t in trials]
        invocations = []
        for data in observations:
            nix = [(name, ms) for name, ms in data["spans"] if name.startswith("nix")]
            expected = [] if key in ("activate", "tracked") else ["nix build", "nix path-info", "nix-store", "nix store"]
            if key in ("admit", "zoneAdmit"):
                expected.append("nix-store")
            assert [cmd for cmd, _ in nix] == expected
            invocations.append(sum(ms for _, ms in nix))
        result[key] = dict(entry=median(t["throughEntry"] for t in observations), calls=len(nix),
                           nixMs=median(invocations), total=median(t["total"] for t in observations))
    return result


def analyze(evidence, restate, zone, batch, spans):
    counts = receipts(evidence)
    baseline1 = baseline("ordinary.csv", ("ordinary", "pinned"))
    baseline2 = baseline("companion.csv", ("ordinary", "pinned", "locked", "retained"))
    return dict(counts=counts, ordinary=baseline1, companion=baseline2,
                public=public(restate, evidence["targets"][MAC]["public"]["proof"]["target"]),
                zones=zones(zone), cohort=cohort(batch, restate), profiles=profiles(spans))


def controls(args):
    from copy import deepcopy

    def reject(mutate):
        copied = deepcopy(args)
        mutate(*copied)
        try:
            analyze(*copied)
        except AssertionError:
            return
        raise AssertionError("evidence mutation went undetected")

    def stale(proofs, *_):
        graph = proofs["targets"][MAC]["graph"]
        graph["variants"]["leaf"]["actual"] = proofs["targets"][MAC]["native"]["base"]

    def swapped(proofs, *_):
        proof = proofs["targets"][LINUX]["public"]["proof"]
        proof["closure"][-1]["narHash"] = proof["closure"][0]["narHash"]

    def false_hit(_, __, zones, *unused):
        edited = next(r for r in zones["samples"] if r["phase"] == "edit" and r["arm"] == "tracked")
        edited["route"] = "tracked"

    def missing(_, __, ___, batch, *unused):
        batch["samples"][-1]["transforms"] -= 1

    for mutation in (stale, swapped, false_hit, missing):
        reject(mutation)


def summary(result):
    for target, (packages, files, edges) in result["counts"].items():
        print(f"{target:>14}   {packages} packages   {files} files   {edges} Node edges   transform matched")
    print("134 baseline paths in six archived cases. Four altered reports refused.")
    print("Paired wall time in ms, median within each arm and median of within-round ratios.")
    print("                                 Reference  Candidate   Ratio        Range           Wins    >=10x")

    def show(name, pair):
        ratio = pair["ratio"]
        wins = f'{pair["wins"]}/{pair["pairs"]}'
        print(f'{name:<32} {pair["reference"]["median"]:9.2f}  {pair["candidate"]["median"]:8.2f}  '
              f'{ratio["median"]:6.2f}x   {ratio["low"]:6.2f}–{ratio["high"]:6.2f}x    {wins:>5}  {pair["tenfold"]:5}')

    show("Original ordinary to pinned", result["ordinary"]["ms"]["ordinary"])
    show("Original locked to retained", result["companion"]["ms"]["locked"])
    for phase in ("fresh", "repeat"):
        for arm in ("full", "locked", "npm"):
            show(f"Restate {phase} {arm} to local", result["public"][phase][arm])
    zones = result["zones"]
    for phase in ("fresh", "repeat", "opposite", "revert"):
        show(f"Zones {phase} Nix to tracked", zones[phase])
    for field, name in (("ms", "100 incl. admission"), ("warmMs", "99 after admission")):
        show(name + " to batch", result["cohort"]["batch-local"][field])
    show("100 lock to local batch", result["cohort"]["lockCost"])
    print("A retained hit assumes earlier full verification. No npm project or dependency scripts ran.")
    print(f'Median public admission into new state, warm store   {result["public"]["setup"]["median"]:.1f} ms')
    for phase in ("admit", "edit"):
        print(f'Zones {phase:>5}   first build {zones[phase]["new"]["median"]:.1f} ms   '
              f'existing outputs {zones[phase]["existing"]["median"]:.1f} ms')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--html", action="store_true")
    options = parser.parse_args()
    if not __debug__:
        parser.error("run without -O")
    dataset = [read(name + ".json") for name in ("proofs", "public", "zones", "cohort", "profiles")]
    result = analyze(*dataset)
    controls(dataset)
    if options.json:
        print(json.dumps(result, indent=2))
    elif options.html:
        template = (HERE / "test/review.html").read_text()
        assert template.count("@@EVIDENCE@@") == 1
        data = json.dumps(dict(proofs=dataset[0], stats=result), separators=(",", ":")).replace("<", "\\u003c")
        report = ROOT / ".lab/portable/review.html"
        report.parent.mkdir(parents=True, exist_ok=True)
        if report.is_symlink():
            raise ValueError("refuse to replace symlink")
        report.write_text(template.replace("@@EVIDENCE@@", data))
        print(report.as_uri())
    else:
        summary(result)


if __name__ == "__main__":
    main()
