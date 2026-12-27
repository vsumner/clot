"""Check recorded compiler inputs, observed builds and actual runtime identities."""
import math
import re
from statistics import median

from branch_records import check_time, same_machine
from fan_cases import consumers
from fan_counts import counts
from ts_cases import FORWARD_OUTPUT, PROFILES
from ts_fanout import SPLIT
from ts_fixture import BASE_OUTPUT, LOCK, REV, identity, sha
from ts_results import (A_LIB, DIRECT, HASH, NAMES, NATIVE_INVENTORIES, git_commit, outputs,
                        target)

LOCKS = {
    1: LOCK,
    2: "f8c910cf7c3922e94093ef9b488bde6dca09a923eae0de2dbbac5694465d3d8c",
    4: "ce1b27cd9e124b0444a36024220e4ef2ede34404a5c4f1358d734b1d5a4ee8b3",
    7: "d1d8277ff3925d7f195e8dd66f5ff73673d4ce0bbe353be5fe727eda1fbde09c",
}
ARMS = ("direct", "split")
CONTROL = ("source", "split")
TOOLS = dict(direct=DIRECT, split=SPLIT, source=SPLIT)
PIN = ("source", "upstream", "kind", "width", "size", "stable", "references")
REFERENCES = dict(node="/nix/store/56n0rwdaf0g81pvzrjz45d7j5hfrx5y8-nodejs-slim-26.15.1/bin/node",
                  pnpm="/nix/store/dmqy1d5f7134blpj1gssbw4lya2f1aaf-pnpm-12.9.0/bin/pnpm")


def common(native, record, arms=ARMS):
    same_machine(native, record)
    assert all(record[k] == native[k] for k in PIN)
    assert record["tools"] == {k: TOOLS[k] for k in arms} and record["oracle"] == identity(native)


def profile_at(native, i):
    if native["kind"] == "mixed":
        return PROFILES[i % len(PROFILES)]
    if native["kind"] == "types":
        return "forwarding"
    return "implementation" if (7 * i + 3) % 20 < native["stable"] else "annotated"


def check_native(native):
    width, size, kind, stable = (native[k] for k in ("width", "size", "kind", "stable"))
    same_machine(native, native)
    assert native["source"]["dirty"] is False and re.fullmatch("[a-f0-9]{40}", native["source"]["head"])
    assert native["lock"] == LOCKS[width] and native["upstream"] == REV
    assert native["start"]["daemon"]["url"] == "daemon" and native["start"]["node"] == native["node"]
    assert native["references"] == REFERENCES and native["pnpm"] == "12.9.0" and native["node"] == "v26.15.1"
    assert native["nativeBuildMs"] > 0 and HASH.fullmatch(native["inputs"])
    assert native["native"] == dict(loads=2 * size * width, typed=size * width, producers=size, consumers=size * width)
    assert native["crossedLinkAndTypeRejected"] is (kind == "types")
    if kind == "sweep":
        assert size == 20 and 0 <= stable <= size
    else:
        assert kind in ("mixed", "types") and stable is None and size == 100
    readers = consumers(width)
    base = native["original"]
    assert len(base) == 8 * (1 + width) and all(HASH.fullmatch(v) for v in base.values())

    def original_pair(inventory):
        prefixes = ("packages/package-a/", "packages/package-b/")
        return identity({k: v for k, v in inventory.items() if k.startswith(prefixes)})

    assert original_pair(base) == (BASE_OUTPUT if kind == "mixed" else FORWARD_OUTPUT)
    js, folders = {}, {}
    assert list(native["edits"]) == [f"edit-{i:03}" for i in range(1, size + 1)]
    for i, (name, delta) in enumerate(native["edits"].items()):
        profile = profile_at(native, i)
        changes, expected = outputs("forwarding" if profile == "annotated" else profile, name)
        if profile == "annotated":
            changes.add(A_LIB + ".js")
        if profile in ("literal-return", "nested-source", "forwarding", "annotated"):
            for member in readers[1:]:
                changes.update(f"packages/{member}/dist/lib/bar.d.ts{ext}" for ext in ("", ".map"))
        assert delta.keys() == changes and all(HASH.fullmatch(v) and v != base.get(k) for k, v in delta.items())
        row = folders[name] = base | delta
        for member in readers:
            signature = expected["barType" if member == "package-b" else "fooType"]
            if kind == "sweep" and profile == "implementation":
                signature = "string"
            decl = f"export declare function bar(): {signature};\n//# sourceMappingURL=bar.d.ts.map"
            assert row[f"packages/{member}/dist/lib/bar.d.ts"] == sha(decl.encode())
        js[name] = identity({k: v for k, v in row.items() if k.endswith(".js")})
    assert identity(folders) == native["emitted"]
    if size == 100:
        assert identity({k: original_pair(v) for k, v in folders.items()}) == NATIVE_INVENTORIES[kind == "types"]
    if kind != "mixed":
        assert len(set(js.values())) == (1 if kind == "types" else size)
    return identity(js)


def work(native, arm, stats):
    reuse = arm == "split"
    values = counts(native["width"], native["size"], native["kind"], native["stable"], reuse)
    assert values.items() <= stats.items() and HASH.fullmatch(stats["producerPaths"])
    assert re.fullmatch("[a-z0-9]{32}-clot-pkg-typescript-5.8.3", stats["compiler"])
    return values["roots"] + values["newA"] + values["newConsumers"] + int(arm != "direct")


def paired(native, run, jobs, *, profile=False, reverse=False, arms=ARMS):
    common(native, run, arms)
    assert run["store"] == "fresh local" and run["cores"] == 1 and run["jobs"] == jobs
    assert run["profiled"] is profile and run["reverse"] is reverse
    n, k = native["size"], native["width"]
    order = [(i + 1, arm) for i in range(1 if profile else 6)
             for arm in (reversed(arms) if i % 2 != reverse else arms)]
    records = run["samples"]
    assert len({r["stats"]["producerPaths"] for r in records}) == 1
    assert len({r["stats"]["compiler"] for r in records}) == 1
    assert len({(r["git"], r["parent"]) for r in records}) == 1
    signatures = {}
    for (number, arm), record in zip(order, records, strict=True):
        split = arm != "direct"
        assert (record["arm"], record["pair"]) == (arm, number)
        assert HASH.fullmatch(record["git"]) and re.fullmatch("[a-f0-9]{40}", record["parent"])
        stats = record["stats"]
        added = work(native, arm, stats)
        consumers_seen = k * n if split else stats["slots"]
        assert record["probe"] == dict(typed=k * n * profile, loads=2 * k * n,
                                       producers=stats["producers"], consumers=consumers_seen)
        for phase, builds in (("seed", k + 3 + split), ("edits", added)):
            cost = record[phase]
            check_time(cost, run["start"]["cores"])
            assert cost["checked"] == n and cost["code"] == 0 and cost["builds"] == builds
            for key in ("load", "endLoad"):
                assert len(cost[key]) == 3 and all(math.isfinite(v) and v >= 0 for v in cost[key])
            signature = cost["derivations"], cost["targets"]
            assert all(HASH.fullmatch(v) for v in signature)
            assert signatures.setdefault((phase, arm), signature) == signature
            if profile and phase == "edits":
                spans = cost["spans"]
                assert spans["publish"]["calls"] == n and spans["nix build"]["calls"] == 1 + split
                assert 0 < spans["nix build"]["sumMs"] <= cost["ms"]
            else:
                assert "spans" not in cost
    assert len(set(signatures.values())) == 4
    return records[0]["git"], records[0]["parent"]


def summary(values):
    return [round(f(values), 3) for f in (median, min, max)]


def comparison(run, phase="edits", arms=ARMS):
    stages = ("seed", "edits") if phase == "both" else (phase,)

    def totals(arm, key):
        return [sum(r[k][key] for k in stages) for r in run["samples"] if r["arm"] == arm]

    times = {a: totals(a, "ms") for a in arms}
    pairs = list(zip(*times.values(), strict=True))
    pct = [100 * (1 - split / baseline) for baseline, split in pairs]
    wins = sum(v > 0 for v in pct)
    losses = sum(v < 0 for v in pct)
    verdict = ("win" if wins >= 5 and median(pct) >= 5 else
               "loss" if losses >= 5 and median(pct) <= -5 else "inconclusive")
    load = [row[stage][key][0] for row in run["samples"] for stage in stages for key in ("load", "endLoad")]
    return dict(verdict=verdict, n=len(pairs), wins=wins, lossCount=losses, savedPercent=summary(pct),
                load=summary(load), cores=run["start"]["cores"],
                ms={k: summary(v) for k, v in times.items()}, savedMs=summary([a - b for a, b in pairs]),
                cpuMs={a: summary(totals(a, "cpuMs")) for a in arms})


def locations(native, group, arm):
    split = arm == "split"
    n, k = native["size"], native["width"]
    readers = consumers(k)
    stats = group["stats"]
    work(native, arm, stats)
    target(group["live"])
    assert group["crossedLinkAndTypeRejected"] is (native["kind"] == "types")
    initial = group["initial"]
    expected = {"compiler", "package-a", "root", *readers}
    if split:
        expected.update("compile:" + r for r in readers)
    assert initial.keys() == expected
    assert re.fullmatch("/nix/store/[a-z0-9]{32}-clot-zones-tree", initial["root"])
    assert re.fullmatch("/nix/store/[a-z0-9]{32}-clot-zone-package-a", initial["package-a"])
    slots = set()
    producers = {}
    paths = set()
    assert group["targets"].keys() == group["outputs"].keys() == native["edits"].keys()
    for i, name in enumerate(native["edits"]):
        profile = profile_at(native, i)
        bound = group["targets"][name]
        target(bound)
        outputs = group["outputs"][name]
        assert outputs.keys() == initial.keys()
        assert outputs["root"] == "/nix/store/" + bound["root"] != initial["root"]
        assert outputs["compiler"] == initial["compiler"] == "/nix/store/" + stats["compiler"]
        assert (outputs["package-a"] == initial["package-a"]) == (profile == "consumer")
        assert re.fullmatch("/nix/store/[a-z0-9]{32}-clot-zone-package-a", outputs["package-a"])
        producers[name] = outputs["package-a"]
        for m in readers:
            key = "compile:" + m if split else m
            if split:
                assert outputs[m] == outputs["root"] and initial[m] == initial["root"]
            suffix = "ts-compile-" if split else "zone-"
            for row in (initial, outputs):
                assert re.fullmatch("/nix/store/[a-z0-9]{32}-clot-" + suffix + m, row[key])
            reused = (profile == "consumer" and m != "package-b") or (split and profile == "implementation")
            assert (outputs[key] == initial[key]) == reused
            slots.add(outputs[key])
        paths.update(outputs.values())
    assert identity(producers) == stats["producerPaths"] and len(set(producers.values())) == stats["producers"]
    assert len(slots) == stats["slots"] and len({v["root"] for v in group["targets"].values()}) == n
    paths.add("/nix/store/" + group["live"]["root"])
    held = group["held"]
    assert held["paths"] == len(paths) == n + stats["slots"] + stats["producers"] + 2
    assert HASH.fullmatch(held["inventory"]) and held["narBytes"] > held["sharedBytes"] > 0
    assert group["writable"] == 11 * n * (1 + k) + 5 * (n // 5) * (native["kind"] == "mixed")
    assert group["probes"] == dict(loads=4 * n * k, typed=2 * n * k, producers=n + stats["producers"],
                                   consumers=n * k + (n * k if split else len(slots)))
    return paths


def daemon(native, data, git):
    common(native, data)
    n = native["size"]
    signatures, used = {}, {}
    for arm in ARMS:
        group = data["arms"][arm]
        used[arm] = locations(native, group, arm)
        assert (group["git"], group["parent"]) == git and identity(data["branches"]) == git[0]
        for i, name in enumerate(native["edits"]):
            row = data["branches"][name]
            assert row["head"] == git_commit(name, row, git[1])
            assert row["changed"] == NAMES[profile_at(native, i)]
        signatures[arm, "live"] = identity(dict.fromkeys(native["edits"], group["live"]))
        signatures[arm, "frozen"] = identity(group["targets"])
        for phase in ("live", "seed", "unchanged", "edits"):
            cost = group["costs"][phase]
            check_time(cost, data["start"]["cores"])
            assert cost["checked"] == n and cost["changed"] == (0 if phase == "unchanged" else n)
            assert cost["code"] == 0 and len(cost["built"]) == cost["builds"]
            assert cost["route"] == ("tracked" if phase == "unchanged" else "nix")
            if phase == "unchanged":
                assert cost["builds"] == 0
            if phase != "seed":
                assert cost["targets"] == signatures[arm, "frozen" if phase == "edits" else "live"]
    first, second = (data["arms"][a] for a in ARMS)
    assert first["stats"]["producerPaths"] == second["stats"]["producerPaths"]
    assert first["live"] == second["live"] and first["held"]["sharedBytes"] == second["held"]["sharedBytes"]
    shared = {r["package-a"] for r in first["outputs"].values()}
    assert used["direct"] & used["split"] == shared | {first["initial"]["compiler"],
                                                       "/nix/store/" + first["live"]["root"]}
    order = [(trial, mode, route, arm) for trial in range(1, 7) for mode in ("live", "frozen")
             for route in (("tracked", "nix") if trial % 2 else ("nix", "tracked"))
             for arm in (ARMS if trial % 2 else reversed(ARMS))]
    times = {}
    for keys, row in zip(order, data["replay"], strict=True):
        assert keys == tuple(row[k] for k in ("trial", "mode", "route", "arm"))
        _, mode, route, arm = keys
        check_time(row, data["start"]["cores"])
        assert row["checked"] == n and row["code"] == row["changed"] == row["builds"] == 0
        assert row["built"] == [] and row["targets"] == signatures[arm, mode]
        times.setdefault(mode + "-" + route, {}).setdefault(arm, []).append(row["ms"])
    original_hits = split_hits = same_files = 0
    rebuilt = {}
    for i, (name, delta) in enumerate(native["edits"].items()):
        for reader in consumers(native["width"]):
            old_hit = first["outputs"][name][reader] == first["initial"][reader]
            key = "compile:" + reader
            hit = second["outputs"][name][key] == second["initial"][key]
            unchanged = not any(p.startswith("packages/" + reader + "/") for p in delta)
            assert not old_hit or hit
            assert not hit or unchanged
            original_hits += old_hit
            split_hits += hit
            same_files += unchanged
            if unchanged and not hit:
                category = profile_at(native, i)
                rebuilt[category] = rebuilt.get(category, 0) + 1
    count = n * native["width"]
    assert original_hits + first["stats"]["newConsumers"] == count
    assert split_hits + second["stats"]["newConsumers"] == count
    warm = {mode: {arm: summary(rows) for arm, rows in router.items()} for mode, router in times.items()}
    return dict(replayMs=warm, held={a: data["arms"][a]["held"] for a in ARMS},
                unchanged=same_files, originalHits=original_hits, splitHits=split_hits, identicalRebuilt=rebuilt)
