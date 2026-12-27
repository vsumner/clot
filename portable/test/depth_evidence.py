"""Check the native reference, executed derivations and checkout-specific proof receipts."""
from collections import Counter
from pathlib import Path
import math
import re
from statistics import median

from branch_records import check_time, duration, same_machine
from depth_cases import C, D, KINDS, U
from depth_counts import ARMS, FORCE, expected
from depth_fixture import LOCK, PACKAGES, REV
from depth_oracle import ORIGINAL, changes
from depth_paths import TOOLS, slot
from fan_evidence import comparison, summary
from ts_fixture import identity
from ts_results import HASH, git_commit, target

ID = re.compile("[0-9a-f]{40}")
NIX = r"[0-9abcdfghijklmnpqrsvwxyz]{32}-clot-"
HEADER = ("schema", "source", "inputs", "size", "kind", "uneven")
FOCUS = ("f068e9c387868b99a80b1c3c0ab099e086be4ec2482efe1d3ce36977eb2ff266",
         "86bb5c501c9cfda7f17372847ed7525650874312440e0be7ee48b52ff5353a88")
UNEVEN = "51f3dd229c1cc8157da6466fb1dc50a3537b474536a849695a5f569591519a7e"


def edits(native):
    kinds = (native["kind"],) if native["kind"] != "mixed" else KINDS
    return {f"edit-{i + 1:03}": kinds[i % len(kinds)] for i in range(native["size"])}


def observations(native, which, typed=True):
    result = []
    uneven = native["uneven"]

    def add(i, kind, extra):
        x, y = 11 + i * (kind == "middle"), 37 + i * (kind == "outer")
        strategy = f"branch-{i:03}" if kind == "types" else ""
        result.append(dict(plain=[11, y], offset=[x, y + 5 + i * (kind == "leaf")], typed=typed,
                           strategy=strategy, terminals=2 if extra else 0))

    cases = list(edits(native).values())
    if which == "native":
        cases.insert(0, "base")
    for i, kind in enumerate(cases, start=int(which != "native")):
        if which != "trial":
            add(i, kind, which == "daemon" and uneven)
        add(i, kind, uneven)
    return dict(count=len(result), typed=len(result) if typed else 0,
                observations=identity(result), terminals=sum(r["terminals"] for r in result))


def outputs(native):
    seed = native["original"]
    return identity({k: identity(seed | v) for k, v in native["edits"].items()})


def check_native(native):
    same_machine(native, native)
    assert native["schema"] == 1 and native["source"]["dirty"] is False
    assert ID.fullmatch(native["source"]["head"]) and native["start"]["daemon"]["url"] == "daemon"
    assert native["upstream"] == REV and native["rawLock"] == LOCK and native["pnpm"] == "9.6.0"
    assert native["node"].endswith("-nodejs-slim-" + native["start"]["node"][1:] + "/bin/node")
    assert native["kind"] in (*KINDS, "mixed") and type(native["uneven"]) is bool
    assert all(HASH.fullmatch(native[k]) for k in ("inputs", "projected"))
    assert native["focusedLock"] == FOCUS[int(native["uneven"])]
    original = native["original"]
    assert all(HASH.fullmatch(v) for v in original.values())
    assert len(original) == 176 + 8 * native["uneven"]
    assert identity({k: v for k, v in original.items() if k.split("/")[1] in PACKAGES}) == ORIGINAL
    if native["uneven"]:
        assert identity(original) == UNEVEN
        for suffix in (".js", ".js.map", ".d.ts"):
            a, b = (original[f"packages/{p}/dist/index{suffix}"] for p in ("light", "heavy"))
            assert (a == b) == (suffix != ".d.ts")
    cases = edits(native)
    assert list(cases) == list(native["edits"]) and native["probes"] == observations(native, "native")
    seen = set()
    for key, kind in cases.items():
        delta = native["edits"][key]
        assert set(delta) == changes(kind)
        assert all(original[k] != v and HASH.fullmatch(v) for k, v in delta.items())
        seen.add(identity(delta))
    assert len(seen) == len(cases)


def common(native, record):
    same_machine(native, record)
    assert all(record[k] == native[k] for k in HEADER)
    assert record["oracle"] == identity(native)
    assert record["tools"].keys() == {"direct", "layered"} and len(set(record["tools"].values())) == 2
    assert all(re.fullmatch("/nix/store/" + NIX + "portable/bin/clot", v) for v in record["tools"].values())


def work(native, arm, row):
    counts = expected(edits(native).values(), arm, native["uneven"])
    assert row["new"] == counts and row["files"] == native["size"] * len(native["original"])
    assert row["outputs"] == outputs(native)
    assert HASH.fullmatch(row["producers"]) and HASH.fullmatch(row["trees"])
    for label, pkg in zip(TOOLS, ("typescript-5.6.3", "types-node-20.10.6", "undici-types-5.26.5"), strict=True):
        assert re.fullmatch(NIX + "pkg-" + re.escape(pkg), row["tools"][label])
    return counts


def daemon_path(arm, paths, counts):
    layered = arm == "layered"
    assert paths.keys() == {*counts, *(slot(m, layered) for m in counts), *TOOLS, "root"}
    assert re.fullmatch("/nix/store/" + NIX + "zones-tree", paths["root"])
    for member in counts:
        key = slot(member, layered)
        prefix = "zone-" if key == member else "ts-compile-"
        assert re.fullmatch("/nix/store/" + NIX + prefix + member, paths[key])
        assert key == member or paths[member] == paths["root"]


def check_locations(native, arm, data):
    size, cases = native["size"], edits(native)
    base, outputs, stats = data["initial"], data["outputs"], data["stats"]
    counts = work(native, arm, stats)
    assert data["writable"] == size * (len(native["original"]) * 5 // 4 + len(counts))
    crossed = ["runtime", "declaration"] if native["kind"] == "types" else ["runtime"]
    assert data["rejected"] == dict(stale=size, crossed=crossed)
    assert data["probes"] == observations(native, "daemon")
    assert list(outputs) == list(data["targets"]) == list(cases)
    assert stats["trees"] == identity({n: p["root"] for n, p in outputs.items()})
    assert stats["producers"] == identity({n: p["utils"] for n, p in outputs.items()})
    daemon_path(arm, base, counts)
    assert all(base[k] == "/nix/store/" + stats["tools"][k] for k in TOOLS)
    target(data["live"])
    projects = set()
    for key, paths in outputs.items():
        daemon_path(arm, paths, counts)
        admission = data["targets"][key]
        target(admission)
        assert paths["root"] == "/nix/store/" + admission["root"]
        assert all(paths[k] == base[k] for k in TOOLS)
        changed = expected([cases[key]], arm, native["uneven"])
        for member in counts:
            name = slot(member, arm == "layered")
            assert (paths[name] != base[name]) == bool(changed[member])
            projects.add(paths[name])
    for k in ("root", "drv", "plan_sha256"):
        assert len({r[k] for r in data["targets"].values()} | {data["live"][k]}) == size + 1
    assert base["root"] not in {p["root"] for p in outputs.values()}
    for member, n in counts.items():
        name = slot(member, arm == "layered")
        assert len({p[name] for p in outputs.values()} - {base[name]}) == n
    held = data["held"]
    assert held["projects"] == len(projects) and held["paths"] == len(projects) + size + 4
    assert held["narBytes"] > held["toolsBytes"] > 0
    assert all(HASH.fullmatch(held[k]) for k in ("derivations", "inventory"))
    return {"live": identity(dict.fromkeys(cases, data["live"])), "frozen": identity(data["targets"])}


def daemon_cost(native, cost, changed, route, wanted):
    check_time(cost, native["start"]["cores"])
    assert cost["code"] == 0 and cost["checked"] == native["size"] and cost["changed"] == changed
    assert cost["targets"] == wanted and cost["route"] == route
    assert cost["builds"] == len(set(cost["built"])) == len(cost["built"])
    assert all(re.fullmatch(NIX + r"[a-zA-Z0-9._-]+\.drv", s) for s in cost["built"])
    if not changed:
        assert cost["builds"] == 0


def check_daemon(native, record):
    common(native, record)
    cases = edits(native)
    branches = record["branches"]
    assert list(branches) == list(cases) and len({b["tree"] for b in branches.values()}) == len(cases)
    direct, layered = (record["arms"][arm] for arm in ARMS["base"])
    assert ID.fullmatch(direct["parent"]) and record["arms"].keys() == set(ARMS["base"])
    for name, kind in cases.items():
        branch = branches[name]
        assert branch["changed"] == [dict(leaf=U, middle=C, outer=D, types=U)[kind]]
        assert ID.fullmatch(branch["tree"]) and git_commit(name, branch, direct["parent"]) == branch["head"]
        a, b = direct["outputs"][name], layered["outputs"][name]
        assert a["root"] != b["root"] and all(a[k] == b[k] for k in (*TOOLS, "utils"))
    for k in ("live", "git", "parent", "writable", "probes"):
        assert direct[k] == layered[k]
    assert direct["git"] == identity(branches)
    targets = {}
    for arm, data in record["arms"].items():
        wanted = targets[arm] = check_locations(native, arm, data)
        c = data["costs"]
        assert HASH.fullmatch(c["seed"]["targets"]) and c["seed"]["targets"] not in wanted.values()
        builds = c["edits"]["built"]
        owned = {v["drv"] for v in data["targets"].values()}
        trees = {v for v in builds if v.endswith("-clot-zones-tree.drv")}
        assert len(trees - owned) <= stages(native, arm)
        allowed = {Path(v).name.partition("-")[2] + ".drv" for p in data["outputs"].values() for v in p.values()}
        assert all(v.partition("-")[2] in allowed for v in builds)
        for step, mode in (("live", "live"), ("seed", None), ("unchanged", "live"), ("edits", "frozen")):
            changed = step != "unchanged"
            daemon_cost(native, c[step], native["size"] if changed else 0, "nix" if changed else "tracked",
                        wanted[mode] if mode else c["seed"]["targets"])
        assert all(duration(c[k]) for k in ("seedBuildMs", "otherEditsMs"))

    expected_order = [(n, mode, route, arm)
                      for n in range(1, 7 if native["size"] == 100 else 2)
                      for mode in ("live", "frozen")
                      for route in (("tracked", "nix") if n % 2 else ("nix", "tracked"))
                      for arm in (ARMS["base"] if n % 2 else ARMS["base"][::-1])]
    groups = {}
    for (n, mode, route, arm), row in zip(expected_order, record["replay"], strict=True):
        assert (n, mode, route, arm) == (row["trial"], row["mode"], row["route"], row["arm"])
        daemon_cost(native, row, 0, route, targets[arm][mode])
        groups.setdefault("-".join([arm, mode, route]), []).append(row["ms"])
    return {k: summary(v) for k, v in groups.items()}


def stages(native, arm):
    return (2 + int(native["uneven"])) if arm != "direct" else 0


def phase(native, cost, builds, trace):
    check_time(cost, native["start"]["cores"])
    assert cost["checked"] == native["size"] and cost["builds"] == builds and cost["code"] == 0
    for key in ("load", "endLoad"):
        assert len(cost[key]) == 3 and all(math.isfinite(v) and v >= 0 for v in cost[key])
    assert all(HASH.fullmatch(cost[k]) for k in ("targets", "derivations"))
    assert ("spans" in cost) == trace
    return cost["targets"], cost["derivations"]


def compiler_budget(events, phase, cost, jobs, build=None):
    rows = [e for e in events if e["phase"] == phase]
    start = min(e["start"] for e in rows)
    end = max(e["start"] + round(e["ms"] * 1e6) for e in rows)
    budget = build or {"spanMs": cost["ms"], "sumMs": cost["ms"]}
    assert (end - start) / 1e6 <= budget["spanMs"] + 0.001
    assert sum(e["ms"] for e in rows) <= jobs * budget["sumMs"] + 1
    points = []
    for e in rows:
        points.extend(((e["start"], 1), (e["start"] + round(e["ms"] * 1e6), -1)))
    active = 0
    for _, change in sorted(points):
        active += change
        assert 0 <= active <= jobs
    return start, end


def trace_summary(native, sample, counts, jobs):
    spans = sample["edits"]["spans"]
    for step in ("publish", "confirm", "admit", "nix-store", "verify"):
        assert spans[step]["calls"] == native["size"]
    assert spans["verify_all"]["calls"] == 1
    build = spans["nix build"]
    plan = spans["select compile-many"]
    assert build["calls"] == 1 + sample["indexes"]
    assert 1 <= plan["calls"] <= native["size"] and spans["compile_checkouts"]["calls"] == 1
    for label in ("nix build", "select compile-many", "compile_checkouts", "verify_all", "admit", "nix-store",
                  "publish", "confirm"):
        stage = spans[label]
        workers = min(8, native["size"]) if label in ("admit", "nix-store") else 1
        assert 0 < stage["spanMs"] <= sample["edits"]["ms"] and 0 < stage["sumMs"] <= workers * stage["spanMs"] + 0.005
    phases = ("compile_checkouts", "nix build", "verify_all", "admit", "publish", "confirm")
    assert sum(spans[p]["spanMs"] for p in phases) <= sample["edits"]["ms"] + 0.005
    assert spans["nix-store"]["spanMs"] <= spans["admit"]["spanMs"]
    assert plan["spanMs"] <= spans["compile_checkouts"]["spanMs"]
    events = sample["compiles"]
    assert len({c["output"] for c in events}) == len(events) == len(counts) + sum(counts.values())
    actual = Counter((c["phase"], c["project"]) for c in events)
    for key, n in counts.items():
        assert actual["seed", key] == 1 and actual["edits", key] == n
    for c in events:
        check_time(c, native["start"]["cores"])
        assert type(c["start"]) is int and c["start"] > 0
        project = c["project"]
        style = "zone-" if sample["arm"] == "direct" or project == "utils" else "ts-compile-"
        assert re.fullmatch(NIX + style + project, c["output"]) and c["exit"] == 0
    edited = [r for r in events if r["phase"] == "edits"]
    _, seed_end = compiler_budget(events, "seed", sample["seed"], jobs)
    edit_start, _ = compiler_budget(events, "edits", sample["edits"], jobs, build)
    assert seed_end < edit_start
    costs = {}
    for name, n in counts.items():
        if not n:
            continue
        rows = [r for r in edited if r["project"] == name]
        costs[name] = dict(count=n, wall=summary([r["ms"] for r in rows]),
                           cpu=summary([r["cpuMs"] for r in rows]))
    return dict(members=costs, nixMs=build["sumMs"], wallMs=sample["edits"]["ms"],
                plannerMs=plan["sumMs"], calls=build["calls"], verifyMs=spans["verify_all"]["spanMs"],
                admissionMs=spans["admit"]["spanMs"], publishMs=spans["publish"]["spanMs"],
                compilerCpuMs=round(sum(e["cpuMs"] for e in edited), 3))


def paired(native, daemon, run, control, jobs, profile, reverse=False):
    common(native, run)
    assert run["qualification"] == identity(daemon) and run["tools"] == daemon["tools"]
    assert (run["jobs"], run["cores"], run["store"], run["control"]) == (jobs, 1, "fresh local", control)
    assert run["profiled"] is profile and run["reverse"] is reverse
    arms = ARMS[control]
    order = [(i + 1, arm) for i in range(1 if profile else 6)
             for arm in (arms[::-1] if i % 2 != reverse else arms)]
    assert len(run["samples"]) == len(order)
    signatures, calls, totals, traced = {}, {}, {}, {}
    for (i, arm), s in zip(order, run["samples"], strict=True):
        assert (s["pair"], s["arm"]) == (i, arm)
        reference = daemon["arms"]["direct"]
        assert s["git"] == reference["git"] and s["parent"] == reference["parent"]
        assert s["probe"] == observations(native, "trial", profile)
        stats = s["stats"]
        counts = work(native, arm, stats)
        indexes = stages(native, arm)
        assert s["indexes"] == indexes
        forced = sum(v + 1 for k, v in counts.items() if k != "utils" and FORCE[arm] in (k, "all"))
        assert s["providerKeys"] == forced
        calls[arm] = counts
        builds = totals[arm] = native["size"] + sum(counts.values()) + indexes
        seed = phase(native, s["seed"], len(counts) + 4 + indexes, False)
        edits_stamp = phase(native, s["edits"], builds, profile)
        assert all(a != b for a, b in zip(seed, edits_stamp, strict=True))
        signature = (seed, edits_stamp, stats)
        assert signatures.setdefault(arm, signature) == signature
        assert ("compiles" in s) == profile
        if profile:
            traced[arm] = trace_summary(native, s, counts, jobs)
    first, second = (signatures[arm] for arm in arms)
    assert all(x != y for x, y in zip(first[1], second[1], strict=True))
    a, b = first[2], second[2]
    assert all(a[k] == b[k] for k in ("tools", "producers", "outputs"))
    assert a["trees"] != b["trees"]
    if control == "cost":
        assert len(set(totals.values())) == 1 and native["uneven"] and native["kind"] == "leaf"
    return dict(new=calls, builds=totals), traced


def measurements(run, phase, arms):
    result = comparison(run, phase, arms)
    phases = ("seed", "edits") if phase == "both" else (phase,)
    pairs = []
    for first, second in zip(run["samples"][::2], run["samples"][1::2], strict=True):
        times = {row["arm"]: sum(row[p]["ms"] for p in phases) for row in (first, second)}
        loads = [row[p][k][0] for row in (first, second) for p in phases for k in ("load", "endLoad")]
        pairs.append(dict(first=first["arm"], ms=times, load=[min(loads), max(loads)]))
    a, b = arms
    assert len(pairs) == result["n"] and sum(row["ms"][b] < row["ms"][a] for row in pairs) == result["wins"]
    savings = [100 * (1 - row["ms"][b] / row["ms"][a]) for row in pairs]
    assert summary(savings) == result["savedPercent"]
    result["savedPercent"] = [median(savings), min(savings), max(savings)]
    return dict(**result, pairs=pairs)


def series(native, daemon, profile, run, *, control, jobs, reverse=False):
    work_done, traces = paired(native, daemon, profile, control, jobs, True)
    assert run["trace"] == identity(profile)
    actual, _ = paired(native, daemon, run, control, jobs, False, reverse)
    assert work_done == actual
    costs = {name: measurements(run, name, ARMS[control]) for name in ("seed", "edits", "both")}
    return dict(**work_done, **costs, traces=traces)
