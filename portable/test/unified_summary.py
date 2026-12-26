"""Validate the paired trial receipts and summarize ratios from individual pairs."""
import argparse
import json
from pathlib import Path
from statistics import median

ARMS = ("nix", "tracked")
STEPS = ("admit", "fresh", "repeat", "irrelevant", "novel", "crossover", "revert")


def triplet(values):
    return [round(v, 3) for v in (min(values), median(values), max(values))]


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
                assert sample["ms"] > 0 and sample["cpuMs"] > 0 and sample["code"] == 0
    for pair in cold:
        assert pair["equal"] and pair["narCount"] == 22 and pair["plan"] == original["plan_sha256"]
        assert pair["samples"]["nix"]["target"] == pair["samples"]["tracked"]["target"]
        for sample in pair["samples"].values():
            assert sample["target"]["plan_sha256"] == pair["plan"]
            assert sample["code"] == 0 and sample["builds"] == 23 and sample["route"] == "nix" and sample["changed"]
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
    passed = fresh["wins"] * 5 >= 4 * len(warm) and fresh["ratio"][1] > 2
    return dict(pairs=len(warm), passed=passed, results=results)


def summary(data):
    report = benchmark(data)
    print("Median wall times per operation in milliseconds")
    for step, result in report["results"].items():
        details = (f'    paired {result["ratio"][1]:.2f}x    wins {result["wins"]}/{report["pairs"]}'
                   if "ratio" in result else "    different versions")
        print(f'{step:>14}    explicit {result["nix"]["ms"][1]:8.2f}    tracked {result["tracked"]["ms"][1]:8.2f}'
              + details)
    print("Fresh reuse threshold", "passed" if report["passed"] else "missed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    summary(json.loads(args.file.read_bytes()))
