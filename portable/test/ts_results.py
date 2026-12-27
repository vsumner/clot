"""Validate the recorded public TypeScript trials, with optional daemon and checkout proofs."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
from statistics import median
from types import SimpleNamespace

from branch_records import MAC, SIZES, TREE, check_time, duration, same_machine
from fixture import ROOT
from linked import git
from ts_cases import (BAR_DECLARATION, EXTRA, FORWARD_OUTPUT, INDEX, PROFILES,
                      check_branch, forwarding, variants)
from ts_fixture import A, B, BASE_OUTPUT, LAB, LOCK, REV, emitted, expected, identity, prepare, sha
from unified_results import check_store

DATA = ROOT / "docs/typescript"
DIRECT = "/nix/store/wqx1v6xhgy5wlr4vk1wfh0g736cm0bg7-clot-portable/bin/clot"
COMPILE = "compile:package-b"
HASH = re.compile("[0-9a-f]{64}")
NATIVE_INVENTORIES = {
    False: "fcd47aacd5ed50d46efb80a2066c35a1b0669111e12f10a85af56b26b70f84a8",
    True: "d088c7d5e5adf87019c04a3014d9728df3eb94e3bb6137c3378aede8a3fcb50f",
}
A_OUT = "packages/package-a/dist/"
B_OUT = "packages/package-b/dist/"
A_LIB = A_OUT + "lib/hello-world"
B_LIB = B_OUT + "lib/bar"
NAMES = {"literal-return": [A], "consumer": [B], "implementation": [A],
         "type-export": [INDEX, A], "nested-source": [EXTRA, A, B], "forwarding": [A]}


def git_commit(label, row, parent):
    person = "Clot experiment <clot@localhost> 946684800 +0000"
    text = (f"tree {row['tree']}\nparent {parent}\nauthor {person}\ncommitter {person}\n\n"
            f"Edit public project on {label}\n")
    return hashlib.sha1(f"commit {len(text)}\0{text}".encode(), usedforsecurity=False).hexdigest()


def outputs(profile, label):
    def paths(stem, suffixes):
        return {stem + ext for ext in suffixes.split()}

    js = ".js .js.map"
    api = ".d.ts .d.ts.map"
    if profile == "consumer":
        return paths(B_LIB, js), expected(second=label)
    if profile == "implementation":
        return paths(A_LIB, js), expected(first=label)
    if profile == "type-export":
        delta = api + " .js.map"
        return paths(A_LIB, delta) | paths(A_OUT + "index", delta), dict(expected(), branchType=label)
    if profile == "forwarding":
        signature = f'"shared" | "{label}"'
        probe = dict(expected("shared"), forwarded="shared", fooType=signature, barType=signature)
        return paths(A_LIB, api + " .js.map") | paths(B_LIB, api), probe
    full = js + " " + api
    if profile == "literal-return":
        return paths(A_LIB, full), expected(label)
    assert profile == "nested-source"
    probe = expected(label, first=label, second="received " + label)
    probe["declarations"].append("package-a/dist/lib/generated-message.d.ts")
    return paths(A_LIB, full) | paths(A_OUT + "lib/generated-message", full) | paths(B_LIB, js), probe


def target(record):
    assert TREE.fullmatch(record["root"]) and record["system"] == MAC
    assert record["drv"].endswith(".drv") and TREE.fullmatch(record["drv"][:-4])
    assert record["inputs_sha256"] == record["plan_sha256"] and HASH.fullmatch(record["plan_sha256"])
    assert HASH.fullmatch(record["closure_sha256"])


def timing(data):
    rows, size = data["records"], data["size"]
    live = {name: data["live"] for name in rows}
    frozen = {name: r["ci"] for name, r in rows.items()}
    first = {name: data["initial"]["target"] for name in rows}

    def check(row, route, desired, changed=0):
        check_time(row, data["start"]["cores"])
        assert row["checked"] == size and row["changed"] == changed and row["code"] == 0
        assert row["route"] == route and row["targets"] == identity(desired)
        assert row["builds"] == len(row["built"]) == len(set(row["built"]))
        assert changed or not row["built"]
        assert all(re.fullmatch(r"[0-9a-z]{32}-clot-[a-z0-9.-]+\.drv", key) for key in row["built"])

    costs = data["costs"]
    check(costs["initialLive"], "nix", live, size)
    check(costs["initialFrozen"], "nix", first, size)
    check(costs["editedLive"], "tracked", live)
    check(costs["editedFrozen"], "nix", frozen, size)
    phases = ["baselineBuildMs", "otherEditsMs", "freshNativeMs", "allProofsMs"]
    batches = ["initialLive", "initialFrozen", "editedLive", "editedFrozen"]
    assert set(costs) == {*phases, *batches, "qualificationMs"}
    assert all(duration(costs[k]) for k in [*phases, "qualificationMs"])
    times = {f"{mode}-{route}": [] for mode in ("live", "frozen") for route in ("tracked", "nix")}
    order = [(i, mode, route) for i in range(1, 6) for mode in ("live", "frozen")
             for route in (("tracked", "nix") if i % 2 else ("nix", "tracked"))]
    for (trial, mode, route), row in zip(order, data["replay"], strict=True):
        assert row["trial"] == trial and row["mode"] == mode
        check(row, route, live if mode == "live" else frozen)
        times[mode + "-" + route].append(row["ms"])
    measured = sum(costs[key] for key in phases) + sum(costs[key]["ms"] for key in batches)
    assert costs["qualificationMs"] + 0.02 >= measured + sum(sum(v) for v in times.values())
    return {k: dict(median=median(v), low=min(v), high=max(v), n=len(v)) for k, v in times.items()}


def same_workload(data, reference):
    assert data["schema"] == 2 and reference["schema"] == 1
    for key in ("size", "upstream", "lock", "node", "pnpm", "live", "cache", "writable"):
        assert data[key] == reference[key], key
    assert data["initial"]["artifacts"] == reference["initial"]["artifacts"]
    for label in ["initial", *data["records"]]:
        actual, old = ((item["initial"] if label == "initial" else item["records"][label])
                       for item in (data, reference))
        if label != "initial":
            for field in ("profile", "head", "tree", "changed", "observed", "probe", "hashes", "changedOutputs"):
                assert actual[field] == old[field], (label, field)
        for field in ("package-a", "compiler"):
            assert actual["outputs"][field] == old["outputs"][field], (label, field)
        assert actual["outputs"]["root"] != old["outputs"]["root"]


def validate(data, size, type_edits):
    split = data["schema"] == 2
    assert data["schema"] in (1, 2) and data["size"] == size and data["workers"] == 4
    assert (data["cli"] == DIRECT) != split
    assert data["source"]["dirty"] is False and re.fullmatch("[a-f0-9]{40}", data["source"]["head"])
    assert data["upstream"] == REV and data["lock"] == LOCK and data["pnpm"] == "12.9.0"
    assert data["start"]["daemon"]["url"] == "daemon" and data["node"] == data["start"]["node"]
    assert re.fullmatch("/nix/store/[0-9a-z]{32}-clot-portable/bin/clot", data["cli"])
    parent = data.get("forwardingParent", REV)
    if type_edits:
        assert parent == "87036055f2cd57b13aae5ef102806cb55f02bc5b" and data["crossedDeclarationRejected"] is True
    else:
        assert parent == REV
    target(data["live"])
    initial = data["initial"]
    target(initial["target"])
    assert identity(initial["artifacts"]) == (FORWARD_OUTPUT if type_edits else BASE_OUTPUT)
    assert initial["outputs"]["root"] == "/nix/store/" + initial["target"]["root"]
    first = initial["outputs"]
    if split:
        assert first.keys() == {"package-a", "package-b", "compiler", "root", COMPILE}
        assert first["package-b"] == first["root"]
        assert re.fullmatch("/nix/store/[0-9a-z]{32}-clot-ts-compile-package-b", first[COMPILE])
    rows = data["records"]
    assert list(rows) == [f"edit-{i:03}" for i in range(1, size + 1)]
    counts, emitted_count, js, declarations = Counter(), 0, set(), set()
    declaration_count = unchanged_consumer = 0
    for i, (name, row) in enumerate(rows.items()):
        profile = "forwarding" if type_edits else PROFILES[i % len(PROFILES)]
        assert row["profile"] == profile and row["changed"] == NAMES[profile]
        assert row["head"] == git_commit(name, row, parent) and HASH.fullmatch(row["observed"])
        changed, probe = outputs(profile, name)
        assert row["probe"] == probe and changed == row["changedOutputs"].keys()
        assert all(HASH.fullmatch(v) and v != initial["artifacts"].get(k) for k, v in row["changedOutputs"].items())
        full = initial["artifacts"] | row["changedOutputs"]
        assert row["hashes"] == dict.fromkeys(("pnpm", "live", "ci"), identity(full))
        declaration = "export declare function bar(): " + probe["barType"] + ";\n//# sourceMappingURL=bar.d.ts.map"
        assert full[BAR_DECLARATION] == sha(declaration.encode())
        if type_edits:
            producer = "export declare const foo: () => " + probe["fooType"] + ";\n//# sourceMappingURL=hello-world.d.ts.map"
            assert full[A_LIB + ".d.ts"] == sha(producer.encode())
        js.add(identity({k: v for k, v in full.items() if k.endswith(".js")}))
        declarations.add(full[BAR_DECLARATION])
        emitted_count += len(full)
        declaration_count += sum(key.endswith(".d.ts") for key in full)
        unchanged_consumer += not any(key.startswith(B_OUT) for key in changed)
        counts[profile] += 1
        target(row["ci"])
        places = row["outputs"]
        assert places["root"] == "/nix/store/" + row["ci"]["root"]
        assert places["compiler"] == initial["outputs"]["compiler"]
        assert places.keys() == first.keys()
        if split:
            assert places["package-b"] == places["root"] != first["root"]
            assert re.fullmatch("/nix/store/[0-9a-z]{32}-clot-ts-compile-package-b", places[COMPILE])
            assert (places[COMPILE] == first[COMPILE]) == (profile == "implementation")
        for key in (("package-a",) if split else ("package-a", "package-b")):
            assert re.fullmatch("/nix/store/[0-9a-z]{32}-clot-zone-" + key, places[key])
            assert (places[key] == initial["outputs"][key]) == (key == "package-a" and profile == "consumer")
    for field in ("head", "tree", "observed"):
        assert len({row[field] for row in rows.values()}) == size
    for field in ("root", "drv", "plan_sha256", "closure_sha256"):
        assert len({row["ci"][field] for row in rows.values()}) == size
    assert len({row["hashes"]["ci"] for row in rows.values()}) == size
    if size == 100:
        assert identity({name: r["hashes"]["pnpm"] for name, r in rows.items()}) == NATIVE_INVENTORIES[type_edits]
    if type_edits:
        assert len(js) == 1 and len(declarations) == size
    assert len({r["outputs"]["package-b"] for r in rows.values()}) == size
    producers = len({r["outputs"]["package-a"] for r in rows.values()})
    assert producers == size - max(0, counts["consumer"] - 1)
    assert data["cache"] == dict(loads=4 * size, producers=size + producers, consumers=2 * size)
    assert data["writable"] == 22 * size + 5 * counts["nested-source"]
    slots = {row["outputs"][COMPILE if split else "package-b"] for row in rows.values()}
    reused = counts["implementation"] if split else 0
    assert len(slots) == size - max(0, reused - 1)
    return dict(worktrees=size, files=emitted_count, profiles=dict(counts), privateFiles=data["writable"],
                declarations=declaration_count, unchangedConsumer=unchanged_consumer,
                compilations=len(slots), reused=reused, paths=2 + size + len(slots) + producers,
                jsInventories=len(js), downstreamDeclarations=len(declarations),
                replayMs=timing(data), elapsedMs=data["costs"]["qualificationMs"])


def read(prefix, size, fresh=False, split=False):
    base = LAB if fresh else DATA
    path = (base / "split" if split else base) / f"{prefix}-{size}.json"
    return json.loads(path.read_bytes())


def compare_keys(samples):
    """Group actual consumer outputs without using either grouping for installs."""
    result = {}
    for suffix in (".js", ".d.ts"):
        groups = defaultdict(set)
        for inputs, inventory in samples:
            source = {k: v for k, v in inventory.items() if k.startswith(A_OUT) and k.endswith(suffix)}
            consumer = {k: v for k, v in inventory.items() if k.startswith(B_OUT)}
            groups[identity([inputs, source])].add(identity(consumer))
        result[suffix] = dict(groups=len(groups), conflicting=sum(len(g) > 1 for g in groups.values()),
                              mostOutputs=max(map(len, groups.values())))
    return result


def inspect_recipes(data, entries, recipes):
    keys, slots = {}, {}
    for row in data["records"].values():
        paths = row["outputs"]
        root, compiled = Path(paths["root"]), Path(paths[COMPILE])
        result, build = entries[str(root)], entries[str(compiled)]
        assert result["args"][-1] == "bind" and build["args"][-1] == "compile"
        assert json.loads(result["env"]["compiled"]) == {"package-b": str(compiled)}
        assert json.loads(result["env"]["projects"]) == {"package-a": paths["package-a"]}
        assert (root / ".clot-compile/package-b").resolve(strict=True) == compiled
        assert (root / "packages/package-b/node_modules/package-a").resolve(strict=True) == (
            Path(paths["package-a"]) / "packages/package-a")
        references = {Path(recipes[p]).name for p in (paths["package-a"], paths[COMPILE], paths["compiler"])}
        assert references <= result["inputs"]["drvs"].keys()
        tool = Path(recipes[paths["compiler"]]).name
        deps = set(build["inputs"]["drvs"])
        assert tool in deps and len(deps) == 3
        assert all(re.fullmatch(r"[a-z0-9]{32}-(python3|nodejs)-[.0-9]+\.drv", k) for k in deps - {tool})
        env = build["env"]
        assert env["compiler"] == paths["compiler"] and json.loads(env["links"]) == ["package-a"]
        packet = Path(env["packet"])
        assert set(build["inputs"]["srcs"]) == {packet.name, Path(build["args"][1]).name}
        graph = json.loads((root / ".clot-plan.json").read_bytes())
        spec, = graph["solution"]
        assert spec["compilations"] == [dict(consumer="package-b", providers=["package-a"])]
        reads = {item["key"]: item["digest"] for item in spec["files"]
                 if item["key"] == "tsconfig.base.json" or item["key"].startswith("packages/package-b/")
                 or item["key"] in ("packages/package-a/package.json", "packages/package-a/tsconfig.json")}
        files = data["initial"]["artifacts"] | row["changedOutputs"]
        reads.update((k, v) for k, v in files.items() if k.startswith(A_OUT) and k.endswith(".d.ts"))
        assert reads == {name: sha(value.encode()) for name, value in json.loads(packet.read_bytes()).items()}
        assert reads == json.loads((compiled / "inputs.json").read_bytes())
        key = identity([env["compiler"], reads])
        assert keys.setdefault(key, compiled) == compiled and slots.setdefault(compiled, key) == key


def store(data):
    sizes = {}

    def inspect(entries, recipes, info):
        if data["schema"] == 2:
            inspect_recipes(data, entries, recipes)
        for path, row in info.items():
            sizes[path] = row["narSize"]
            assert sizes[path] > 0

    targets = [data["live"], *(row["ci"] for row in data["records"].values())]
    info, covers = check_store({row["root"]: row for row in targets}, inspect=inspect)
    live = data["live"]["root"]
    samples = []
    assert covers[live] == {"/nix/store/" + live, data["initial"]["outputs"]["compiler"]}
    for row in data["records"].values():
        paths = row["outputs"]
        assert covers[row["ci"]["root"]] == set(paths.values())
        tree = Path(paths["root"])
        graph = json.loads((tree / ".clot-plan.json").read_bytes())
        spec, = graph["solution"]
        assert spec["mode"] == "frozen" and spec["upstream"] == LOCK
        assert identity(spec["files"]) == row["observed"]
        for key in ("package-a", "package-b"):
            assert (tree / "packages" / key).resolve(strict=True) == Path(paths[key]) / "packages" / key
        inventory = emitted(tree)
        assert inventory == data["initial"]["artifacts"] | row["changedOutputs"]
        relevant = [r for r in spec["files"] if not r["key"].startswith("packages/package-a/src/")]
        samples.append(([graph["system"], paths["compiler"], relevant], inventory))
    return dict(verifiedPaths=len(info), keyComparison=compare_keys(samples),
                narBytes=sum(sizes.values()), sharedNarBytes=sum(sizes[p] for p in covers[live]))


def kept(folder, data):
    from ts_checks import compare
    from ts_worktrees import checkout_files, parallel

    work = folder.absolute()
    assert work.resolve(strict=True) == work and work.parent == LAB
    assert re.fullmatch(r"(types|ts)-100-[0-9a-z_]+\.noindex", work.name)
    assert (work / "roots").resolve(strict=True) == work / "roots"
    assert json.loads((work / "result.json").read_bytes()) == data
    cli = (work / "review-tools/clot/bin/clot").resolve(strict=True)
    assert str(cli) == data["cli"]
    assert str(cli) == DIRECT or cli.samefile(LAB / "check-tools/clot/bin/clot")
    env = dict(PATH=os.environ["PATH"], HOME=str(LAB / "home"), TMPDIR=str(LAB), LC_ALL="C",
               NIX_REMOTE="daemon", NIX_USER_CONF_FILES="/dev/null", CLOT_ROOTS=str(work / "roots"),
               NIX_CONFIG="experimental-features = nix-command\nallow-import-from-derivation = false\n"
                          "substituters =\nbuilders =\naccept-flake-config = false")
    run = SimpleNamespace(cli=cli, env=env)
    original, _ = prepare()
    typed = "forwardingParent" in data
    base = forwarding(original)[0] if typed else original
    cases = variants(original, 100, typed)
    projects = {key: work / key for key in cases}
    listing = git(work / "project.git", "worktree", "list", "--porcelain").decode().splitlines()
    assert {Path(line[9:]) for line in listing if line.startswith("worktree ")} == {
        work / "project.git", *projects.values()}

    def verify(name):
        row, project = data["records"][name], projects[name]
        assert project.resolve(strict=True) == project
        revision = check_branch(project, base, cases[name][1], parent=data.get("forwardingParent", REV))
        assert revision == {k: row[k] for k in ("head", "tree", "changed")}
        proof = compare(run, project)
        assert proof["target"] == data["live"] and identity(proof["observed"]) == row["observed"]
        assert proof["ci"]["target"] == row["ci"] and proof["ci"]["outputs"] == row["outputs"]
        assert proof["ci"]["artifacts"] == data["initial"]["artifacts"] | row["changedOutputs"]
        return proof["ci"]["artifacts"]

    files = dict(zip(cases, parallel(verify, cases), strict=True))
    assert checkout_files(projects, cases, files) == data["writable"]
    return len(files)


def validate_pair(mixed, typed):
    def paths(data):
        outputs = {path for row in data["records"].values() for path in row["outputs"].values()}
        return outputs | {"/nix/store/" + data["live"]["root"]}

    same_machine(mixed, typed)
    assert mixed["cli"] == typed["cli"] and mixed["live"] == typed["live"]
    compiler = mixed["initial"]["outputs"]["compiler"]
    assert compiler == typed["initial"]["outputs"]["compiler"]
    shared = {compiler, "/nix/store/" + mixed["live"]["root"]}
    assert paths(mixed) & paths(typed) == shared, "unexpected output shared between studies"
    for field in ("head", "tree", "observed"):
        assert len({r[field] for d in (mixed, typed) for r in d["records"].values()}) == 200


def results(args):
    summary = {}
    split = args.split or args.fresh
    trials = {key: read(key, 100, args.fresh, split) for key in ("ts", "types")}
    validate_pair(trials["ts"], trials["types"])
    folders = {}
    for folder in args.kept:
        key = folder.name.partition("-")[0]
        if key not in trials or key in folders:
            raise ValueError("supply at most one retained directory per study")
        folders[key] = folder
    for prefix, full in trials.items():
        group = {}
        for size in SIZES:
            data = full if size == 100 else read(prefix, size, args.fresh, split)
            assert data["schema"] == (2 if split else 1)
            if split:
                same_workload(data, read(prefix, size))
            same_machine(full, data)
            group[size] = validate(data, size, prefix == "types")
            for key in ("cli", "source", "live", "initial", "pnpm", "node"):
                assert data[key] == full[key]
            assert all(row == full["records"][name] for name, row in data["records"].items())
        counts = group[100]
        if split and not args.fresh:
            from ts_measurements import paired, warm
            runs = json.loads((DATA / "split" / f"pairs-{prefix}-100-5.json").read_bytes())
            original = read(prefix, 100)
            counts["paired"] = paired(runs, original, full, counts)
            replays = json.loads((DATA / "split" / f"replay-{prefix}.json").read_bytes())
            counts["warm"] = warm(replays, original, full)
        if args.live:
            counts.update(store(full))
            assert counts["verifiedPaths"] == counts["paths"]
            assert counts["keyComparison"][".d.ts"]["conflicting"] == 0
            assert counts["keyComparison"][".js"]["mostOutputs"] == (100 if prefix == "types" else 1)
        if prefix in folders:
            counts["verifiedCheckouts"] = kept(folders[prefix], full)
        if args.branch:
            if args.branch not in full["records"]:
                raise ValueError("choose edit-001 through edit-100")
            counts["branch"] = full["records"][args.branch]
        summary[prefix] = dict(source=full["source"]["head"], sizes=group)
    return summary, trials


def html(summary, trials):
    charts = {key: dict(counts=group["sizes"][100], trial=trials[key])
              for key, group in summary.items()}
    source = (DATA / "review.html").read_text()
    assert source.count("__TYPESCRIPT_STUDY__") == 1
    value = json.dumps(charts, separators=(",", ":")).replace("<", "\\u003c")
    LAB.mkdir(parents=True, exist_ok=True)
    output = LAB / ("ts-split-review.html" if trials["ts"]["schema"] == 2 else "ts-review.html")
    output.write_text(source.replace("__TYPESCRIPT_STUDY__", value))
    print(output)


def display(summary):
    for name, group in summary.items():
        print("Mixed edits" if name == "ts" else "Type-only edits with a forwarding consumer")
        for row in group["sizes"].values():
            print(f"  branches {row['worktrees']:3}   matched files {row['files']:4}   "
                  f"store paths {row['paths']:3}   distinct bar declarations {row['downstreamDeclarations']:3}")
        last = group["sizes"][100]
        print(f"  B emitted the same bytes as its baseline on {last['unchangedConsumer']} of 100 branches.")
        print(f"  {last['compilations']} retained B compilations, {last['reused']} branches used the seed.")
        for key, cost in last["replayMs"].items():
            print(f"  {key:<16} {cost['median']:7.1f} ms  ({cost['low']:.1f} to {cost['high']:.1f}, n={cost['n']})")
        if "paired" in last:
            for arm, ms in last["paired"]["ms"].items():
                work = last["paired"]["builds"][arm]
                print(f"  {arm:<7} {work['consumer']:3} new B compiles, {work['builds']} builds   "
                      f"{ms['median']:7.1f} ms  ({ms['low']:.1f} to {ms['high']:.1f}, n=5)")
            for route, arms in last["warm"].items():
                times = "   ".join(f"{key} {v['median']:.1f} ms" for key, v in arms.items())
                print(f"  daemon {route:<9} {times}   (n=5 each, zero builds)")
        if "verifiedPaths" in last:
            print(f"  Rechecked {last['verifiedPaths']} Nix paths and their derivations.")
            for suffix, report in last["keyComparison"].items():
                print(f"  A {suffix:<5} + B inputs   groups {report['groups']:3}   "
                      f"largest number of different B inventories per group {report['mostOutputs']}")
        if "verifiedCheckouts" in last:
            print(f"  Rechecked {last['verifiedCheckouts']} branch heads, leases and generated trees.")
        if "branch" in last:
            print(json.dumps(last["branch"], indent=2))
    mixed, typed = (summary[k]["sizes"][100] for k in ("ts", "types"))
    print(f"Both 100-branch studies matched {mixed['files'] + typed['files']:,} generated files "
          f"including {mixed['declarations'] + typed['declarations']} declarations.")
    print(f"Only the live backing and compiler were shared across studies. "
          f"The two groups held {mixed['paths'] + typed['paths'] - 2} distinct Nix paths.")
    if "narBytes" in mixed:
        assert mixed["sharedNarBytes"] == typed["sharedNarBytes"]
        total = mixed["narBytes"] + typed["narBytes"] - mixed["sharedNarBytes"]
        print(f"Combined uncompressed NAR size, counting each path once, {total:,} bytes.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="verify retained Nix closures in the current Mac store")
    parser.add_argument("--fresh", action="store_true", help="read the latest split trials from the local lab")
    parser.add_argument("--split", action="store_true", help="inspect declaration reuse against the original trials")
    parser.add_argument("--kept", type=Path, action="append", default=[],
                        help="recheck every lease in a retained 100-branch group, once per study")
    parser.add_argument("--branch", help="show the recorded observation for one branch, e.g. edit-004")
    formatters = parser.add_mutually_exclusive_group()
    formatters.add_argument("--json", action="store_true")
    formatters.add_argument("--html", action="store_true", help="write an offline branch viewer")
    options = parser.parse_args()
    result, trials = results(options)
    if options.html:
        html(result, trials)
    elif options.json:
        print(json.dumps(result, indent=2))
    else:
        display(result)
