"""Check the archived evidence and summarize paired wall times. No Nix operations."""

import csv
import itertools
import json
from pathlib import Path
import statistics
import sys

DOCS = Path(__file__).resolve().parents[1] / "docs"
VARIANTS = ("ordinary", "pinned", "locked", "retained")


def rows(name):
    with (DOCS / name).open() as stream:
        return list(csv.DictReader(stream))


def spread(values):
    return tuple(round(v, 3) for v in (statistics.median(values), min(values), max(values)))


def paired(group, field="ms"):
    times = {k: [float(r[k][field]) for r in group] for k in VARIANTS}
    data = {k: spread(v) for k, v in times.items()}
    for k in VARIANTS[:-1]:
        ratios = [x / y for x, y in zip(times[k], times["retained"])]
        earlier = [int(r["retained"]["position"]) < int(r[k]["position"]) for r in group]
        assert len(earlier) == 2 * sum(earlier)
        assert min(ratios) > 0
        data[k + "_vs_retained"] = dict(ratio=spread(ratios), wins=sum(x > 1 for x in ratios),
                                          tenfold=sum(x >= 10 for x in ratios),
                                          first_eight=spread([r for i, r in enumerate(ratios) if int(group[i][k]["round"]) < 8])[0],
                                          by_order=[spread([x for x, flag in zip(ratios, earlier) if flag == before])[0]
                                                    for before in (True, False)])
    return data


def locks():
    groups = {}
    for row in rows("standalone.csv"):
        key = row["case"], row["adapter"]
        assert row["replay_matches"] == row["same_packages"] == row["same_node"] == "True"
        assert row["root"] != row["graph_root"] and row["recipe"] != row["graph_recipe"]
        assert int(row["pin_bytes"]) < int(row["plan_bytes"]) < int(row["bundle_bytes"])
        subset = groups.setdefault(key, {})
        assert row["newline"] not in subset
        subset[row["newline"]] = row
    assert set(groups) == {("base", name) for name in ("npm", "pnpm", "bun")} | {("peers", "pnpm")}
    for pair in groups.values():
        assert set(pair) == {"False", "True"}
        a, b = pair["False"], pair["True"]
        assert int(b["raw_bytes"]) == int(a["raw_bytes"]) + 1
        assert a["root"] != b["root"] and a["recipe"] != b["recipe"]
        assert all(a[k] == b[k] for k in ("graph_root", "graph_recipe", "nar", "pin_bytes", "plan_bytes"))
    commits = {}
    packages = set()
    for row in rows("companion-identities.csv"):
        observation = (row["output"], row["derivation"])
        if row["kind"] == "package":
            assert row["commit"] == "all"
            packages.add(observation)
        else:
            group = commits.setdefault(row["commit"], {})
            key = (row["kind"], row["target"])
            assert key not in group
            group[key] = observation
    assert len(commits) == 2 and len(packages) == 12
    a, b = commits.values()
    assert a.pop(("release", "clot")) != b.pop(("release", "clot"))
    assert a == b and sum(kind == "tree" for kind, _ in a) == 8
    return dict(companion_matches=8, replay_matches=8, graph_matches=0, other_trees=8, other_packages=len(packages))


def checkouts(inventory):
    result = {}
    unique = {}
    for case, identity in inventory["cases"].items():
        size = int(case.split("-")[0])
        assert set(identity["hashes"]) == set(identity["derivations"]) and len(identity["hashes"]) == size + 1
        for path, nar in identity["hashes"].items():
            value = (nar, identity["derivations"][path])
            assert unique.setdefault(path, value) == value
    assert len(unique) == 134
    for file, methods in (("daemon.csv", VARIANTS[:2]), ("checkout.csv", VARIANTS)):
        groups = {}
        for row in rows(file):
            key = row["packages"] + "-" + row["adapter"]
            identity = inventory["cases"][key]
            assert identity["root"] == "/nix/store/" + row["root"] and identity["proof"] == row["proof"]
            assert Path(identity["derivations"][identity["root"]]).name == row["recipe"]
            assert int(row["builds"]) == 0 and float(row["ms"]) > 0
            pair = groups.setdefault((key, int(row["round"])), {})
            assert row["variant"] not in pair
            pair[row["variant"]] = row
        assert set(groups) == set(itertools.product(inventory["cases"], range(10)))
        assert all(set(row) == set(methods) for row in groups.values())
    all_pairs = list(groups.values())
    paid = [float(r["retained"]["setup_ms"]) < 2 * (float(r["locked"]["ms"]) - float(r["retained"]["ms"]))
            for r in all_pairs]
    result["all"] = dict(fresh=paired(all_pairs), repeat=paired(all_pairs, "repeat_ms"),
                         estimated_break_even_by_two=sum(paid), paths=len(unique), pairs=len(all_pairs))
    for key in inventory["cases"]:
        group = [groups[key, i] for i in range(10)]
        for i, row in enumerate(group):
            assert sorted(int(v["position"]) for v in row.values()) == list(range(4))
            assert len({v["lock_bytes"] for v in row.values()}) == 1
            if i % 2:
                assert all(int(row[k]["position"]) + int(group[i-1][k]["position"]) == 3 for k in VARIANTS)
        result[key] = dict(fresh=paired(group), repeat=paired(group, "repeat_ms"),
                           seed=spread([float(r["retained"]["setup_ms"]) for r in group]))
    for count in ("17", "128"):
        group = [v for (key, _), v in groups.items() if key.startswith(count + "-")]
        setup = [float(r["retained"]["setup_ms"]) for r in group]
        result[count] = dict(fresh=paired(group), repeat=paired(group, "repeat_ms"), seed=spread(setup),
                             first_total=spread([s + float(r["retained"]["ms"]) for s, r in zip(setup, group)]),
                             proof=spread([float(r["retained"]["proof_ms"]) for r in group]),
                             rss_mib={v: spread([float(r[v]["rss_bytes"]) / 1048576 for r in group]) for v in VARIANTS})
    return result


def cycles():
    groups = {}
    expected = dict(fresh=18, warm=0, change=9, linked=0, near=1)
    for row in rows("cycle.csv"):
        key = (row["step"], int(row["round"]))
        assert int(row["builds"]) == expected[row["step"]]
        group = groups.setdefault(key, {})
        assert row["tool"] not in group
        group[row["tool"]] = row
    assert set(groups) == set(itertools.product(expected, range(10)))
    mint = {r["mint"]: r for r in rows("mint.csv")}
    assert set(mint) == {"fresh", "change", "near"}
    for step, term in mint.items():
        assert int(term["builds"]) == expected[step] and float(term["ms"]) > 0
    for (step, index), group in groups.items():
        assert set(group) == {"refresh", "retained"}
        a, b = group["refresh"], group["retained"]
        origin = {"warm": "fresh", "linked": "change"}.get(step, step)
        assert a["root"] == mint[origin]["root"] and list(group)[0] == ("refresh" if index % 2 == 0 else "retained")
        assert all(a[k] == b[k] == groups[step, 0]["refresh"][k] for k in ("root", "recipe", "proof"))
        assert int(b["calls"]) == int(expected[step] != 0) and int(a["calls"]) == (1 if step == "warm" else 2)
    return {step: {k: spread([float(groups[step, i][k]["ms"]) for i in range(10)]) for k in ("refresh", "retained")}
            for step in expected}


def cohorts(inventory):
    cases = inventory["cases"]["128-pnpm"]
    data = rows("cohort.csv")
    ordered = {}
    for row in data:
        assert cases["root"] == "/nix/store/" + row["root"] and cases["proof"] == row["proof"]
        assert int(row["worktrees"]) == 100 and int(row["lock_bytes"]) == 395
        assert float(row["ms"]) > 0 and float(row["setup_ms"]) > 0
        assert round(float(row["ms"]) / 100, 4) == float(row["per_tree_ms"])
        assert int(row["processes"]) == (1 if row["variant"] == "many" else 100)
        assert int(row["root_inodes"]) == (100 if row["variant"] == "pinned" else 1)
        group = ordered.setdefault(int(row["round"]), {})
        assert row["variant"] not in group
        group[row["variant"]] = row
    assert set(ordered) == set(range(6)) and len(data) == 18
    for group in ordered.values():
        assert sorted(int(r["position"]) for r in group.values()) == [0, 1, 2]
    orders = {tuple(sorted(g, key=lambda k: int(g[k]["position"]))) for g in ordered.values()}
    assert orders == set(itertools.permutations(("pinned", "retained", "many")))
    result = {k: spread([float(g[k]["ms"]) for g in ordered.values()]) for k in ("pinned", "retained", "many")}
    result["with_seed"] = spread([float(g["many"]["ms"]) + float(g["many"]["setup_ms"]) for g in ordered.values()])
    result["paired"] = spread([float(g["pinned"]["ms"]) / float(g["many"]["ms"]) for g in ordered.values()])
    result["retained_paired"] = spread([float(g["pinned"]["ms"]) / float(g["retained"]["ms"]) for g in ordered.values()])
    result["incl_seed"] = spread([float(g["pinned"]["ms"]) / (float(g["many"]["ms"]) + float(g["many"]["setup_ms"]))
                                  for g in ordered.values()])
    result["vs_singles"] = spread([float(g["retained"]["ms"]) / float(g["many"]["ms"]) for g in ordered.values()])
    return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    inventory = json.loads((DOCS / "daemon.json").read_bytes())
    json.dump(dict(locks=locks(), checkouts=checkouts(inventory), cycles=cycles(), cohorts=cohorts(inventory)), sys.stdout, indent=2)
    print()
