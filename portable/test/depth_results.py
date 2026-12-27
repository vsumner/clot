"""Validate local Floating UI receipts and reproduce the paired comparisons."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

from depth_counts import ARMS
from depth_evidence import check_daemon, check_native, paired, series
from depth_fixture import LAB
from depth_paths import TOOLS, slot
from fixture import ROOT
from ts_fixture import identity

DATA = LAB / "results"
CATALOG = ROOT / "docs/depth/receipts.json"
PRIMARY = ("leaf-100", "mixed-100", "types-100", "mixed-100-uneven")
COST = "leaf-20-uneven"
ALL = (*PRIMARY, COST)


def read(name, catalog):
    path = DATA / (name + ".json")
    if not path.is_file():
        raise SystemExit(f"Missing local receipt {path}. See docs/depth/README.md for the full run.")
    item = json.loads(path.read_bytes())
    catalog[name] = identity(item)
    return item


def label(kind, size, uneven):
    return kind + "-" + str(size) + ("-uneven" if uneven else "")


def controls(name):
    if name == COST:
        yield "cost", 4
        return
    yield "base", 4
    if name != "leaf-100":
        yield "source", 4
    yield "base", 8


def load(name, catalog):
    native = read("native-" + name, catalog)
    assert label(native["kind"], native["size"], native["uneven"]) == name
    daemon = read("qualify-" + name, catalog)
    tests = {}
    for control, jobs in controls(name):
        key = (control + "-" if control != "base" else "") + name + ("-j8" if jobs == 8 else "")
        profile = read("profile-" + key, catalog)
        series_key = "pairs-" + key
        trials = [read(series_key, catalog)]
        if (DATA / (series_key + "-reverse.json")).exists():
            trials.append(read(series_key + "-reverse", catalog))
        tests[control, jobs] = profile, trials
    return native, daemon, tests


def evaluate(native, daemon, tests):
    check_native(native)
    warm = check_daemon(native, daemon)
    results = {}
    for (control, jobs), (profile, trials) in tests.items():
        runs = [series(native, daemon, profile, run, control=control, jobs=jobs, reverse=bool(i))
                for i, run in enumerate(trials)]
        calls = {r["edits"]["verdict"] for r in runs}
        results[f"{control}-{jobs}"] = dict(arms=ARMS[control], runs=runs,
                                          verdict=next(iter(calls)) if len(calls) == 1 else "inconclusive")
    held = {arm: d["held"] for arm, d in daemon["arms"].items()}
    return dict(warm=warm, held=held, tests=results,
                checks=dict(files=native["size"] * len(native["original"]), typed=native["probes"]["typed"],
                            linked=native["size"], treeProbes=2 * native["size"], lock=native["focusedLock"]))


def check_extension(plain, extended):
    native, baseline, _ = plain
    wide, expanded, _ = extended
    assert native["kind"] == wide["kind"] and wide["edits"].items() <= native["edits"].items()
    for arm, data in expanded["arms"].items():
        initial = baseline["arms"][arm]
        before = {"base": initial["initial"], **initial["outputs"]}
        after = {"base": data["initial"], **data["outputs"]}
        keys = [*TOOLS, *(slot(name, arm == "layered") for name in ("utils", "core", "dom"))]
        for edit, fields in after.items():
            assert fields["root"] != before[edit]["root"]
            for key in keys:
                assert fields[key] == before[edit][key], ("upstream path changed", arm, edit, key)
        for edit, target in data["targets"].items():
            assert all(target[k] != initial["targets"][edit][k] for k in ("drv", "plan_sha256"))


def check_coverage(records):
    reference = records["mixed-100"][0]
    wide = records["mixed-100-uneven"][0]
    for name, (native, daemon, _) in records.items():
        assert native["source"] == reference["source"] and daemon["tools"] == records["mixed-100"][1]["tools"]
        assert native["start"]["daemon"] == reference["start"]["daemon"]
        peer = wide if native["uneven"] else reference
        for field in ("focusedLock", "projected", "original", "pnpm", "node"):
            assert native[field] == peer[field]
        for edit, delta in native["edits"].items():
            if name == "mixed-100-uneven" or reference["edits"].get(edit, {}).keys() == delta.keys():
                assert reference["edits"][edit] == delta
    assert reference["focusedLock"] != wide["focusedLock"]
    seen = {}
    for native, daemon, _ in records.values():
        for arm, data in daemon["arms"].items():
            for key, branch in daemon["branches"].items():
                observation = data["targets"][key], data["outputs"][key]
                assert seen.setdefault((arm, branch["head"]), observation) == observation
    for name in ("leaf-100", "types-100"):
        mixed, pure = (records[k][1]["branches"] for k in ("mixed-100", name))
        common = {key for key in mixed if mixed[key] == pure[key]}
        assert len(common) == 25
    check_extension(records["mixed-100"], records["mixed-100-uneven"])
    check_extension(records["leaf-100"], records[COST])


def faults(records):
    n, d, tests = records["mixed-100"]
    trace, (run, *_) = tests["base", 4]
    keys = list(n["edits"])

    def rejected(source, verify, cases):
        for path, value in cases:
            data = deepcopy(source)
            node = data
            for k in path[:-1]:
                node = node[k]
            assert node[path[-1]] != value
            node[path[-1]] = value
            try:
                verify(data)
            except AssertionError:
                continue
            raise AssertionError(f"accepted {path}")
        return len(cases)

    count = rejected(n, check_native, [
        (("probes", "typed"), 0), (("edits", keys[0]), {}), (("rawLock",), "a" * 64)])
    count += rejected(d, lambda v: check_daemon(n, v), [
        (("branches", keys[0], "head"), "a" * 40),
        (("arms", "layered", "outputs", keys[0], "utils"), d["arms"]["direct"]["outputs"][keys[1]]["utils"]),
        (("replay", 0, "builds"), 1), (("replay", 0, "targets"), "b" * 64),
        (("arms", "direct", "writable"), 0),
        (("arms", "direct", "costs", "seed", "targets"), d["arms"]["direct"]["costs"]["live"]["targets"])])
    count += rejected(trace, lambda v: paired(n, d, v, "base", 4, True), [
        (("samples",), []), (("samples", 0, "compiles", 0, "start"), -1),
        (("samples", 0, "compiles", 0, "cpuMs"), float("inf")),
        (("samples", 0, "compiles", 0, "project"), "zone-utils"),
        (("samples", 1, "compiles", 0, "exit"), 2),
        (("samples", 0, "compiles", 1, "start"), 10 ** 18),
        (("samples", 0, "edits", "spans", "nix build", "sumMs"), 1),
        (("samples", 0, "edits", "spans", "select compile-many", "calls"), 0),
        (("samples", 0, "edits", "spans", "admit", "spanMs"), trace["samples"][0]["edits"]["ms"]),
        (("samples", 0, "edits", "spans", "nix-store", "calls"), 0),
        (("samples", 1, "edits", "targets"), trace["samples"][0]["edits"]["targets"])])
    count += rejected(run, lambda v: series(n, d, trace, v, control="base", jobs=4), [
        (("trace",), "c" * 64), (("samples", 0, "arm"), "layered"),
        (("samples", 1, "edits", "ms"), 0), (("samples", 1, "stats", "new", "core"), 0),
        (("samples", 2, "edits", "code"), 1), (("samples", 4, "edits", "derivations"), "d" * 64),
        (("samples", 0, "indexes"), 5), (("samples", 0, "probe", "observations"), "e" * 64)])
    n, d, tests = records[COST]
    trace, (run, *_) = tests["cost", 4]
    count += rejected(run, lambda v: series(n, d, trace, v, control="cost", jobs=4), [
        (("samples", 0, "providerKeys"), 0), (("samples", 1, "stats", "new", "heavy"), 20)])
    extended = records["mixed-100-uneven"]
    paths = extended[1]["arms"]["layered"]["outputs"]
    crossed = deepcopy(paths)
    a, b = crossed["edit-004"], crossed["edit-008"]
    a["compile:core"], b["compile:core"] = b["compile:core"], a["compile:core"]
    count += rejected(extended, lambda row: check_extension(records["mixed-100"], row), [
        ((1, "arms", "layered", "outputs"), crossed)])
    print("Rejected", count, "deliberately altered observations, preflights and timing records.")


def seconds(values):
    mid, low, high = (v / 1000 for v in values)
    return f"{mid:.2f}s [{low:.2f}–{high:.2f}]"


def display(matrix):
    print("Frozen edits, paired medians [min–max] per batch")
    for name, row in matrix.items():
        print(name, "matched", row["checks"]["files"], "edited files per arm")
        for label, test in row["tests"].items():
            a, b = test["arms"]
            for run in test["runs"]:
                r = run["edits"]
                print(f"  {label}  {a} {seconds(r['ms'][a])}  {b} {seconds(r['ms'][b])}"
                      f"  {r['savedPercent'][0]:+.1f}%  {r['wins']}/{r['n']} faster  {r['verdict']}")
            if len(test["runs"]) > 1:
                print("  across both orders", test["verdict"])


def bindings(native, daemon):
    from depth_evidence import edits

    def fields(arm, row):
        place = daemon["arms"][arm]
        return {name: Path(row[slot(name, arm == "layered")]).name for name in place["stats"]["new"]}

    cases = edits(native)
    return {arm: dict(initial=fields(arm, row["initial"]),
                      branches={k: dict(root=Path(v["root"]).name, compiled=fields(arm, v),
                                        kind=cases[k], head=daemon["branches"][k]["head"],
                                        changed=sorted(native["edits"][k]))
                                for k, v in row["outputs"].items()}) for arm, row in daemon["arms"].items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--kept", choices=(*ALL, "all"), help="recheck actual retained Mac worktrees and store paths")
    mode.add_argument("--branch", nargs=2, metavar=("CASE", "EDIT"), help="check a live and frozen branch in both arms")
    mode.add_argument("--json", action="store_true")
    mode.add_argument("--faults", action="store_true")
    mode.add_argument("--html", action="store_true")
    parser.add_argument("--fresh", action="store_true", help="allow a fresh local rerun with new receipt hashes")
    args = parser.parse_args()
    catalog = {}
    records = {name: load(name, catalog) for name in ALL}
    check_coverage(records)
    matrix = {name: evaluate(*data) for name, data in records.items()}
    native, _, _ = records["mixed-100"]
    source = native["source"]["head"]
    if not args.fresh:
        assert json.loads(CATALOG.read_bytes()) == catalog, "receipts differ from this run"
    if args.kept or args.branch:
        from depth_kept import retained
        cohort, only = args.branch or (args.kept, None)
        if args.branch and cohort not in records:
            parser.error("choose one of " + ", ".join(ALL))
        for label in ALL if cohort == "all" else [cohort]:
            n, d, _ = records[label]
            retained(label, n, d, only)
    elif args.faults:
        faults(records)
    elif args.json:
        print(json.dumps(dict(source=source, catalog=catalog, matrix=matrix), sort_keys=True, indent=2))
    elif args.html:
        views = {name: bindings(n, d) for name, (n, d, _) in records.items()}
        payload = json.dumps(dict(source=source, matrix=matrix, views=views), separators=(",", ":")).replace("<", "\\u003c")
        page = Path(__file__).with_name("depth_review.html").read_text()
        assert page.count("__DATA__") == 1
        out = LAB / "review.html"
        out.with_suffix(".next").write_text(page.replace("__DATA__", payload))
        out.with_suffix(".next").replace(out)
        print(out)
    else:
        print("Verified", len(catalog), "local receipts at", source)
        display(matrix)


if __name__ == "__main__":
    if not __debug__:
        sys.exit("enable assertions")
    main()
