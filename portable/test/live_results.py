"""Replay the recorded pnpm, Node and Nix workspace checks on Apple Silicon."""
import argparse
import json
import re
from statistics import median

from branch_records import MAC, SIZES, TREE, check_time, same_machine
from fixture import ROOT
from live_native import CONSUMERS
from live_observe import profile, stamp, values
from unified_results import check_store

DATA = ROOT / "docs/live"
PHASES = ("base", "write", "replace", "refresh")
TIMED = ("unchanged", "single", "one", "all")
ARMS = ("tracked", "nix")
HASH = re.compile("[0-9a-f]{64}")


def read(name):
    return json.loads((DATA / f"{name}.json").read_bytes())


def release(data, reference, size):
    assert data["schema"] == 1 and data["size"] == size
    assert data["source"]["dirty"] is False and re.fullmatch("[a-f0-9]{40}", data["source"]["head"])
    assert data["cli"] == reference["cli"]
    assert re.fullmatch("/nix/store/[0-9a-z]{32}-clot-portable/bin/clot", data["cli"])


def machine(data, reference, size):
    release(data, reference, size)
    assert data["start"]["daemon"]["url"] == "daemon"
    same_machine(reference, data)


def check_cost(row, data, targets, changes, *, builds=False):
    check_time(row, data["start"]["cores"])
    assert row["code"] == 0 and row["routes"] == len(targets) and row["changed"] == changes
    assert row["targets"] == stamp(targets)
    assert row["builds"] == len(row["built"]) == len(set(row["built"]))
    assert all(re.fullmatch(r"[0-9a-z]{32}-clot-[a-z0-9.-]+\.drv", name) for name in row["built"])
    assert builds or not row["built"]


def objects(cases):
    slots = {}
    seen = {}
    for name, row in cases.items():
        anchor = row["anchor"]
        paths = row["outputs"]
        expected = {"root": name, "app": name}
        assert paths["root"] == "/nix/store/" + row["frozen"]["root"]
        for owner, patch in zip(CONSUMERS, row["patch"], strict=True):
            pin = "pin-" + owner
            assert paths[pin].endswith(f"-clot-{pin}-provider-1.0.{patch}")
            reader = "reader" if anchor == owner else "ctx-" + owner
            expected[pin] = expected[reader] = patch
            expected[owner] = (reader, patch)
        assert paths.keys() == expected.keys()
        for role, key in expected.items():
            path = paths[role]
            if role not in ("root", "pin-lib", "pin-binding"):
                assert path.endswith("-clot-zone-" + role)
            assert seen.setdefault(path, (role, key)) == (role, key)
            assert slots.setdefault(role, {}).setdefault(key, path) == path
    return {key: len(paths) for key, paths in slots.items()}


def qualify(data, complete, size):
    machine(data, complete, size)
    assert data["source"] == complete["source"]
    cases = data["cases"]
    options = dict(profile(i) for i in range(size))
    assert list(cases) == list(options)
    for name, row in cases.items():
        assert row == complete["cases"][name]
        assert tuple(row["patch"]) == options[name]["patch"] and row["anchor"] == options[name]["anchor"]
        assert row["observed"] != row["edited"]
    for field in ("tree", "head", "lock", "edited", "observed"):
        keys = {r[field] for r in cases.values()}
        width = 40 if field in ("head", "tree") else 64
        assert len(keys) == size and all(re.fullmatch("[0-9a-f]{%d}" % width, k) for k in keys)
    targets = [case[mode] for case in cases.values() for mode in ("live", "frozen")]
    for t in targets:
        assert t["system"] == MAC and TREE.fullmatch(t["root"]) and TREE.fullmatch(t["drv"].removesuffix(".drv"))
        assert t["drv"].endswith(".drv") and t["inputs_sha256"] == t["plan_sha256"]
        assert HASH.fullmatch(t["plan_sha256"]) and HASH.fullmatch(t["closure_sha256"])
    for field in ("root", "drv", "plan_sha256", "closure_sha256"):
        assert len({t[field] for t in targets}) == size * 2
    counts = objects(cases)
    assert data["counts"] == counts
    providers = sum(counts["pin-" + owner] for owner in CONSUMERS)
    readers = counts["reader"] + sum(counts.get("ctx-" + owner, 0) for owner in CONSUMERS)
    digests = {phase: stamp({k: values(k, v, phase) for k, v in options.items()}) for phase in PHASES}
    assert len(set(digests.values())) == 4 and list(data["references"]) == list(data["observed"]) == list(PHASES)
    for phase, digest in digests.items():
        assert data["references"][phase] == dict(readers=size * 2, providers=size * 2, digest=digest)
        assert data["observed"][phase] == dict(
            live=dict(readers=size * 2, providers=providers, digest=digest),
            frozen=dict(readers=readers, providers=providers, digest=digests["base"]))
    for phase in ("live", "frozen", "warm", "refresh"):
        mode = "frozen" if phase == "frozen" else "live"
        check_cost(data["costs"][phase], data, {k: row[mode] for k, row in cases.items()},
                   0 if phase == "warm" else size, builds=phase in ("live", "frozen"))
    return dict(live=size * 2, frozen=readers, providers=providers, paths=sum(counts.values()) + size,
                roots=size * 2, locks=size)


def store(data):
    targets = {case[mode]["root"]: case[mode] for case in data["cases"].values() for mode in ("live", "frozen")}
    records, covers = check_store(targets)
    for case in data["cases"].values():
        output = case["outputs"]
        live = case["live"]["root"]
        assert covers[live] == {"/nix/store/" + live, output["pin-lib"], output["pin-binding"]}
        assert covers[case["frozen"]["root"]] == set(output.values())
    assert len(records) == sum(data["counts"].values()) + data["size"]
    return dict(paths=len(records), roots=len(covers), narHashes=len({v["narHash"] for v in records.values()}))

def interval(rows):
    wall = [r["ms"] for r in rows]
    return dict(median=round(median(wall), 3), minimum=min(wall), maximum=max(wall),
                cpu=round(median(r["cpuMs"] for r in rows), 3))


def timings(data, bench):
    size, rounds = data["size"], bench["rounds"]
    machine(bench, data, size)
    cases = data["cases"]
    inputs = {k: {name: row[name] for name in ("head", "tree", "patch", "anchor", "lock")} for k, row in cases.items()}
    pins = {k: {name: row["outputs"]["pin-" + name] for name in CONSUMERS} for k, row in cases.items()}
    targets = {k: row["live"] for k, row in cases.items()}
    assert bench["inputs"] == stamp(inputs) and bench["pins"] == stamp(pins)
    assert bench["observed"] == data["observed"]["base"]["live"]
    check_cost(bench["setup"], bench, targets, size)
    assert rounds >= 5 and len(bench["samples"]) == rounds * len(TIMED) * len(ARMS)
    for arm in ARMS:
        calls = {key: item["calls"] for key, item in bench["traces"][arm].items()}
        assert calls["select compile-many"] == 1
        assert all(calls[key] == size for key in ("install", "stage", "prepare", "confirm"))
        assert {key: v for key, v in calls.items() if key.startswith("nix")} == (
            {} if arm == "tracked" else {"nix build": 1, "nix path-info": 1, "nix store": 1})
    samples = iter(bench["samples"])
    result = {phase: {arm: [] for arm in ARMS} for phase in TIMED}
    for i in range(rounds):
        key = list(cases)[i * 17 % size]
        for j in range(len(TIMED)):
            index = (i + j) % len(TIMED)
            phase = TIMED[index]
            count = {"unchanged": 0, "single": 1, "one": 1, "all": size}[phase]
            rows = {key: targets[key]} if phase == "single" else targets
            for order in range(2):
                arm = ARMS[(order + i + index) % 2]
                row = next(samples)
                assert (row["round"], row["position"], row["phase"], row["order"], row["arm"]) == (i, j, phase, order, arm)
                check_cost(row, bench, rows, count)
                result[phase][arm].append(row)
    return dict(source=bench["source"], rounds=rounds, samples=len(bench["samples"]), errors=0,
                receipts=sum(r["routes"] for r in bench["samples"]), changed=sum(r["changed"] for r in bench["samples"]),
                phases={p: {a: interval(samples) for a, samples in arms.items()} for p, arms in result.items()})


def rebuilt(data, trial, counts):
    size = data["size"]
    release(trial, data, size)
    ci = counts["paths"] - size
    providers = counts["providers"]
    assert trial["ciFirst"] == dict(frozen=ci, live=size)
    assert trial["liveFirst"] == dict(live=providers + size, frozen=ci - providers)
    assert trial["afterLive"] == ci and trial["afterCI"] == 0
    assert HASH.fullmatch(trial["original"]) and trial["original"] == trial["rebuilt"]
    assert list(trial["observed"]) == list(PHASES)
    for phase, actual in trial["observed"].items():
        assert actual["providers"] == providers and actual["readers"] == counts["frozen"] + counts["live"]
        assert stamp(actual["values"]) == data["references"][phase]["digest"]
    return dict(source=trial["source"]["head"], combined=counts["live"] + counts["frozen"],
                before=counts["paths"], afterLive=ci, afterCI=0, reproduced=trial["rebuilt"])


def report(live):
    sizes = {n: read(n) for n in SIZES}
    full = sizes[100]
    result = dict(source=full["source"], cli=full["cli"],
                  sizes={n: qualify(data, full, n) for n, data in sizes.items()},
                  timings=timings(full, read("trials")))
    result["rebuild"] = {n: rebuilt(data, read(f"rebuild-{n}"), result["sizes"][n]) for n, data in sizes.items()}
    if live:
        result["verified"] = store(full)
    return result, full


def show(result):
    print("Apple Silicon   pnpm workspaces  ·  " + result["source"]["head"])
    for size, row in result["sizes"].items():
        print(f'{size:3} locks   {row["live"]:3} live readers   {row["frozen"]:2} frozen readers'
              f'   {row["providers"]:2} providers   {row["paths"]:3} Nix paths')
    cold = result["rebuild"][100]
    print(f'{cold["combined"]} live and CI readers in one cache. Reproduced all {cold["before"]} outputs after collection.')
    totals = result["timings"]
    print(f'{totals["rounds"]} paired rounds, {totals["samples"]} CLI calls, {totals["receipts"]} receipts,'
          f' {totals["changed"]} selector changes, {totals["errors"]} errors')
    print("Elapsed milliseconds, median [min, max]. Retained checks and forced Nix verification do different work.")
    for phase, arms in totals["phases"].items():
        for arm, row in arms.items():
            print(f'{phase:10} {arm:7} {row["median"]:9.2f}  [{row["minimum"]:8.2f}, {row["maximum"]:8.2f}]')
    if "verified" in result:
        print("Verified offline through Nix", result["verified"])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="recheck the installed Nix derivations and closures")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result, full = report(args.live)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        show(result)
