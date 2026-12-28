"""Recompute the Clot study results from the recorded public fixture and timed commands."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from fixture import FILES, ROOT, TARGETS, expected, host
from unified_summary import benchmark, cohort, group_summary, summary

DATA = ROOT / "docs/unified"
MAC = "aarch64-darwin"
TREE = re.compile(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-clot-(?:zones|portable)-tree")


def load(name):
    return json.loads((DATA / f"{name}.json").read_bytes())


def digest(records):
    return hashlib.sha256((json.dumps(records, indent=2) + "\n").encode()).hexdigest()


def reachable(rows, root):
    pending, seen = [root], set()
    while pending:
        current = pending.pop()
        if current not in seen:
            seen.add(current)
            pending.extend(rows[current]["references"])
    return [rows[p] for p in sorted(seen)]


def leases(result, count, collected):
    assert result["collected"] is collected
    records = result["checkpoints"]
    all_live = set(records["afterKill"]["live"])
    original = set(records["one"]["live"])
    released = set(records["one"]["released"])
    shared = set(result["shared"])
    assert len(all_live) == count + 4 and len(original) == count
    before = result["before"]["root"]
    after = result["after"]["root"]
    assert before != after and before in {Path(p).name for p in original - shared}
    assert after in {Path(p).name for p in released}
    assert len(shared) == count - 4 and shared < original < all_live
    assert len(released) == 4 and released == all_live - original
    assert records["both"] == records["afterKill"] and not records["both"]["released"]
    assert not records["none"]["live"] and set(records["none"]["released"]) == original
    if collected:
        recovery = result["recovery"]
        assert result["runtimeHold"] and recovery["linkUnchanged"] and recovery["proofRestored"]
        assert recovery["node"] == result["old"] and "derivation was collected" in recovery["diagnostic"]
    return original, shared


def named_roots(result, app):
    count = len(app["labels"])
    old, shared = leases(result, count, False)
    checkpoints = result["checkpoints"]
    assert result["runtimeHold"] and result["namedRoots"].keys() == checkpoints.keys()
    assert result["old"] == app["npm"]["app"] and result["new"] == app["cases"]["lib"]["app"]
    current = set(checkpoints["both"]["live"]) - old | shared
    owners = {}
    for key, edit, members in (("before", "base", old), ("after", "lib", current)):
        row = result[key]
        assert row["system"] == app["system"]
        assert row["plan_sha256"] == app["cases"][edit]["target"]["plan_sha256"]
        assert row["root"] in members and len(members) == count
        owners[row["root"]] = members
    for key, checkpoint in checkpoints.items():
        live = set(checkpoint["live"])
        paths = live | set(checkpoint["released"])
        mapping = {p: sorted(root for root, members in owners.items() if root in live and p in members)
                   for p in paths}
        counts = [len(v) for v in mapping.values()]
        assert {p for p, links in mapping.items() if links} == live
        assert result["namedRoots"][key] == dict(
            two=counts.count(2), one=counts.count(1), none=counts.count(0),
            sha256=hashlib.sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest())
    return len(shared)


def graph(data, reference):
    system = data["system"]
    os_name, cpu = TARGETS[system]
    public = data["npm"]["public"]
    assert public == reference["npm"] and set(public["packages"]) == expected(system)
    assert set(public["bins"]) == {"esbuild", "tsc", "tsserver", "tsx"}
    assert "const answer = 6 * 7;" in public["javascript"]
    assert data["refused"] == 16
    count = 10 + len(public["packages"])
    base, cases, labels = data["base"], data["cases"], data["labels"]
    assert list(labels) == sorted(labels), "unstable output label order"
    rows = {r["path"]: r for r in base["paths"]}
    assert len(rows) == len(labels) == count and rows.keys() == set(labels.values())
    packages = {r["path"]: r for r in reference["proof"]["closure"] if "-clot-pkg-" in r["path"]}
    assert {k: v for k, v in rows.items() if "-clot-pkg-" in k} == packages
    assert labels["typescript/@esbuild/" + os_name + "-" + cpu] in packages
    assert set(labels[p] for p in labels if p.startswith("typescript/")) == packages.keys()
    reads = {o["key"]: o for o in base["observed"]}
    assert len(reads) == len(base["observed"]) == 21
    absent = {k + "/clot.lock" for k in base["pins"]} | {"clot.zones.json"}
    assert {k for k, v in reads.items() if not v["present"]} == absent
    assert all((o["digest"] == "") == (k in absent) for k, o in reads.items())
    assert all(re.fullmatch("[0-9a-f]{64}", v["digest"]) for v in reads.values() if v["present"])
    assert set(base["pins"]) == {"app", "lib", "binding", "spare", "typescript"}
    for name, pin in base["pins"].items():
        assert pin["system"] == system and pin["output"] == labels[name]
        assert pin["manifest"] == reads[name + "/package.json"]["digest"]
        assert pin["upstream"] == reads[name + "/package-lock.json"]["digest"]
        file = "/app.js" if name == "typescript" else "/index.js"
        assert pin["source"] == ("" if name == "app" else reads[name + file]["digest"])
        if name == "app":
            assert pin["imports"] == {"@zone/lib": labels["lib"], "@zone/binding": labels["binding"],
                                      "@zone/spare": labels["spare"], "restate-ts-template": labels["typescript"]}
        else:
            assert not pin["imports"]
    assert all(reads["typescript/" + k]["digest"] == sha for k, sha in FILES.items())
    assert base["pins"]["app"]["upstream"] == data["commonLock"] == reads["app/package-lock.json"]["digest"]
    assert base["selected"]["binding/vendor/reader.tgz"] == base["selected"]["lib/vendor/reader.tgz"]
    assert len(base["selected"]) == count - 5
    assert data["npm"]["peers"] == dict(lib="provider@1.0.0", binding="provider@1.0.1")
    assert cases["base"]["target"] == base["target"] and cases["base"]["app"] == data["npm"]["app"]
    deltas = dict(base=set(), opposite=set(), typescript={"app", "typescript"},
                  spare={"app", "spare", "spare/native-" + os_name})
    for owner in ("lib", "binding"):
        deltas[owner] = {"app", owner, owner + "/reader", owner + "/provider"}
    assert cases.keys() == deltas.keys()
    targets = {}
    for edit, case in cases.items():
        delta = deltas[edit]
        assert case["changed"] == sorted(delta) and case["outputs"].keys() == delta
        assert case["route"] == ("tracked" if edit == "opposite" else "nix")
        add = {p["path"]: p for p in case["paths"]}
        assert len(add) == len(delta) and set(case["outputs"].values()) == add.keys()
        assert not rows.keys() & add.keys()
        current = {**labels, **case["outputs"]}
        info = {**rows, **add}
        closure = reachable(info, current["app"])
        assert len(closure) == count and {r["path"] for r in closure} == set(current.values())
        target = case["target"]
        assert target["system"] == system and target["inputs_sha256"] == target["plan_sha256"]
        assert target["closure_sha256"] == digest(closure)
        assert "/nix/store/" + target["root"] == current["app"]
        assert (target == base["target"]) == (not delta)
        assert targets.setdefault(target["root"], target) == target
        app = case["app"]
        assert app == dict(code="const x = 42;\nexport {\n  x\n};\n", version="0.25.5",
                           tag="edited" if edit == "typescript" else "initial",
                           spare=f"native-{os_name}@1.0.{int(edit == 'spare')}",
                           lib="provider@1.0." + ("2" if edit == "lib" else "0"),
                           binding="provider@1.0." + ("3" if edit == "binding" else "1"))
        for owner in ("lib", "binding"):
            reader, provider = (current[owner + "/" + name] for name in ("reader", "provider"))
            assert info[reader]["references"] == [provider] and provider.endswith(app[owner].replace("@", "-"))
            assert set(info[current[owner]]["references"]) == {provider, reader}
    assert len(targets) == 5
    flat = data["standalone"]
    assert flat["root"].endswith("-clot-portable-tree") and flat["system"] == system
    assert flat["inputs_sha256"] != flat["plan_sha256"] and flat["root"] not in targets
    targets[flat["root"]] = flat
    hold = data["retention"]
    original, shared = leases(hold, count, False)
    assert original == rows.keys() and shared == {labels[p] for p in labels if p not in deltas["lib"]}
    assert hold["old"] == cases["base"]["app"] and hold["new"] == cases["lib"]["app"]
    assert hold["before"] == base["target"] and hold["after"] == cases["lib"]["target"]
    return targets


def formats(data, system):
    assert data["system"] == system and data["native"] == (system == MAC)
    cases = data["cases"]
    assert len(cases) == 8 and len({case["target"]["root"] for case in cases.values()}) == 8
    assert all(c["target"]["system"] == system for c in cases.values())
    packages = data["packages"]
    assert all(len(set(packages[k])) == 4 for k in ("base", "change"))
    assert len(set(packages["base"]) & set(packages["change"])) == 3
    for manager in ("npm", "pnpm", "bun"):
        for name in ("base", "change"):
            case = cases[manager + "/" + name]
            assert case["archives"] == case["instances"] == 4
            assert case["result"] == {"clot-a": "1.0.0/1.0.0",
                                      "clot-b": ("1.0.0" if name == "base" else "1.1.0") + "/2.0.0"}
    for name, count in (("pnpm/peers", 5), ("npm/twins", 4)):
        case = cases[name]
        assert case["instances"] == count + 1 and case["archives"] == count
        assert sorted(case["result"].values()) == ["1.0.0/1.0.0", "1.0.0/2.0.0"]
    return {v["target"]["root"]: v["target"] for v in cases.values()}


def check_store(targets, *, inspect=None):
    system = host()
    roots = []
    for name, row in targets.items():
        assert name == row["root"] and TREE.fullmatch(name) and row["system"] == system
        path = Path("/nix/store") / name
        assert not path.is_symlink() and path.is_dir(), f"missing measured output {name}"
        plan = path / ".clot-plan.json"
        assert not plan.is_symlink() and plan.is_file()
        assert hashlib.sha256(plan.read_bytes()).hexdigest() == row["plan_sha256"]
        roots.append(str(path))
    with TemporaryDirectory() as home:
        env = dict(HOME=home, PATH=os.environ["PATH"], NIX_USER_CONF_FILES="/dev/null",
                   NIX_REMOTE="daemon" if system == MAC else "local",
                   NIX_CONFIG="experimental-features = nix-command flakes\nallow-import-from-derivation = false\n"
                              "substituters =\nbuilders =\naccept-flake-config = false\n")

        def nix(*args):
            return subprocess.check_output(["nix", "--offline", *args], env=env, cwd=home, timeout=300)

        info = json.loads(nix("path-info", "--recursive", "--json", "--json-format", "1", *roots))
        recipes = {path: item["deriver"] for path, item in info.items()}
        for path, drv in recipes.items():
            assert re.fullmatch(r"/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-clot-[A-Za-z0-9._-]+", path)
            assert re.fullmatch(r"/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-clot-[A-Za-z0-9._-]+\.drv", drv)
            assert Path(drv).is_file(), f"missing measured derivation {drv}"
        definitions = json.loads(nix("derivation", "show", *sorted(recipes.values())))
        items = definitions.get("derivations", definitions)
        assert len(items) == len(recipes)
        assert {data["env"]["out"]: "/nix/store/" + Path(k).name for k, data in items.items()} == recipes
        if inspect:
            inspect({entry["env"]["out"]: entry for entry in items.values()}, recipes, info)
        nix("store", "verify", "--recursive", *roots)
    records = {p: dict(path=p, narHash=item["narHash"], references=sorted(item["references"]))
               for p, item in info.items()}
    covers = {}
    for root in roots:
        row = targets[Path(root).name]
        assert info[root]["deriver"] == "/nix/store/" + row["drv"]
        closure = reachable(records, root)
        assert digest(closure) == row["closure_sha256"]
        covers[row["root"]] = {v["path"] for v in closure}
    assert set(records) == set.union(*covers.values())
    return records, covers


def live(targets):
    records, covers = check_store(targets)
    if host() == MAC:
        measured = load("paired")
        app = load("unified-" + MAC)
        original = set(app["labels"].values())
        keep = original - {app["labels"][key] for key in app["cases"]["lib"]["changed"]}
        for i, case in enumerate(measured["warm"]):
            for j, arm in enumerate(case["assignment"]):
                new = covers[case["targets"][arm]["root"]]
                assert new & original == keep and len(new) == len(original)
                patch = measured["start"] + i * 2 + j
                assert {p.split("-clot-", 1)[1] for p in new - keep} == {
                    "zones-tree", "zone-lib", "peer-reader-1.0.0", "leaf-provider-1.0." + str(patch)}
    return dict(roots=len(covers), paths=len(records))


def report(check_live=False):
    references = load("../portable/proofs")["targets"]
    systems = {}
    targets = {}
    for system in TARGETS:
        app, managers = load("unified-" + system), load("formats-" + system)
        assert app["system"] == system
        roots = graph(app, references[system]["public"])
        held = named_roots(load("roots-" + system), app)
        roots.update(formats(managers, system))
        targets[system] = roots
        systems[system] = dict(packages=len(app["npm"]["public"]["packages"]), outputs=len(app["labels"]),
                               edits={key: case["changed"] for key, case in app["cases"].items()},
                               rejected=app["refused"], shared=held, nativeFormats=managers["native"])
    mac = load("unified-" + MAC)
    linux = load("unified-x86_64-linux")
    assert mac["commonLock"] == linux["commonLock"]
    assert mac["base"]["observed"] == linux["base"]["observed"]
    for key in ("lib", "binding", "typescript", "spare", "opposite", "base"):
        assert mac["cases"][key]["target"]["plan_sha256"] != linux["cases"][key]["target"]["plan_sha256"]
    records = load("standalone")
    assert set(records) == {"schema", "shared", "targets"} and records["schema"] == 2
    source = records["shared"]
    assert source["upstream_sha256"] == FILES["package-lock.json"]
    assert source["manifest_sha256"] == FILES["package.json"]
    policy, = (o for o in mac["base"]["observed"] if o["key"] == "typescript/@policy")
    assert source["policy_sha256"] == policy["digest"]
    assert records["targets"] == [load("unified-" + system)["standalone"] for system in sorted(TARGETS)]
    assert all(t["inputs_sha256"] == digest(source) for t in records["targets"])
    scratch = load("collection")
    leases(scratch, 22, True)
    assert scratch["old"] == mac["npm"]["app"] and scratch["new"] == mac["cases"]["lib"]["app"]
    for stage, edit in (("before", "base"), ("after", "lib")):
        assert scratch[stage]["plan_sha256"] == mac["cases"][edit]["target"]["plan_sha256"]
    pairs, groups = load("paired"), load("worktrees")
    assert pairs["cli"] == groups["cli"] == mac["cli"] and pairs["system"] == groups["system"] == MAC
    assert mac["base"]["target"] == groups["target"] == pairs["warm"][0]["targets"]["base"]
    assert pairs["before"]["daemon"] == groups["before"]["daemon"]
    assert len(pairs["warm"]) == len(pairs["cold"]) == len(groups["rounds"]) == 12
    assert groups["size"] == 16
    individual = benchmark(pairs)
    batch = cohort(groups)
    for pair in pairs["warm"]:
        for arm in ("nix", "tracked"):
            row = pair["targets"][arm]
            targets[MAC][row["root"]] = row
    result = dict(systems=systems, paired=individual, cohort=batch)
    if check_live:
        result["live"] = live(targets[host()])
    return result


def review(result):
    source = Path(__file__).with_name("unified_review.html").read_text()
    graphs = {}
    for system in TARGETS:
        graph = load("unified-" + system)
        graphs[system] = {k: graph[k] for k in ("labels", "commonLock", "cases")}
    data = dict(platforms=graphs, group=result["cohort"], pairs=result["paired"]["results"])
    encoded = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    assert source.count("__CLOT_STUDY_JSON__") == 1
    output = ROOT / ".lab/portable/unified-review.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(source.replace("__CLOT_STUDY_JSON__", encoded))
    print(output.relative_to(ROOT))


def main():
    if not __debug__:
        raise SystemExit("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="verify surviving objects in this platform's Nix store")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true")
    mode.add_argument("--html", action="store_true", help="write an offline comparison under .lab/portable")
    args = parser.parse_args()
    result = report(args.live)
    if args.html:
        return review(result)
    if args.json:
        print(json.dumps(result, indent=2))
        return
    for system, row in result["systems"].items():
        print(f'{system:>16}   {row["outputs"]} outputs   {row["packages"]} upstream paths preserved'
              f'   {row["rejected"]} refusals   native format comparisons {row["nativeFormats"]}')
    print("Six closure digests per platform matched. Nix reported 18 Mac and 17 Linux objects held by both roots.")
    print("Mac collection retained 26, 26, 22, then 0 outputs. Linux checked the root mapping without collection.")
    summary(load("paired"))
    group_summary(result["cohort"])
    if args.live:
        print(f'Live Nix verification passed on {host()} for {result["live"]["roots"]} roots'
              f' and {result["live"]["paths"]} distinct store objects.')


if __name__ == "__main__":
    main()
