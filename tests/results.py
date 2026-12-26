"""Check the archived evidence and summarize paired wall times. No Nix operations."""

import argparse
import csv
import hashlib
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


def locks(prefix=""):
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
    for row in rows(prefix + "companion-identities.csv"):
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
    example = DOCS / "verified/clot.lock"
    sample = json.loads(example.read_bytes())
    assert sample["system"] == "aarch64-darwin" and sample["adapter"] == "pnpm" and sample["schema"] == 1
    assert len(example.read_bytes()) == 395 and sample["root"] == Path(a["tree", "pnpm-peers"][0]).name
    for key, name in (("manifest", "fixtures/peers/package.json"), ("upstream", "fixtures/peers/pnpm-lock.yaml"),
                      ("policy", "policy.json")):
        assert sample[key + "_sha256"] == hashlib.sha256((DOCS.parent / name).read_bytes()).hexdigest()
    assert a.pop(("release", "clot")) != b.pop(("release", "clot"))
    assert a == b and sum(kind == "tree" for kind, _ in a) == 8
    return dict(companion_matches=8, replay_matches=8, graph_matches=0, other_trees=8, other_packages=len(packages))


def packets(versions):
    data = json.loads((DOCS / "packets.json").read_bytes())
    locks = {"npm": "package-lock.json", "pnpm": "pnpm-lock.yaml", "bun": "bun.lock"}
    assert data["schema"] == 1 and data["versions"] == {key: versions[key] for key in locks}
    groups = {}
    sizes = []
    successes = []

    def digest(raw):
        return hashlib.sha256(raw).hexdigest()

    for row in data["trials"]:
        case, manager, newline = row["case"], row["manager"], row["newline"]
        pair = groups.setdefault((case, manager), {})
        assert type(newline) is bool and newline not in pair and case in ("base", "peers")
        assert row["original"] == row["rebuilt"] and row["dual_exit"] == 0
        assert row["proof"] == row["rebuilt_proof"] and len(bytes.fromhex(row["proof"])) == 32
        outcome = pair[newline] = row["original"]
        count = 6 if case == "peers" else 4
        assert len(set(outcome["packages"])) == len(set(outcome["recipes"])) == count
        assert row["collected"] == count + 1
        first, second = ("clot-red", "clot-blue") if case == "peers" else ("clot-a", "clot-b")
        assert outcome["node"] == {first: "1.0.0/1.0.0", second: "1.0.0/2.0.0"}
        assert row["single_exit"] == (0 if manager == "bun" else 1)
        if not row["single_exit"]:
            successes.append(manager)
        if manager == "bun" and not newline:
            assert row["bun_changed"] == dict.fromkeys(("packet", "invalid", "absent"), "1.1.0/2.0.0")
        else:
            assert row["bun_changed"] is None
        fixture = DOCS.parent / "fixtures" / case
        raw = (fixture / locks[manager]).read_bytes() + b"\n" * newline
        header = dict(schema=1, system="aarch64-darwin", adapter=manager,
                      manifest_sha256=digest((fixture / "package.json").read_bytes()), upstream_sha256=digest(raw),
                      policy_sha256=digest((DOCS.parent / "policy.json").read_bytes()), root=outcome["root"])
        packet = (json.dumps(header, indent=2) + "\n").encode() + raw
        assert len(packet) == row["bytes"] and digest(packet) == row["packet"]
        sizes.append(len(packet))
    assert set(groups) == {("base", m) for m in locks} | {("peers", "pnpm")}
    for pair in groups.values():
        assert set(pair) == {False, True}, "expected both original and newline packet trials"
        a, b = pair[False], pair[True]
        assert a["root"] != b["root"] and a["drv"] != b["drv"]
        assert all(a[k] == b[k] for k in ("packages", "recipes", "nar", "node"))
    return dict(rebuilt=len(sizes), bytes=[min(sizes), max(sizes)], dual_passed=len(sizes),
                single_passed=len(successes), single_managers=sorted(set(successes)))


def checkouts(inventory, prefix=""):
    result = {}
    unique = {}
    for case, identity in inventory["cases"].items():
        size = int(case.split("-")[0])
        assert set(identity["hashes"]) == set(identity["derivations"]) and len(identity["hashes"]) == size + 1
        for path, nar in identity["hashes"].items():
            value = (nar, identity["derivations"][path])
            assert unique.setdefault(path, value) == value
    assert len(unique) == 134
    for file, methods in (("daemon.csv", VARIANTS[:2]), (prefix + "checkout.csv", VARIANTS)):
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


def cycles(prefix=""):
    groups = {}
    expected = dict(fresh=18, warm=0, change=9, linked=0, near=1)
    for row in rows(prefix + "cycle.csv"):
        key = (row["step"], int(row["round"]))
        assert int(row["builds"]) == expected[row["step"]]
        group = groups.setdefault(key, {})
        assert row["tool"] not in group
        group[row["tool"]] = row
    assert set(groups) == set(itertools.product(expected, range(10)))
    mint = {r["mint"]: r for r in rows(prefix + "mint.csv")}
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


def cohorts(inventory, prefix=""):
    cases = inventory["cases"]["128-pnpm"]
    data = rows(prefix + "cohort.csv")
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
    result["batch_wins"] = sum(float(g["retained"]["ms"]) > float(g["many"]["ms"]) for g in ordered.values())
    result["vs_singles"] = spread([float(g["retained"]["ms"]) / float(g["many"]["ms"]) for g in ordered.values()])
    return result


def volumes(prefix="verified/"):
    inventories = json.loads((DOCS / prefix / "volume.json").read_bytes())
    assert set(inventories) == {"0", "3", "12"}
    counts = sorted(map(int, inventories))
    assert len({i["cli"] for i in inventories.values()}) == 1
    assert len({i["revision"] for i in inventories.values()}) == 1
    data, positions, content, paths = {}, {}, {}, {}
    methods = ("locked", "retained", "activate")
    for count in counts:
        record = inventories[str(count)]
        assert record["tar_sha256"] == inventories["0"]["tar_sha256"] and len(record["tar_sha256"]) == 17
        assert record["daemon"]["url"] == "daemon" and record["seed"]["builds"] == 0
        case = record["cases"]["17-npm"]
        assert set(case["hashes"]) == set(case["derivations"]) and len(case["hashes"]) == 18
        paths[count] = {k for k in case["hashes"] if k != case["root"]}
        content[count] = {Path(k).name[33:]: case["hashes"][k] for k in paths[count]}
        assert len(content[count]) == 17 and content[count] == content[0]
        assert len(paths[0] - paths[count]) == count
    for row in rows(prefix + "volume.csv"):
        count, i, k = int(row["stored"]), int(row["round"]), row["variant"]
        record = inventories[str(count)]
        case = record["cases"]["17-npm"]
        assert case["root"] == "/nix/store/" + row["root"] and row["proof"] == case["proof"]
        assert Path(case["derivations"][case["root"]]).name == row["recipe"]
        assert record["archive_bytes"] == int(row["archive_bytes"]) and row["plan"] == record["plan"]
        assert int(row["builds"]) == 0 and float(row["ms"]) > 0
        assert positions.setdefault((i, count), int(row["group_position"])) == int(row["group_position"])
        group = data.setdefault((count, i), {})
        assert k not in group and k in methods
        group[k] = row
    assert set(data) == set(itertools.product(counts, range(18)))
    orders = [tuple(sorted(counts, key=lambda n: positions[i, n])) for i in range(18)]
    assert len(set(orders)) == 6 and all(orders.count(x) == 3 for x in orders)
    for n in counts:
        orders = [tuple(sorted(methods, key=lambda k: int(data[n, i][k]["position"]))) for i in range(18)]
        assert len(set(orders)) == 6 and all(orders.count(x) == 3 for x in orders)

    for n, method in itertools.product(counts, methods):
        slots = [(positions[i, n], int(data[n, i][method]["position"])) for i in range(18)]
        assert all(slots.count(pair) == 2 for pair in itertools.product(range(3), repeat=2))

    def times(n, method):
        return [float(data[n, i][method]["ms"]) for i in range(18)]

    result = {}
    for n in counts:
        sample = {k: spread(times(n, k)) for k in methods}
        sample["archive_bytes"] = inventories[str(n)]["archive_bytes"]
        ratios = [x / y for x, y in zip(times(n, "locked"), times(n, "retained"))]
        sample["locked_vs_retained"] = spread(ratios)
        sample["tenfold"] = sum(x >= 10 for x in ratios)
        result[str(n)] = sample
    result["large_minus_small"] = {k: spread([x - y for x, y in zip(times(12, k), times(0, k))]) for k in methods}
    return result


def archive_comparison():
    saved = json.loads((DOCS / "verified/volume.json").read_bytes())
    hosts = json.loads((DOCS / "verified/digest-hosts.json").read_bytes())
    assert hosts["serial"]["binary"] == saved["0"]["cli"]
    assert hosts["serial"]["sha256"] != hosts["candidate"]["sha256"]
    for host in hosts.values():
        assert Path(host["observer"]) == Path(host["binary"]).parents[1] / "share/clot/host"
        assert len(bytes.fromhex(host["sha256"])) == 32
    samples = rows("verified/digest-pair.csv")
    methods = tuple(itertools.product(("serial", "candidate"), ("locked", "retained")))
    counts = [0, 3, 12]
    assert len(samples) == 288
    groups = {}
    for row in samples:
        count, i = int(row["stored"]), int(row["round"])
        arm = (row["release"], row["variant"])
        ref = saved[str(count)]
        case = ref["cases"]["17-npm"]
        assert case["root"] == "/nix/store/" + row["root"] and case["proof"] == row["proof"]
        assert row["recipe"] == Path(case["derivations"][case["root"]]).name
        assert ref["plan"] == row["plan"] and int(row["archive_bytes"]) == ref["archive_bytes"]
        assert int(row["builds"]) == 0 and float(row["ms"]) > 0 and float(row["child_cpu_ms"]) > 0
        group = groups.setdefault((count, i), {})
        assert arm in methods and arm not in group
        group[arm] = row
    assert set(groups) == set(itertools.product(counts, range(24)))

    data = {}
    for n in counts:
        trials = [groups[n, i] for i in range(24)]
        shots, neighbors = [], []
        for block in trials:
            assert set(block) == set(methods) and len({r["group_position"] for r in block.values()}) == 1
            ordered = sorted(block, key=lambda k: int(block[k]["position"]))
            neighbors.extend(zip(ordered, ordered[1:]))
            for arm, shot in block.items():
                shots.append((arm, int(shot["group_position"]), int(shot["position"])))
        assert all(shots.count(x) == 2 for x in itertools.product(methods, range(3), range(4)))
        assert all(neighbors.count(x) == 6 for x in itertools.permutations(methods, 2))

        def observed(arm, key="ms"):
            return [float(group[arm][key]) for group in trials]

        def compare(before, after):
            ratios = [x / y for x, y in zip(observed(before), observed(after))]
            earlier = [int(b[after]["position"]) < int(b[before]["position"]) for b in trials]
            assert sum(earlier) == 12
            reduction = statistics.median(100 * (1 - 1 / v) for v in ratios)
            cpu_ratio = sum(observed(after, "child_cpu_ms")) / sum(observed(before, "child_cpu_ms"))
            return dict(ratio=spread(ratios), wins=sum(v > 1 for v in ratios), tenfold=sum(v >= 10 for v in ratios),
                        reduction_pct=reduction, cpu_ratio=cpu_ratio,
                        by_order=[spread([v for v, flag in zip(ratios, earlier) if flag == x])[0] for x in (True, False)])

        series = {"_".join(arm): dict(ms=spread(observed(arm)), cpu=spread(observed(arm, "child_cpu_ms")),
                                      rss=spread([v / 1048576 for v in observed(arm, "rss_bytes")])) for arm in methods}
        series["retained"] = compare(("serial", "retained"), ("candidate", "retained"))
        for binary in ("serial", "candidate"):
            series[binary] = compare((binary, "locked"), (binary, "retained"))
        data[str(n)] = series

    large = data["12"]["retained"]
    data["timing_gates"] = dict(large_reduction=large["reduction_pct"] >= 10, large_wins=large["wins"] >= 18,
                                tiny_regression=data["0"]["retained"]["reduction_pct"] >= -5,
                                medium_regression=data["3"]["retained"]["reduction_pct"] >= -5,
                                large_cpu=large["cpu_ratio"] <= 1.25)
    return data


def native_results(inventory):
    data = json.loads((DOCS / "release/native.json").read_bytes())
    assert data["daemon"] == inventory["daemon"] and data["client"] == inventory["client"]
    assert len(data["controls"]) == 12
    assert set(data["graphs"]) == {"6", "17", "128"}
    assert set(data["cases"]) == set(inventory["cases"]) | {"6-pnpm"}
    methods = ("manager", "retained", "activate")
    records = rows("release/native.csv")
    assert len(records) == 12 * 7 * 3
    results = {}
    for key, ref in data["cases"].items():
        size, adapter = key.split("-")
        count = int(size)
        assert ref["setup"]["ms"] > 0
        graph = data["graphs"][size]
        assert hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest() == ref["imports"]
        nodes = graph["instances"]
        assert len(nodes) == count
        assert len(graph["roots"]) == (2 if count == 6 else count - 5)
        assert sum(len(p["links"]) for p in nodes) == (6 if count == 6 else 2 * count - 7)
        reachable = set()
        pending = list(graph["roots"])
        while pending:
            name, i = pending.pop()
            assert 0 <= i < count and nodes[i]["name"] == name
            if i not in reachable:
                reachable.add(i)
                pending.extend(nodes[i]["links"])
        assert len(reachable) == count
        if count == 6:
            pair = [n for n in nodes if n["name"] == "clot-adapter"]
            assert len(pair) == 2 and pair[0]["bytes"] == pair[1]["bytes"]
            assert {nodes[p["links"][0][1]]["version"] for p in pair} == {"1.0.0", "2.0.0"}
            sample = (DOCS / "verified/clot.lock").read_bytes()
            assert ref["root"] == json.loads(sample)["root"] and ref["companion"] == hashlib.sha256(sample).hexdigest()
        else:
            prior = inventory["cases"][key]
            assert prior["root"] == "/nix/store/" + ref["root"] and prior["proof"] == ref["proof"]
        groups = {}
        for row in records:
            if row["adapter"] != adapter or row["packages"] != size:
                continue
            route = row["route"]
            group = groups.setdefault(int(row["round"]), {})
            assert route in methods and route not in group and float(row["ms"]) > 0 and int(row["builds"]) == 0
            assert all(row[k] == ref[k] for k in ("upstream", "companion", "value", "imports"))
            if route == "manager":
                assert 0 <= int(row["hardlinks"]) <= count and not row["root"] and not row["proof"]
            else:
                assert not row["hardlinks"] and row["root"] == ref["root"] and row["proof"] == ref["proof"]
            group[route] = row
        assert set(groups) == set(range(12))
        orders = []
        for group in groups.values():
            assert set(group) == set(methods) and len({r["group_position"] for r in group.values()}) == 1
            assert sorted(int(r["position"]) for r in group.values()) == [0, 1, 2]
            orders.append(tuple(sorted(group, key=lambda r: int(group[r]["position"]))))
        assert all(orders.count(seq) == 2 for seq in itertools.permutations(methods))
        observation = {k: [float(g[k]["ms"]) for g in groups.values()] for k in methods}
        item = {k: spread(v) for k, v in observation.items()}
        for k in methods[1:]:
            ratios = [m / v for m, v in zip(observation["manager"], observation[k])]
            item["vs_" + k] = dict(ratio=spread(ratios), wins=sum(r > 1 for r in ratios))
        results[key] = dict(**item, setup=ref["setup"], cache=ref["cache"],
                            hardlinks=sorted({int(g["manager"]["hardlinks"]) for g in groups.values()}))
    for i in range(12):
        positions = [int(row["group_position"]) for row in records if row["round"] == str(i)]
        assert sorted(positions) == sorted(list(range(7)) * len(methods))
    controls = {m: spread([v[m] for v in data["controls"]]) for m in ("bare", "sandbox")}
    return dict(cases=results, controls=controls, versions=data["versions"], cli=data["cli"],
                revision=data["revision"], start=data["start"], end=data["end"])


def independent_closures(inventory):
    runs = json.loads((DOCS / "release/closures.json").read_bytes())
    expected = {k: hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                for k, v in inventory["cases"].items()}
    assert len(runs) == 3 and len(expected) == 6
    for run, base in zip(runs, ("", "verified/", "release/")):
        assert all(run[k] == inventory[k] for k in ("revision", "client", "daemon"))
        assert run["closures"] == expected
        assert run["samples"] == hashlib.sha256((DOCS / base / "checkout.csv").read_bytes()).hexdigest()
        releases = {r["commit"]: r["output"] + "/bin/clot" for r in rows(base + "companion-identities.csv")
                    if r["kind"] == "release"}
        assert releases == {inventory["revision"]: inventory["cli"], run["measured"]: run["cli"]}
    return [r["measured"] for r in runs]


def same_inputs(native):
    baseline = json.loads((DOCS / "verified/volume.json").read_bytes())
    latest = json.loads((DOCS / "release/volume.json").read_bytes())
    assert set(baseline) == set(latest)
    releases = [row for row in rows("release/companion-identities.csv") if row["kind"] == "release"]
    assert len(releases) == 2
    head = next(row for row in releases if row["commit"] == native["revision"])
    assert head["output"] + "/bin/clot" == native["cli"]
    for k, trial in latest.items():
        assert trial["revision"] == native["revision"] and native["cli"] == trial["cli"]
        for field in ("cases", "plan", "archive_bytes", "tar_sha256", "daemon", "client"):
            assert trial[field] == baseline[k][field]
    return native["revision"][:7]


def report(data):
    verified = data["release"]
    check = verified["checkouts"]["all"]
    pairs = check["fresh"]["locked_vs_retained"]
    cohort = verified["cohorts"]
    cycles = verified["cycles"]
    print("Clot · recorded results on an Apple Silicon Mac · Nix 2.36.0 · synthetic inputs")
    print(f'{check["paths"]} daemon paths, derivations and NAR hashes matched the baseline.')
    print(f'{data["measured"]} · 100 worktrees, six orders · pinned {cohort["pinned"][0]/1000:.3f}s · '
          f'retained {cohort["retained"][0]/1000:.3f}s · batch {cohort["many"][0]/1000:.3f}s')
    print(f'Batch plus lock {cohort["with_seed"][0]/1000:.3f}s · '
          f'{cohort["incl_seed"][0]:.2f}x paired vs pinned · warm outputs')
    print(f'Same --locked command · {pairs["ratio"][0]:.2f}x paired · '
          f'{pairs["wins"]}/{check["pairs"]} wins · {pairs["tenfold"]} at least 10x')
    for n in ("17", "128"):
        item = verified["checkouts"][n]
        print(f'  {n:>3} packages · locked {item["fresh"]["locked"][0]:.2f}ms · '
              f'retained {item["fresh"]["retained"][0]:.2f}ms · with setup {item["first_total"][0]:.2f}ms')
    print(f'Cold packages, disposable store · {cycles["fresh"]["refresh"][0]:.1f}ms vs '
          f'{cycles["fresh"]["retained"][0]:.1f}ms')
    print(f'Changed leaf, disposable store · {cycles["change"]["refresh"][0]:.1f}ms vs '
          f'{cycles["change"]["retained"][0]:.1f}ms · 9 package paths reused')
    print('Archive-size control · mirrorless activation uses an existing verified local record')
    for count in ("0", "3", "12"):
        row = data["volume"][count]
        print(f'  {row["archive_bytes"]:>10,} bytes · locked {row["locked"][0]:.2f}ms · '
              f'retained {row["retained"][0]:.2f}ms · activate {row["activate"][0]:.2f}ms · '
              f'{row["locked_vs_retained"][0]:.2f}x paired · {row["tenfold"]}/18 at least 10x')
    digest = data["digest"]
    print("Separate four-lane observer comparison, 24 matched rounds per size · retained wall time")
    for count in ("0", "3", "12"):
        row = digest[count]
        print(f'  {data["volume"][count]["archive_bytes"]:>10,} bytes · '
              f'{row["serial_retained"]["ms"][0]:.2f}ms → {row["candidate_retained"]["ms"][0]:.2f}ms · '
              f'{row["retained"]["wins"]}/24 faster · same-candidate locked vs retained {row["candidate"]["ratio"][0]:.2f}x')
    failed = [name for name, passed in digest["timing_gates"].items() if not passed]
    print("All predeclared timing criteria passed." if not failed else "Missed timing criteria — " + ", ".join(failed))
    print("Warm fresh worktrees with network denied · manager / retained / activate in ms")
    for k, r in data["native"]["cases"].items():
        print(f'  {k:>8} · {r["manager"][0]:.2f} / {r["retained"][0]:.2f} / {r["activate"][0]:.2f} · '
              f'{r["vs_retained"]["wins"]}/12 faster retained')
    formats = verified["locks"]
    packet = data["packets"]
    print(f'Exact roots · companion {formats["companion_matches"]}/8 · source and graph {formats["replay_matches"]}/8 · '
          f'graph alone {formats["graph_matches"]}/8 · unpacked after collection {packet["rebuilt"]}/8')
    print(f'Native frozen commands · both files {packet["dual_passed"]}/8 · one file {packet["single_passed"]}/8 '
          f'({", ".join(packet["single_managers"])} also installed with a missing or invalid packet)')
    print('Checked saved evidence only. Run ./check --worktrees for a live group or ./check --demo for the isolated example.')


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    inventory = json.loads((DOCS / "daemon.json").read_bytes())

    def summarize(prefix):
        return dict(locks=locks(prefix), checkouts=checkouts(inventory, prefix),
                    cycles=cycles(prefix), cohorts=cohorts(inventory, prefix))

    native = native_results(inventory)
    revisions = independent_closures(inventory)
    assert revisions[-1] == native["revision"]
    data = dict(schema=1, revisions=revisions, original=summarize(""), verified=summarize("verified/"), release=summarize("release/"),
                serial_volume=volumes(), volume=volumes("release/"), digest=archive_comparison(),
                native=native, measured=same_inputs(native), packets=packets(native["versions"]))
    if args.json:
        json.dump(data, sys.stdout, indent=2)
        print()
    else:
        report(data)
