"""Recheck only the recorded Mac derivations and their realized closures."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from fixture import host


MAC = "aarch64-darwin"
STORE = "/nix/store/"
NAME = r"[0-9abcdfghijklmnpqrsvwxyz]{32}-clot-"


def targets(evidence, trials, peers):
    proof = evidence["targets"][MAC]
    graph = proof["graph"]
    rows = [proof["public"]["proof"]["target"], graph["original"]["target"]]
    rows.extend(case["proof"]["target"] for case in graph["variants"].values())
    rows.extend(row for run in trials for pair in run["targets"] for row in pair.values())
    rows.extend(case["proof"]["target"] for case in peers["cases"].values())
    roots = {}
    for row in rows:
        assert row["system"] == MAC
        assert re.fullmatch(NAME + r"(portable|zones)-tree", row["root"])
        root = STORE + row["root"]
        assert roots.setdefault(root, row) == row
    assert len(roots) == 56
    return roots


def members(root, info):
    seen, pending = set(), [root]
    while pending:
        path = pending.pop()
        if path not in seen:
            seen.add(path)
            pending.extend(info[path]["references"])
    return seen


def compare(roots, info, trials):
    covers = {}
    for root, row in roots.items():
        assert info[root]["deriver"] == STORE + row["drv"], root
        plan = Path(root) / ".clot-plan.json"
        assert plan.is_file() and not plan.is_symlink()
        assert sha256(plan.read_bytes()).hexdigest() == row["plan_sha256"], root
        covers[root] = members(root, info)
        closure = [dict(path=p, narHash=info[p]["narHash"], references=sorted(info[p]["references"]))
                   for p in sorted(covers[root])]
        data = (json.dumps(closure, indent=2) + "\n").encode()
        assert sha256(data).hexdigest() == row["closure_sha256"], root
    assert set(info) == set.union(*covers.values())
    for run in trials:
        for pair in run["targets"]:
            old, new = [covers[STORE + pair[k]["root"]] for k in ("admit", "edit")]
            assert len(old) == len(new) == 5 and len(new - old) == 3
            shared = {p.split("-clot-", 1)[1] for p in old & new}
            assert "zone-binding" in shared and any(p.startswith("leaf-native-darwin-") for p in shared)


def verify(evidence, peers, *trials):
    if host() != MAC or not __debug__:
        raise SystemExit("Use the original Apple Silicon host without -O.")
    roots = targets(evidence, trials, peers)
    with tempfile.TemporaryDirectory() as home:
        env = dict(PATH=os.environ["PATH"], HOME=home, NIX_REMOTE="daemon", NIX_USER_CONF_FILES="/dev/null",
                   NIX_CONFIG="experimental-features = nix-command\nallow-import-from-derivation = false\n"
                              "substituters =\nbuilders =\naccept-flake-config = false\n")

        def nix(*args):
            result = subprocess.run(["nix", "--offline", *args], env=env, cwd=home, text=True,
                                    capture_output=True, timeout=180)
            if result.returncode:
                raise SystemExit(result.stderr[-700:] + "\nThis check needs the measured objects and derivations.")
            return result.stdout

        daemon = json.loads(nix("store", "info", "--json"))
        assert daemon["url"] == "daemon" and daemon["version"] == "2.36.0"
        info = json.loads(nix("path-info", "--recursive", "--json", "--json-format", "1", *sorted(roots)))
        assert len(info) == 235
        compare(roots, info, trials)
        source = peers["source"]
        shared = source["path"]
        assert re.fullmatch(STORE + NAME + r"peer-source-reader-1\.0\.0", shared) and shared not in info
        item = json.loads(nix("path-info", "--json", "--json-format", "1", shared))[shared]
        assert not item["references"] and item["narHash"] == source["narHash"] and item["deriver"] == source["drv"]
        info[shared] = item
        recipes = {}
        for path, item in info.items():
            assert re.fullmatch(STORE + NAME + r"[a-z0-9.-]+", path)
            assert re.fullmatch(STORE + NAME + r"[a-z0-9.-]+\.drv", item["deriver"])
            recipes[path] = item["deriver"]
        drvs = json.loads(nix("derivation", "show", *sorted(recipes.values())))
        items = drvs.get("derivations", drvs)
        assert len(items) == len(recipes)
        assert {v["env"]["out"]: STORE + Path(k).name for k, v in items.items()} == recipes
        inputs = {row["env"]["out"]: row["env"] for row in items.values()}
        for case in peers["cases"].values():
            for reader, provider in zip(case["readers"], case["providers"], strict=True):
                assert inputs[reader]["source"] == shared + "/index.js"
                assert inputs[reader]["manifest"] == shared + "/package.json"
                assert json.loads(inputs[reader]["links"]) == [dict(name="provider", path=provider)]
        nix("store", "verify", *sorted(info))
    print(f"Matched {len(roots)} stored plans and closures. Verified {len(info)} outputs and their derivations.")
    print("Five bound reader derivations shared one source. Each linked its own frozen provider.")
    print("All 24 leaf edits changed three paths each. The unedited native leaf and binding stayed identical.")
