import argparse
import contextlib
import csv
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from layers import fixture
from plans import POLICY
from reference import LOCKS, ROOT, run
from store import NIX, STORE
from worktrees import trial


class Daemon:
    store = Path("/nix/store")

    def __init__(self, folder, binary, revision):
        self.root = folder
        home = folder / "home"
        home.mkdir()
        self.env = dict(HOME=str(home), PATH=os.environ["PATH"], LC_ALL="C",
                        NIX_USER_CONF_FILES="/dev/null", NIX_REMOTE="daemon",
                        NIX_CONFIG="experimental-features = nix-command flakes\nallow-import-from-derivation = false\n"
                                   "substituters =\nbuilders =\naccept-flake-config = false\n",
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        self.binary = binary.resolve(strict=True)
        if self.binary.parent.parent.parent != self.store or self.binary.parts[-2:] != ("bin", "clot"):
            raise ValueError("use a packaged Clot binary in /nix/store")
        info = json.loads(self.call(NIX, "--offline", "store", "info", "--json"))
        if info["url"] != "daemon" or self.call(NIX, "--offline", "eval", "--raw", "--expr", "builtins.storeDir") != str(self.store):
            raise RuntimeError("expected the local Nix daemon")
        self.revision = self.call("git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
        self.inventory = dict(daemon=info, client=self.call(NIX, "--version"), cli=str(self.binary),
                              revision=self.revision, cases={})
        print(self.inventory, file=sys.stderr, flush=True)

    def call(self, *args):
        return run(args, ROOT, self.env)

    def closure(self, tree):
        return {Path(path) for path in self.call(STORE, "--query", "--requisites", tree).splitlines()}

    def record(self, project, adapter, mirror, tree, recipe, proof, count, prepared):
        control = json.loads(self.call(NIX, "--offline", "eval", "--impure", "--json",
                                       "--file", ROOT / "tests/daemon.nix", "--argstr", "project", project,
                                       "--argstr", "adapter", adapter, "--argstr", "mirror", mirror,
                                       "--argstr", "policy", POLICY, "--argstr", "revision", self.revision, "identity"))
        assert control == {"drvPath": recipe, "path": str(tree)}, control
        info = json.loads(self.call(NIX, "--offline", "path-info", "--recursive", "--json", "--json-format", "1", tree))
        receipt = json.loads(proof)
        packages = {str(self.store / i["path"]): i["nar_hash"] for i in receipt["instances"]}
        assert len(packages) == count and receipt["root"] == tree.name
        hashes = {**packages, str(tree): receipt["nar_hash"]}
        assert hashes == {name: row["narHash"] for name, row in info.items()}
        derivations = {name: row["deriver"] for name, row in info.items()}
        assert derivations[str(tree)] == recipe and all(d.endswith(".drv") for d in derivations.values())
        assert len(set(derivations.values())) == count + 1
        recipes = json.loads(self.call(NIX, "--offline", "derivation", "show", *sorted(derivations.values())))
        assert {r["env"]["out"] for r in recipes.get("derivations", recipes).values()} == set(hashes)
        key = f"{count}-{adapter}"
        assert key not in self.inventory["cases"]
        self.inventory["cases"][key] = dict(root=str(tree), derivations=derivations, hashes=hashes,
                                             proof=hashlib.sha256(proof.encode()).hexdigest())
        print(key, "ordinary preparation", prepared, "matching flake and complete closure", tree, file=sys.stderr, flush=True)

    def finish(self, count):
        cases = [self.inventory["cases"][f"{count}-{adapter}"] for adapter in LOCKS]
        assert len({r["root"] for r in cases}) == len(LOCKS)
        for field in ("derivations", "hashes"):
            packages = [{k: v for k, v in r[field].items() if k != r["root"]} for r in cases]
            assert all(p == packages[0] for p in packages)


def benchmark(store, rounds):
    rows = []
    for case, count in (("layers", 17), ("layers-limit", 128)):
        mirror = fixture(store.root / case / "fixture", binary=store.binary, limit=count == 128)
        for adapter in LOCKS:
            rows.extend(trial(store, store.binary, None, case, adapter, mirror, rounds, store.record))
        store.finish(count)
    assert len(rows) == 12 * rounds
    for row in rows:
        check = store.inventory["cases"][f"{row['packages']}-{row['adapter']}"]
        assert str(store.store / row["root"]) == check["root"]
        assert str(store.store / row["recipe"]) == check["derivations"][check["root"]]
        assert row["proof"] == check["proof"]
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Explicit offline normal-daemon benchmark. Creates real store outputs and temporary project roots.")
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=10)
    args = parser.parse_args()
    if not __debug__ or args.rounds < 2 or args.rounds % 2:
        parser.error("use positive even rounds and run without -O")
    if args.inventory.exists():
        parser.error("choose a fresh path for the inventory")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="daemon-test-") as folder:
        with contextlib.redirect_stdout(sys.stderr):
            store = Daemon(Path(folder), args.binary, args.revision)
            rows = benchmark(store, args.rounds)
        with args.inventory.open("x") as output:
            json.dump(store.inventory, output, sort_keys=True, indent=2)
            output.write("\n")
    writer = csv.DictWriter(sys.stdout, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    print("passed", len(rows), "errors 0", file=sys.stderr)
