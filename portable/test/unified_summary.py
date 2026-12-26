"""Validate the paired trial receipts and summarize ratios from individual pairs."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from statistics import median

ARMS = ("nix", "tracked")
STEPS = ("admit", "fresh", "repeat", "irrelevant", "novel", "crossover", "revert")


def triplet(values):
    return [round(v, 3) for v in (min(values), median(values), max(values))]


def valid(sample):
    return sample["code"] == 0 and all(math.isfinite(sample[k]) and sample[k] > 0 for k in ("ms", "cpuMs"))


def compare(pairs):
    ratios = [row["nix"]["ms"] / row["tracked"]["ms"] for row in pairs]
    result = dict(ratio=triplet(ratios), wins=sum(x > 1 for x in ratios))
    for arm in ARMS:
        result[arm] = {field: triplet([row[arm][field] for row in pairs]) for field in ("ms", "cpuMs", "builds")}
    return result


def order(rows):
    assert len(rows) >= 10
    for i, row in enumerate(rows):
        assert tuple(row["order"]) == (ARMS[::-1] if i % 2 else ARMS)
        assert set(row["samples"]) == set(ARMS)


def benchmark(data):
    assert data["before"]["daemon"]["url"] == data["after"]["daemon"]["url"] == "daemon"
    warm = data["warm"]
    cold = data["cold"]
    assert data["errors"] == 0 and len(data["profiles"]) == 3
    assert data["commands"] == len(ARMS) * (len(STEPS) * len(warm) + len(cold))
    order(warm)
    if cold:
        assert len(warm) == len(cold)
        order(cold)
    original = warm[0]["targets"]["base"]
    new = set()
    for i, row in enumerate(warm):
        assert tuple(row["assignment"]) == (ARMS[::-1] if (i // 2) % 2 else ARMS)
        assert row["targets"]["base"] == original
        for mode in ARMS:
            target = row["targets"][mode]
            assert target["root"] != original["root"] and target["root"] not in new
            assert target["plan_sha256"] == target["inputs_sha256"] != original["plan_sha256"]
            new.add(target["root"])
            samples = row["samples"][mode]
            assert set(samples) == set(STEPS)
            for step, sample in samples.items():
                hit = mode == "tracked" and step in ("fresh", "repeat", "irrelevant", "revert")
                expected = mode if step == "novel" else ("tracked" if mode == "nix" else "nix")
                key = expected if step in ("novel", "crossover") else "base"
                assert sample["target"] == row["targets"][key]
                assert sample["route"] == ("tracked" if hit else "nix")
                assert sample["changed"] == (step not in ("repeat", "irrelevant"))
                assert sample["builds"] == (4 if step == "novel" else 0)
                assert valid(sample)
    for pair in cold:
        assert pair["equal"] and pair["narCount"] == 22 and pair["plan"] == original["plan_sha256"]
        assert pair["samples"]["nix"]["target"] == pair["samples"]["tracked"]["target"]
        for sample in pair["samples"].values():
            assert sample["target"]["plan_sha256"] == pair["plan"]
            assert valid(sample) and sample["builds"] == 23 and sample["route"] == "nix" and sample["changed"]
    for profile in data["profiles"]:
        for stage in ("admit", "explicit", "retained"):
            calls = [key for key, _ in profile[stage]["spans"] if key.startswith("nix")]
            required = ["nix build", "nix path-info", "nix store"]
            if stage == "admit":
                required.append("nix-store")
            assert sorted(calls) == (sorted(required) if stage != "retained" else [])
            assert sum(key == "select" for key, _ in profile[stage]["spans"]) == 1
    results = {step: compare([{arm: row["samples"][arm][step] for arm in ARMS} for row in warm])
               for step in STEPS}
    if cold:
        results["cold"] = compare([row["samples"] for row in cold])
    for edit in ("novel", "crossover"):
        results[edit].pop("ratio")
        results[edit].pop("wins")
    for label, steps in (("admitAndFresh", ("admit", "fresh")), ("sequence", STEPS)):
        results[label] = compare([{arm: {field: sum(row["samples"][arm][s][field] for s in steps)
                                         for field in ("ms", "cpuMs", "builds")} for arm in ARMS} for row in warm])
    fresh = results["fresh"]
    paired = [row["samples"]["nix"]["fresh"]["ms"] / row["samples"]["tracked"]["fresh"]["ms"] for row in warm]
    passed = fresh["wins"] * 5 >= 4 * len(warm) and median(paired) > 2
    return dict(pairs=len(warm), passed=passed, results=results)


def cohort(data):
    assert data["before"]["daemon"]["url"] == data["after"]["daemon"]["url"] == "daemon"
    size, rows = data["size"], data["rounds"]
    assert size >= 3 and len(rows) == 12
    modes = ("nix", "tracked", "batch", "npm")
    orders = [tuple(row["order"]) for row in rows]
    assert all(len(order) == 4 and set(order) == set(modes) for order in orders)
    assert len(set(orders)) == 12
    neighbors = Counter(pair for order in orders for pair in zip(order, order[1:]))
    assert len(neighbors) == 12 and set(neighbors.values()) == {3}
    for column in zip(*orders):
        assert Counter(column) == {key: 3 for key in modes}
    assert set(Counter(tuple(k for k in o if k != "npm") for o in orders).values()) == {2}
    receipt = hashlib.sha256(json.dumps(data["target"], sort_keys=True).encode()).hexdigest()
    totals = {key: [] for key in modes}
    native = ["lib", "binding", "spare", "typescript", "app"]
    for row in rows:
        assert set(row["arms"]) == set(row["order"]) == set(modes)
        for mode, group in row["arms"].items():
            trials = group["samples"]
            assert group["links"] == (0 if mode == "npm" else size + 1)
            assert group["checked"] == size
            assert all(math.isfinite(group[k]) and group[k] > 0 for k in ("ms", "firstMs", "warmMs"))
            assert abs(group["ms"] - group["firstMs"] - group["warmMs"]) < 0.002
            if mode == "npm":
                assert [event["owner"] for event in trials] == native * size
            else:
                assert len(trials) == (2 if mode == "batch" else size)
                for i, event in enumerate(trials):
                    assert event["receipt"] == receipt
                    if mode == "batch" and i:
                        assert event["action"] == "activate-many" and event["changed"] == event["total"] == size - 1
                    else:
                        assert event["observations"] == 21 and event["changed"] is True
                        assert event["route"] == ("tracked" if i and mode == "tracked" else "nix")
            assert all(valid(t) and t["builds"] == 0 for t in trials)
            split = len(native) if mode == "npm" else 1
            for phase, events in (("firstMs", trials[:split]), ("warmMs", trials[split:])):
                assert group[phase] >= sum(t["ms"] - 0.001 for t in events)
            totals[mode].append(dict(ms=group["ms"], firstMs=group["firstMs"], warmMs=group["warmMs"],
                                     cpuMs=sum(t["cpuMs"] for t in trials), commands=len(trials)))
    costs = {mode: {k: triplet([r[k] for r in groups]) for k in groups[0]} for mode, groups in totals.items()}
    ratios = {}
    for mode in ("nix", "tracked", "npm"):
        pairs = list(zip(totals[mode], totals["batch"]))
        comparisons = {k: triplet([a[k] / b[k] for a, b in pairs]) for k in ("ms", "warmMs")}
        halves = [triplet([a["ms"] / b["ms"] for a, b in part]) for part in (pairs[:6], pairs[6:])]
        ratios[mode] = dict(**comparisons, halves=halves, wins=sum(a["ms"] > b["ms"] for a, b in pairs))
    passed = ratios["tracked"]["wins"] >= 10 and median(a["ms"] / b["ms"] for a, b in
                                                         zip(totals["tracked"], totals["batch"])) >= 1.25
    return dict(costs=costs, versusBatch=ratios, passed=passed, size=size, rounds=len(rows))


def summary(data):
    if "rounds" in data:
        group_summary(cohort(data))
        return
    report = benchmark(data)
    print("Median wall times per operation in milliseconds")
    for step, result in report["results"].items():
        details = (f'    paired {result["ratio"][1]:.2f}x    wins {result["wins"]}/{report["pairs"]}'
                   if "ratio" in result else "    different versions")
        print(f'{step:>14}    explicit {result["nix"]["ms"][1]:8.2f}    tracked {result["tracked"]["ms"][1]:8.2f}'
              + details)
    print("Fresh reuse threshold", "passed" if report["passed"] else "missed")


def group_summary(batch):
    print(f'{batch["size"]} linked worktrees, first admission included, {batch["rounds"]} balanced rounds')
    for name, cost in batch["costs"].items():
        print(f'{name:>14}    total {cost["ms"][1]:9.2f} ms    first {cost["firstMs"][1]:7.2f} ms'
              f'    remaining {cost["warmMs"][1]:9.2f} ms')
    for key, row in batch["versusBatch"].items():
        lo, ratio, hi = row["ms"]
        print(f'{key:>14} / batch    {ratio:6.2f}x   range {lo:.2f} to {hi:.2f}x'
              f'   wins {row["wins"]}/{batch["rounds"]}')
    print("Batch threshold", "passed" if batch["passed"] else "missed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    summary(json.loads(args.file.read_bytes()))
