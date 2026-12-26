"""Check the Apple Silicon worktree receipts and paired CLI measurements."""
import argparse
import json
import re
from pathlib import Path

from branch_records import DATA, SIZES, packages, qualify, same_machine, stamp
from branch_stats import performance, prefix, profile, retained, tuning
from fixture import ROOT
from unified_results import check_store


def compare(first, all_cases):
    assert first["source"] == all_cases["source"] and first["cli"] == all_cases["cli"]
    same_machine(all_cases, first)
    assert first["git"] == prefix(all_cases, first["size"])
    assert first["clot"]["base"] == all_cases["clot"]["base"]
    for name in first["npm"]:
        for table, fields in (("npm", ("node", "oracle", "orders")),
                              ("clot", ("target", "direct", "outputs", "observed", "oracle", "orders"))):
            left, right = first[table], all_cases[table]
            if table == "clot":
                left, right = left["branches"], right["branches"]
            for key in fields:
                assert left[name][key] == right[name][key]
    for path, row in first["clot"]["objects"].items():
        assert all_cases["clot"]["objects"][path] == row


def verify_store(data):
    branches = data["clot"]["branches"]
    targets = {case["target"]["root"]: case["target"] for case in branches.values()}
    objects, covers = check_store(targets)
    assert objects == data["clot"]["objects"]
    for case in branches.values():
        expected = data["clot"]["base"] | case["outputs"]
        assert set(expected.values()) == covers[case["target"]["root"]]
    return dict(roots=len(covers), paths=len(objects))


def read(folder, name):
    return json.loads((folder / f"{name}.json").read_bytes())


def builds(data, result):
    assert result["source"] == data["source"] and result["cli"] == data["cli"]
    assert result["size"] == 100 and result["inputDigest"] == stamp(data["git"])
    assert (result["roots"], result["paths"], result["built"]) == (101, 212, 213)
    assert result["stagedDigest"] == result["groupedDigest"] and re.fullmatch("[a-f0-9]{64}", result["stagedDigest"])
    expected = {
        "staged": [("base", 1, 1, 1, 32), ("grow-2", 2, 2, 2, 10),
                   ("grow-16", 16, 14, 14, 46), ("grow-100", 100, 84, 84, 124)],
        "grouped": [("all", 100, 100, 100, 211), ("one", 100, 1, 1, 1),
                    ("restore", 100, 1, 0, 0), ("base-last", 1, 1, 0, 0)],
    }
    for method, sequence in expected.items():
        total = 0
        for row, (step, n, links, admitted, added) in zip(result[method], sequence, strict=True):
            assert row == dict(step=step, checkouts=n, links=links, admitted=admitted, builds=added + int(total == 0),
                               newPaths=added, total=total + added)
            total += added
        assert total == result["paths"]
    return {method: result[method] for method in expected}


def report(folder, live, primary_only=False):
    cases, expected = {n: read(folder, n) for n in SIZES}, packages()
    complete = cases[100]
    counts = {n: qualify(data, n, expected) for n, data in cases.items()}
    for n in (2, 16):
        compare(cases[n], complete)
    width, tuning_data = tuning(complete, read(folder, "tuning"))
    measured = {n: performance(cases[n], read(folder, f"trials-{n}"), n, width) for n in SIZES}
    result = dict(source=complete["source"], counts=counts, timings=measured, workers=width,
                  calibration=tuning_data, archives=profile(complete, read(folder, "profile")))
    if not primary_only:
        result["retained"] = retained(complete, read(folder, "retained"))
        result["builds"] = builds(complete, read(folder, "builds"))
    if live:
        result["live"] = verify_store(complete)
    return result, complete


def review(result, data):
    source = Path(__file__).with_name("branch_review.html").read_text()
    branches = {}
    for key, facts in data["git"]["branches"].items():
        row = data["clot"]["branches"][key]
        branches[key] = dict(**facts, changes=row["outputs"], target=row["target"], node=data["npm"][key]["node"])
    values = dict(branches=branches, base=data["clot"]["base"], objects=data["clot"]["objects"],
                  source=data["source"]["head"], machine=data["start"], summary=result)
    encoded = json.dumps(values, separators=(",", ":")).replace("<", "\\u003c")
    assert source.count("__CLOT_BRANCHES__") == 1
    output = ROOT / ".lab/portable/branches-review.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(source.replace("__CLOT_BRANCHES__", encoded))
    print(output.relative_to(ROOT))


def print_phases(record, name):
    for phase, rows in record["phases"].items():
        for arm, row in rows.items():
            extra = f'   {row["ratio"]:5.2f}×   {name} won {row["wins"]}/6' if "ratio" in row else ""
            print(f'  {phase:8} {arm:11} {row["median"]:9.1f}'
                  f' [{row["minimum"]:7.1f}, {row["maximum"]:7.1f}]{extra}')


def show(result):
    print(f'Apple Silicon   {result["source"]["head"]}   {result["workers"]} parallel clients at most')
    for size, row in result["counts"].items():
        print(f'{size:>3} edits + main   {row["ci"]:>3} npm ci   {row["objects"]:>3} Nix paths'
              f'   {row["references"]:>4} uses   {row["changed"]:>3} changes vs main')
    print("Six paired trials per size, populated daemon. Elapsed milliseconds per group, median [min, max].")
    for size, record in result["timings"].items():
        total = record["total"]
        print(f'{size:>3} edits   {total["samples"]} samples   {total["calls"]} invocations'
              f'   {total["receipts"]} receipts   {total["changed"]} link changes   {total["errors"]} errors')
        print_phases(record, "batch")
    gate = result["timings"][100]["phases"]["admit"]["individual"]["gate"]
    print("100 initial admissions vs serial, 1.25× and at least five wins", "PASS" if gate else "MISS")
    if "retained" in result:
        extra = result["retained"]
        print(f'100 retained checkouts   {extra["clients"]["parallel"]} individual clients'
              f'   {extra["clients"]["groups"]} concurrent groups   {extra["total"]["receipts"]} receipts')
        print_phases(extra, "groups")
        for key, steps in result["builds"].items():
            print("Empty store", key, "build counts", [s["builds"] for s in steps])
    if "live" in result:
        print(f'Nix verified {result["live"]["roots"]} roots and {result["live"]["paths"]} objects.')


def main():
    if not __debug__:
        raise SystemExit("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DATA, help="directory with all ten raw study outputs")
    parser.add_argument("--primary-only", action="store_true", help="skip the retained and empty-store controls")
    parser.add_argument("--live", action="store_true", help="also check surviving objects on the original Nix daemon")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true")
    mode.add_argument("--workers", action="store_true", help="select parallel clients using 16.json and tuning.json")
    mode.add_argument("--html", action="store_true", help="write a standalone, offline review page")
    args = parser.parse_args()
    if args.workers:
        if args.live:
            parser.error("--live requires the complete study")
        cases = read(args.input, 16)
        qualify(cases, 16, packages())
        print(tuning(cases, read(args.input, "tuning"))[0])
        return
    result, data = report(args.input, args.live, args.primary_only)
    if args.html:
        review(result, data)
    elif args.json:
        print(json.dumps(result, indent=2))
    else:
        show(result)


if __name__ == "__main__":
    main()
