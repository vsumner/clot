"""Replay the recorded pnpm, Node and Nix workspace checks on Apple Silicon."""
import argparse
import json
from pathlib import Path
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


def expand(original, proof, keys):
    assert proof["fields"].keys() == set(keys.split())
    result = original | proof["fields"]
    assert stamp(result) == proof["digest"]
    return result


def confirmation(sizes):
    saved = read("confirmation")
    controls = saved["qualifications"]
    repeated = {n: expand(sizes[n], controls[str(n)], "source cli start end preparationMs costs") for n in SIZES}
    full = repeated[100]
    same_machine(sizes[100], full)
    counts = {n: qualify(result, full, n) for n, result in repeated.items()}
    for result in repeated.values():
        assert not any(row["built"] for row in result["costs"].values())
    second = expand(read("rebuild-100"), saved["rebuild"], "source cli original rebuilt")
    assert second["source"] == full["source"] == saved["trials"]["source"]
    return dict(source=full["source"], cli=full["cli"], timings=timings(full, saved["trials"]),
                rebuild=rebuilt(full, second, counts[100]))


def controls(data, counts):
    import live_model

    proof = read("controls")
    seen = proof["workspace"]
    manager = seen["native"]
    assert manager["versions"] == dict(node=data["start"]["node"], pnpm="12.9.0")
    assert len(set(manager["locks"].values())) == 5 and seen["planning"] == 32 and seen["controls"] == 18
    first, edit, entry = [seen["frozen"][name]["outputs"] for name in ("initial", "readerEdit", "entryEdit")]
    assert {k for k in first if first[k] == edit[k]} == {"pin-binding", "pin-lib"}
    assert {k for k in edit if edit[k] != entry[k]} == {"root", "app"}
    for case, owner in zip(seen["paired"], CONSUMERS, strict=True):
        live, ci = case["live"], case["frozen"]
        assert live["bindings"] == ci["bindings"] and live["bindings"][owner]["reader"] == "reader"
        assert live["observed"] == ci["observed"]
        changed = [r["key"] for r, after in zip(live["observed"], case["refreshed"], strict=True) if r != after]
        assert changed == ["reader/index.js"]
        assert len(live["paths"]) == 3 and len(ci["paths"]) == 8
        assert set(live["outputs"].values()) & set(ci["outputs"].values()) == {
            ci["outputs"]["pin-" + name] for name in CONSUMERS}
    assert not seen["variants"]["linked"]["refresh"] and seen["variants"]["all-contexts"]["refresh"]
    assert seen["growth"]["providers"] == ["provider@1.0.0", "provider@1.0.0", "provider@1.0.1"]
    same = seen["same_version"]
    assert len(set(same["archives"])) == len(set(same["locks"])) == 2
    assert same["changed"] == dict(live=["pin-binding", "root"],
                                   frozen=["app", "binding", "ctx-binding", "pin-binding", "root"])
    assert same["identity"]["pnpm"] == dict(workers=3, loads=6, paths=6, sharedCacheHits=0, workerCacheHits=0)
    assert same["identity"]["clot"] == dict(workers=6, loads=12, paths=3, sharedCacheHits=9, workerCacheHits=0)
    retention = proof["retention"]
    assert live_model.check() == retention["model"]
    assert [(r["live"], r["released"]) for r in retention["checkpoints"].values()] == [
        (9, 0), (10, 0), (9, 1), (10, 0), (16, 0), (9, 7), (0, 9)]
    kept = proof["kept"]
    assert kept["checkouts"] == 100 and kept["readers"] == counts["live"] + counts["frozen"]
    assert kept["verified"] == dict(roots=counts["roots"], paths=counts["paths"], narHashes=400)
    assert kept["identity"] == dict(workers=200, loads=400, paths=20, sharedCacheHits=380, workerCacheHits=0)
    return dict(**manager["versions"], planning=seen["planning"], refusals=seen["controls"],
                sameVersion=same, retention=retention), kept


def export(result, data):
    template = Path(__file__).with_name("live_review.html").read_text()
    platform = dict(node=data["start"]["node"], nix=data["start"]["daemon"]["version"],
                    pnpm=result["controls"]["pnpm"])
    content = dict(cases=data["cases"], observed=read("rebuild-100")["observed"],
                   timing=result["confirmation"]["timings"]["phases"], platform=platform,
                   rebuilt=result["rebuild"][100], isolated=result["kept"]["identity"])
    payload = json.dumps(content, separators=(",", ":")).replace("<", "\\u003c")
    assert template.count("__CLOT_LIVE__") == 1
    target = ROOT / ".lab/portable/live-review.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(template.replace("__CLOT_LIVE__", payload))
    print(target.relative_to(ROOT))


def same_lock(full, second):
    runs = read("shared")
    assert list(runs) == [str(n) for n in SIZES]
    case = full["cases"]["work-001"]
    base = read("rebuild-100")["observed"]["base"]["values"]["work-001"]
    records = {}
    for size in SIZES:
        run = runs[str(size)]
        release(run, second, size)
        assert run["head"] == runs["2"]["head"] and re.fullmatch("[a-f0-9]{40}", run["head"])
        assert run["source"] == runs["2"]["source"]
        assert all(run[k] == case[k] for k in ("tree", "lock", "live", "frozen"))
        assert run["kept"] == ["pin-binding", "pin-lib"]
        target = run["changed"]
        assert TREE.fullmatch(target["root"]) and TREE.fullmatch(target["drv"].removesuffix(".drv"))
        assert target["drv"].endswith(".drv") and target["system"] == MAC
        assert target["inputs_sha256"] == target["plan_sha256"]
        for key in ("plan_sha256", "closure_sha256"):
            assert HASH.fullmatch(target[key])
        keys = list(full["cases"])[:size]
        assert run["fork"] == keys[size // 2]
        samples = run["samples"]
        assert len(samples) == len(set(samples)) == 3 * size + 3
        rows = {k + suffix: base for k in keys for suffix in ("", "-ci")}
        assert samples[0] == stamp(rows)
        for step, digest in enumerate(samples[1:-2]):
            phase, i = divmod(step, size)
            slot = (i, size - i - 1, 17 * i % size)[phase]
            name = keys[slot]
            direct = "write" if phase == 0 else "save"
            peer = "save" if phase == 2 else "write"
            rows[name] = dict(lib=base["lib"] | {"edit": name + "-" + direct},
                              binding=base["binding"] | {"edit": name + "-" + peer}, sameReader=False)
            assert digest == stamp(rows)
        key = run["fork"]
        rows[key + "-ci"] = rows[key]
        assert samples[-2] == stamp(rows)
        rows[key + "-ci"] = rows[key] = base
        assert samples[-1] == stamp(rows)
        records[size] = dict(states=len(samples), appChecks=4 * size * len(samples), changed=key)
    targets = [case["live"], case["frozen"], *(r["changed"] for r in runs.values())]
    for key in ("root", "drv", "plan_sha256", "closure_sha256"):
        assert len({t[key] for t in targets}) == len(targets)
    return records


def report(live):
    sizes = {n: read(n) for n in SIZES}
    full = sizes[100]
    result = dict(source=full["source"], cli=full["cli"],
                  sizes={n: qualify(data, full, n) for n, data in sizes.items()},
                  timings=timings(full, read("trials")))
    result["rebuild"] = {n: rebuilt(data, read(f"rebuild-{n}"), result["sizes"][n]) for n, data in sizes.items()}
    result["confirmation"] = confirmation(sizes)
    result["shared"] = same_lock(full, result["confirmation"])
    result["controls"], result["kept"] = controls(full, result["sizes"][100])
    if live:
        result["verified"] = store(full)
        assert result["verified"] == result["kept"]["verified"]
    return result, full


def show(result):
    print("Apple Silicon   pnpm workspaces  ·  " + result["source"]["head"])
    for size, row in result["sizes"].items():
        print(f'{size:3} locks   {row["live"]:3} live readers   {row["frozen"]:2} frozen readers'
              f'   {row["providers"]:2} providers   {row["paths"]:3} Nix paths')
    shared = result["shared"][100]
    print(f'One lock across 100 checkouts. {shared["states"]} states, {shared["appChecks"]:,} app checks across both orders.')
    cold = result["rebuild"][100]
    print(f'{cold["combined"]} live and CI readers in one cache. Reproduced all {cold["before"]} outputs after collection.')
    identity = result["kept"]["identity"]
    print(f'{identity["sharedCacheHits"]} shared-cache hits, {identity["workerCacheHits"]} cross-app hits in'
          f' {identity["workers"]} Node workers on the same {identity["paths"]} provider paths.')
    print("Matched the original branches, values, derivations and output paths on", result["confirmation"]["source"]["head"])
    totals = result["confirmation"]["timings"]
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
    presentation = parser.add_mutually_exclusive_group()
    presentation.add_argument("--json", action="store_true")
    presentation.add_argument("--html", action="store_true", help="write a self-contained local review page")
    args = parser.parse_args()
    result, full = report(args.live)
    if args.html:
        export(result, full)
    elif args.json:
        print(json.dumps(result, indent=2))
    else:
        show(result)
