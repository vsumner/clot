"""Read the fan-out study offline. Optionally recheck retained Mac worktrees and Nix paths."""
import argparse
import json
import os
from pathlib import Path
from types import SimpleNamespace

from branch_records import same_machine
from fan_cases import Batch, consumers
from fan_evidence import ARMS, CONTROL, LOCKS, check_native, comparison, daemon, paired, profile_at
from fan_paths import closure, inputs, paths as store_paths
from fixture import ROOT
from ts_fanout import DATA
from ts_fixture import identity

ARCHIVE = ROOT / "docs/fanout"
GROUPS = ("mixed", "types")
HITS = (0, 1, 2, 3, 4, 8, 20)


def dataset_for(records, key):
    if key in records.get("repeat", {}):
        assert key not in records
        return records["repeat"]
    return records


def series(records, jobs, arms=ARMS):
    suffix = "" if jobs == 4 else f"-j{jobs}"
    primary = dataset_for(records, "pairs" + suffix)
    summary, commits = {}, None
    for label in ("pairs", "confirm"):
        key = label + suffix
        dataset = dataset_for(records, key)
        if key not in dataset and label == "confirm":
            continue
        run = dataset[key]
        profile = dataset["profile" + suffix]
        native = dataset["native"]
        reference = paired(native, profile, jobs, profile=True, arms=arms)
        assert paired(native, run, jobs, reverse=label == "confirm", arms=arms) == reference
        assert commits is None or reference == commits
        commits = reference
        assert run["preflight"] == identity(profile)
        summary[label] = {phase: comparison(run, phase, arms) for phase in ("seed", "edits", "both")}
    samples = primary["profile" + suffix]["samples"]
    timings = {r["arm"]: dict(ms=r["edits"]["ms"], build=r["edits"]["spans"]["nix build"]["sumMs"],
                              select=r["edits"]["spans"]["select compile-many"]["sumMs"]) for r in samples}
    summary.update(profile=timings, builds={r["arm"]: r["edits"]["builds"] for r in samples},
                   consumers={r["arm"]: r["stats"]["newConsumers"] for r in samples})
    verdict = summary["pairs"]["edits"]["verdict"]
    repeat = summary.get("confirm", summary["pairs"])["edits"]["verdict"]
    summary["call"] = verdict if verdict == repeat else "inconclusive"
    return summary, commits


def check(records):
    native = records["native"]
    js = check_native(native)
    name = label(native)
    measured, git = series(records, 4)
    result = dict(name=name, width=native["width"], size=native["size"], kind=native["kind"],
                  stable=native["stable"], javascript=js, main=measured)
    for key in ("repeat", "control"):
        if key not in records:
            continue
        peer = records[key]["native"]
        assert check_native(peer) == js
        for field in ("kind", "width", "size", "stable", "inputs", "lock", "original", "edits", "native"):
            assert peer[field] == native[field]
    if "pairs-j8" in records.get("repeat", {}):
        extra, repeat = series(records, 8)
        assert repeat == git
        assert extra["builds"] == measured["builds"] and extra["consumers"] == measured["consumers"]
        result["jobs8"] = extra
    if "control" in records:
        isolated, repeated = series(records["control"], 4, CONTROL)
        assert repeated == git
        assert isolated["consumers"]["source"] == measured["consumers"]["direct"]
        assert isolated["builds"]["source"] == measured["builds"]["direct"] + 1
        for key in ("consumers", "builds"):
            assert isolated[key]["split"] == measured[key]["split"]
        result["control"] = isolated
    if "qualify" in records:
        result["daemon"] = daemon(native, records["qualify"], git)
    return result


def label(native):
    suffix = "" if native["stable"] is None else f"-h{native['stable']:02}"
    return f"{native['kind']}-{native['width']}x{native['size']}{suffix}"


def fresh(name, base=DATA):
    result = {}
    for action in ("native", "qualify", "profile", "pairs", "confirm", "profile-j8", "pairs-j8", "confirm-j8"):
        task, sep, extra = action.partition("-")
        file = base / f"{task}-{name}{sep}{extra}.json"
        if file.is_file():
            result[action] = json.loads(file.read_bytes())
    if base == DATA:
        if (DATA / "source" / f"pairs-{name}.json").is_file():
            result["control"] = fresh(name, DATA / "source")
        if (DATA / "repeat" / f"native-{name}.json").is_file():
            result["repeat"] = fresh(name, DATA / "repeat")
    return result


def recheck(kept, records):
    from fan_daemon import attest
    from fan_oracle import inspect

    native, data = records["native"], records["qualify"]
    folder = kept.resolve(strict=True)
    assert folder.parent == DATA and folder.name.startswith(label(native) + "-") and folder.name.endswith(".noindex")
    assert json.loads((folder / "result.json").read_bytes()) == data
    batch = Batch(native["width"], native["size"], native["kind"])
    assert batch.inputs() == native["inputs"]
    for arm, row in data["arms"].items():
        home = folder / arm
        roots = home / "roots"
        assert roots.resolve(strict=True) == roots
        env = dict(PATH=os.environ["PATH"], HOME=str(DATA.parent / "home"), TMPDIR=str(DATA), LC_ALL="C",
                   CLOT_ROOTS=str(roots), NIX_REMOTE="daemon", NIX_USER_CONF_FILES="/dev/null",
                   NIX_CONFIG="experimental-features = nix-command\nallow-import-from-derivation = false\n"
                              "substituters =\nbuilders =\naccept-flake-config = false")
        job = SimpleNamespace(work=home, roots=roots, cli=Path(data["tools"][arm]), env=env)
        projects = {name: home / name for name in batch.cases}
        assert all(p.resolve(strict=True) == p for p in projects.values())
        live = dict.fromkeys(projects, row["live"])
        outputs = {k: store_paths((p / ".clot-ci").resolve(strict=True), batch.readers, arm == "split")
                   for k, p in projects.items()}
        assert outputs == row["outputs"]
        if arm == "split":
            for name, paths in outputs.items():
                dist = native["original"] | native["edits"][name]
                for member in batch.readers:
                    record = Path(paths["compile:" + member]) / "inputs.json"
                    assert json.loads(record.read_bytes()) == inputs(member, batch.cases[name][1], dist)
        branches, writable = attest(batch, job, projects, native, live, row["targets"], outputs, row["parent"])
        assert branches == data["branches"] and writable == row["writable"]
        frozen = {k: p / ".clot-ci" for k, p in projects.items()}
        assert inspect(home, env, batch, [projects, frozen], types=True) == row["probes"]
        assert closure(batch, arm == "split", row["live"], row["targets"], outputs) == row["held"]


def widening(checks, widths=tuple(LOCKS)):
    from ts_results import read

    seen = set()
    for kind in GROUPS:
        for arm in ARMS:
            reference = read("ts" if kind == "mixed" else "types", 100, split=arm == "split")
            earlier = []
            for width in widths:
                record = checks[f"{kind}-{width}x100"]["qualify"]
                group = record["arms"][arm]
                assert record["tools"][arm] == reference["cli"]
                if width == 1:
                    assert group["live"] == reference["live"] and group["initial"] == reference["initial"]["outputs"]
                for before, size in earlier:
                    kept = {"compiler", "package-a"}
                    kept.update(("compile:" if arm == "split" else "") + m for m in consumers(size))
                    assert all(group["initial"][p] == before["initial"][p] for p in kept)
                for name, row in group["outputs"].items():
                    assert row["root"] not in seen
                    seen.add(row["root"])
                    if width == 1:
                        saved = reference["records"][name]
                        assert row == saved["outputs"] and group["targets"][name] == saved["ci"]
                        assert record["branches"][name] == {k: saved[k] for k in ("tree", "head", "changed")}
                    for before, size in earlier:
                        original = before["outputs"][name]
                        assert row["compiler"] == original["compiler"]
                        assert row["package-a"] == original["package-a"]
                        for reader in consumers(size):
                            key = ("compile:" if arm == "split" else "") + reader
                            assert row[key] == original[key]
                earlier.append((group, width))
    return len(seen)


def required(records):
    native = records["native"]
    k, h = native["width"], native["stable"]
    if native["kind"] == "sweep":
        repeat = h in (1, 2, 20) or (k == 1 and h in (3, 4)) or (k != 1 and h == 0)
        higher = h == 4 or (k, h) in {(2, 1), (4, 1), (1, 2)} or (k == 7 and h in (0, 1, 2, 3))
        control = h in (0, 1, 2, 3, 4)
    else:
        assert "qualify" in records
        repeat = True
        higher = control = k == 7
    extra = records.get("repeat", {})
    main = {"native", "pairs", "profile"}
    supplement = set()
    if native["kind"] == "sweep":
        if repeat:
            main.add("confirm")
    else:
        main.add("qualify")
        supplement.update(("native", "profile", "confirm"))
    if higher:
        supplement.update(("native", "profile-j8", "pairs-j8"))
    if (k == 7 and h in (1, 2, 3, 4)) or (k, h) in {(2, 1), (1, 2)}:
        supplement.add("confirm-j8")
    if supplement:
        main.add("repeat")
    if control:
        main.add("control")
        keys = {"native", "profile", "pairs"}
        if h in (2, 3) or (k, h) in {(7, 1), (4, 1), (1, 4)}:
            keys.add("confirm")
        assert "control" in records and records["control"].keys() == keys
    assert extra.keys() == supplement and records.keys() == main


def archived(name):
    file = name + ".json"
    result = json.loads((ARCHIVE / file).read_bytes())
    assert result["native"]["source"]["head"] == "331095128444f1642c3901a1eabb92bfdbd75968"
    for key, folder in (("repeat", "repeat"), ("control", "source")):
        path = ARCHIVE / folder / file
        assert key not in result
        if path.is_file():
            data = json.loads(path.read_bytes())
            assert data["native"]["source"]["head"] == "bbde40baaa02d4fc7795c3c1c62b7f42fc302913"
            result[key] = data
    return result


def journal(checks):
    commands = {}
    for rows in checks.values():
        for flag, group in (("", rows), ("--repeat-set ", rows.get("repeat", {})),
                            ("--source-key ", rows.get("control", {}))):
            for key, record in group.items():
                if key in ("repeat", "control"):
                    continue
                k, n, h = record["width"], record["size"], record["stable"]
                task = key.partition("-")[0]
                action = "pairs --reverse" if task == "confirm" else task
                if task == "qualify" and k == 7:
                    action += " --keep"
                nice = "/usr/bin/nice -n 15 " if n == 100 and task == "native" and not flag else ""
                cmd = f"{nice}./check --ts-fanout {flag}{action} {record['kind']} --width {k} --size {n}"
                if h is not None:
                    cmd += f" --stable {h}"
                if key.endswith("-j8"):
                    cmd += " --jobs 8"
                assert cmd not in commands
                commands[cmd] = identity(record)
    return commands


def check_journal(checks):
    expected = journal(checks)
    lines = (ARCHIVE / "commands.txt").read_text().splitlines()
    commands = [line for line in lines if line and not line.startswith("#")]
    assert len(commands) == len(expected) == 277
    assert set(commands) == {f"{cmd}  # {digest}" for cmd, digest in expected.items()}


def suite(local, kept):
    checks, matrix, js, previous = {}, [], {}, {}
    host = None
    for k in LOCKS:
        names = [f"sweep-{k}x20-h{h:02}" for h in HITS] + [f"{kind}-{k}x100" for kind in GROUPS]
        for name in names:
            data = fresh(name) if local else archived(name)
            required(data)
            result = check(data)
            assert result["name"] == name
            native = data["native"]
            if host is None:
                host = native
            for group in (data, data.get("repeat"), data.get("control")):
                if group:
                    same_machine(host, group["native"])
            key = result["kind"], result["stable"]
            if key in previous:
                narrower = previous[key]
                assert narrower["original"].items() <= native["original"].items()
                for branch, delta in narrower["edits"].items():
                    assert delta.items() <= native["edits"][branch].items()
            previous[key] = native
            if result["kind"] == "sweep":
                assert js.setdefault(k, result["javascript"]) == result["javascript"]
            checks[name] = data
            matrix.append(result)
    assert len({identity(r["native"]["source"]) for r in checks.values()}) == 1
    controls = [r[key] for r in checks.values() for key in ("control", "repeat") if key in r]
    assert len({identity(r["native"]["source"]) for r in controls}) == 1
    assert widening(checks) == 1600
    if not local:
        check_journal(checks)
    for arm in ARMS:
        groups = [checks[f"{k}-7x100"]["qualify"]["arms"][arm] for k in GROUPS]
        paths = [{p for row in group["outputs"].values() for p in row.values()} for group in groups]
        assert groups[0]["live"] == groups[1]["live"]
        assert set.intersection(*paths) == {groups[0]["initial"]["compiler"]}
        assert groups[0]["held"]["sharedBytes"] == groups[1]["held"]["sharedBytes"]
    for folder in kept:
        assert folder.resolve(strict=True).parent == DATA
        candidate = json.loads((folder / "result.json").read_bytes())
        recheck(folder, checks[label(candidate)])
    return matrix, checks


def negative_controls(checks):
    from copy import deepcopy

    def reject(action):
        try:
            action()
        except AssertionError:
            return
        raise AssertionError("accepted a broken fan-out record")

    def change(name, path, value):
        records = deepcopy(checks[name])
        obj = records
        for key in path[:-1]:
            obj = obj[key]
        obj[path[-1]] = value
        reject(lambda: check(records))

    mixed = "mixed-7x100"
    split = ("qualify", "arms", "split")
    entry = (*split, "outputs", "edit-003")
    change(mixed, (*entry, "package-a"), checks[mixed]["qualify"]["arms"]["split"]["initial"]["package-a"])
    change(mixed, (*entry, "compile:package-h"), "wrong")
    change(mixed, ("qualify", "replay", 0, "changed"), 1)
    change(mixed, ("pairs", "samples", 0, "edits", "builds"), 0)
    change(mixed, ("pairs", "samples", 1, "edits", "targets"), "0" * 64)
    change(mixed, ("pairs", "samples", 2, "arm"), "direct")
    change(mixed, ("pairs", "samples", 3, "edits", "ms"), -1)
    change(mixed, ("pairs", "samples", 0, "probe", "loads"), 0)
    change(mixed, ("pairs", "samples", 0, "edits", "code"), 1)
    change(mixed, ("pairs", "source", "dirty"), True)
    change(mixed, ("pairs", "references", "pnpm"), "unpinned")
    change("types-7x100", (*split, "crossedLinkAndTypeRejected"), False)
    native = deepcopy(checks["types-7x100"]["native"])
    file = "packages/package-h/dist/lib/bar.d.ts"
    native["edits"]["edit-002"][file] = native["edits"]["edit-001"][file]
    native["emitted"] = identity({k: native["original"] | delta for k, delta in native["edits"].items()})
    reject(lambda: check_native(native))
    change("sweep-7x20-h04", ("pairs", "samples", 1, "stats", "newConsumers"), 140)
    change(mixed, ("control", "pairs", "tools", "source"), checks[mixed]["pairs"]["tools"]["direct"])
    change(mixed, ("control", "pairs", "samples", 0, "edits", "builds"), 760)
    change(mixed, ("control", "pairs", "samples", 0, "stats", "newConsumers"), 440)
    change(mixed, ("repeat", "pairs-j8", "jobs"), 4)
    change(mixed, ("repeat", "confirm", "reverse"), False)
    for key in ("control", "confirm", "pairs-j8", "qualify"):
        incomplete = deepcopy(checks[mixed])
        del (incomplete if key in incomplete else incomplete["repeat"])[key]
        reject(lambda: required(incomplete))


def display(matrix, mode="main", arms=ARMS):
    def percent(value):
        return f"{value:+.3f}%" if abs(abs(value) - 5) < 0.05 else f"{value:+.1f}%"

    print("Consumer counts per producer. Times are milliseconds per edited batch across six alternating pairs.")
    print(f"workload            builds   {arms[0]:>6}    split    saved   wins   repeat  outcome")
    for item in matrix:
        if mode not in item:
            continue
        main = item[mode]
        cost = main["pairs"]["edits"]
        baseline, split = (cost["ms"][arm][0] for arm in arms)
        left, right = (main["builds"][a] for a in arms)
        repeat = percent(main["confirm"]["edits"]["savedPercent"][0]) if "confirm" in main else "—"
        print(f"{item['name']:16} {left:3}→{right:3} {baseline:8.1f} {split:8.1f} {percent(cost['savedPercent'][0]):>8}"
              f" {cost['wins']:3}/6 {repeat:>8}  {main['call']}")
    print("Repeat gives the independent median with reversed starting order. A call must agree across series.")


def histories(records):
    native, data = records["native"], records["qualify"]
    original, split = (data["arms"][a] for a in ARMS)
    readers = consumers(native["width"])
    result = {}
    for i, (label, delta) in enumerate(native["edits"].items()):
        old, current = (group["outputs"][label] for group in (original, split))
        members = {}
        for name in readers:
            compiled = "compile:" + name
            changed = [key for key in delta if key.startswith("packages/" + name + "/dist/")]
            members[name] = dict(original=old[name] == original["initial"][name],
                                 reused=current[compiled] == split["initial"][compiled],
                                 js=any(k.endswith(".js") for k in changed),
                                 types=any(k.endswith(".d.ts") for k in changed), slot=current[compiled])
        result[label] = dict(edit=profile_at(native, i), git=data["branches"][label]["head"],
                             files=len(delta), root=current["root"],
                             producer=current["package-a"], members=members)
    return result


def html(matrix, checks):
    study = {}
    for item in matrix:
        prefix = "h" + str(item["stable"]) if item["kind"] == "sweep" else item["kind"]
        key = prefix + "-" + str(item["width"])
        record = checks[item["name"]]
        study[key] = dict(width=item["width"], count=item["size"])
        for name, mode, jobs, arms in (("main", "installers", 4, ARMS), ("jobs8", "parallel", 8, ARMS),
                                      ("control", "keys", 4, CONTROL)):
            if name not in item:
                continue
            source = item[name]
            group = study[key][mode] = dict(call=source["call"], runs=[])
            samples = record["control"] if arms == CONTROL else record
            for label in ("pairs", "confirm"):
                if label not in source:
                    continue
                result = source[label]
                action = label if jobs == 4 else label + "-j8"
                trials = dataset_for(samples, action)[action]["samples"]
                times = [[r["edits"]["ms"] for r in trials if r["arm"] == arm] for arm in arms]
                start = "reverse start" if label == "confirm" else "baseline first"
                edits = result["edits"]
                group["runs"].append(dict(
                    name=f"{jobs} jobs · {start}", pct=edits["savedPercent"][0], wins=edits["wins"],
                    repeated="confirm" in source, call=source["call"],
                    verdict=edits["verdict"], times=list(zip(*times, strict=True)),
                    load=edits["load"], cores=edits["cores"],
                    seed=[result["seed"]["ms"][a][0] for a in arms],
                    both=[result["both"]["ms"][a][0] for a in arms],
                    cpu=[edits["cpuMs"][a][0] for a in arms],
                    edits=[edits["ms"][a][0] for a in arms],
                    builds=[source["builds"][a] for a in arms],
                    consumers=[source["consumers"][a] for a in arms]))
    study["branches"] = {name: histories(checks[name + "-7x100"]) for name in GROUPS}
    source = Path(__file__).with_name("fan_review.html").read_text()
    assert source.count("__FANOUT_STUDY__") == 1
    raw = json.dumps(study, separators=(",", ":")).replace("<", "\\u003c")
    output = DATA.parent / "fanout-review.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(source.replace("__FANOUT_STUDY__", raw))
    print(output)


def main():
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fresh", action="store_true", help="read private receipts instead of the archive")
    parser.add_argument("--kept", type=Path, action="append", default=[], help="also recheck a retained cohort")
    parser.add_argument("--faults", action="store_true", help="test the reviewer on broken in-memory receipts")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true")
    mode.add_argument("--html", action="store_true", help="write a self-contained local report")
    args = parser.parse_args()
    matrix, checks = suite(args.fresh, args.kept)
    if args.faults:
        negative_controls(checks)
    if args.html:
        html(matrix, checks)
    elif args.json:
        print(json.dumps(matrix, indent=2))
    else:
        display(matrix)
        print("\nEight Nix jobs per installer.")
        display(matrix, "jobs8")
        print("\nSame split installer, with and without A's full source in the consumer key.")
        display(matrix, "control", CONTROL)
        if args.faults:
            print("Rejected twenty-three deliberately broken receipts.")
        if args.kept:
            print(f"Rechecked {len(args.kept)} cohorts against live worktrees and the daemon.")


if __name__ == "__main__":
    main()
