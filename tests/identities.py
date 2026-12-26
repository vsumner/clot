import argparse
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

from plans import invoke
from reference import FIXTURES, ROOT, twins


def evaluate(folder, binary, revisions):
    uri = "local://?root=" + str(folder)
    env = dict(PATH=os.environ["PATH"], HOME=str(folder), NIX_USER_CONF_FILES="/dev/null", LC_ALL="C",
               NIX_CONF_DIR=str(folder), NIX_REMOTE=uri, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               NIX_CONFIG="substituters =\nbuilders =\nexperimental-features = nix-command flakes\n"
                          "allow-import-from-derivation = false\n")

    def execute(*args):
        proc = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, timeout=90)
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode()[-1400:])
        return proc.stdout, proc.stderr.decode()

    def nix(*args):
        return execute("nix", "--store", uri, "--offline", *args)

    info = json.loads(nix("store", "info", "--json")[0])
    if (info["url"] != uri or (folder / "nix/store").resolve(strict=True) != folder / "nix/store"
            or not (folder / "nix/var/nix/db/db.sqlite").is_file()):
        raise RuntimeError("refusing a non-isolated store")
    for archive in sorted((FIXTURES / "archives").glob("*.tgz")):
        virtual = Path(nix("store", "add", "--mode", "flat", archive)[0].decode().strip())
        assert virtual.parent == Path("/nix/store") and (folder / virtual.relative_to("/")).read_bytes() == archive.read_bytes()
    double = folder / "twins"
    twins(double)
    plan = invoke(binary, "npm", double)
    plan.check_returncode()
    (double / "npm.plan.json").write_bytes(plan.stdout)
    pins = json.loads((ROOT / "flake.lock").read_bytes())["nodes"]
    arguments = []
    for key in ("nixpkgs", "blood"):
        sri = pins[key]["locked"]["narHash"]
        source = execute("nix-store", "--store", uri, "--print-fixed-path", "--recursive", "sha256", sri, "source")[0]
        source = Path(source.decode().strip())
        if source.parent != Path("/nix/store") or not source.is_dir():
            raise RuntimeError(f"missing public input {key}")
        arguments.extend(["--argstr", key, source])
    all_releases = {}
    for revision in revisions:
        rev = execute("git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}")[0].decode().strip()
        checkout = folder / rev
        snapshot, _ = execute("git", "archive", "--format=tar", rev)
        with tarfile.open(fileobj=io.BytesIO(snapshot)) as tar:
            tar.extractall(checkout, filter="data")
        assert (checkout / "flake.lock").read_bytes() == (ROOT / "flake.lock").read_bytes()
        result, trace = nix("eval", "--read-only", "--no-eval-cache", "--impure", "--json",
                            "--file", ROOT / "tests/identities.nix", "--argstr", "checkout", checkout,
                            "--argstr", "twins", double, *arguments, "report")
        data = json.loads(result)
        assert data["tools"] == str((ROOT / ".clot/tools").resolve(strict=True))
        assert data["references"] == str((ROOT / ".clot/references").resolve(strict=True))
        for row in trace.splitlines():
            if "clot-package " in row:
                item = json.loads(row.split("clot-package ", 1)[1])
                key = item.pop("label")
                mode = item.pop("mode")
                assert mode in ("packages", "refreshed")
                data["trees"][key].setdefault(mode, {})[item["root"]] = item["derivation"]
        for tree in data["trees"].values():
            if tree.pop("supportsRefresh"):
                assert tree.pop("refreshed") == tree["packages"], ("refresh path changed", rev)
        assert len(data["trees"]) == 8
        assert all(len(tree["packages"]) == {"npm-twins": 5, "pnpm-peers": 6}.get(key, 4)
                   for key, tree in data["trees"].items())
        all_releases[rev] = data
    return all_releases


def summary(releases):
    first = next(iter(releases.values()))
    grouped = {}
    packages = {}
    rows = []
    for revision, data in releases.items():
        assert data["importNpmLock"] == first["importNpmLock"], ("reference changed", revision)
        for name in ("release", "validator", "importNpmLock"):
            value = data[name]
            rows.append([revision, name, "clot", value["root"], value["derivation"]])
        for label, tree in data["trees"].items():
            assert tree["packages"] == first["trees"][label]["packages"], ("package changed", revision, label)
            packages.update(tree["packages"])
            rows.append([revision, "tree", label, tree["root"], tree["derivation"]])
        validator = data["validator"]["derivation"]
        assert grouped.setdefault(validator, data["trees"]) == data["trees"], ("same validator, different results", revision)
    assert len(packages) == 12
    rows.extend(["all", "package", "shared", path, drv] for path, drv in sorted(packages.items()))
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["commit", "kind", "target", "output", "derivation"])
    writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare calculated paths of local Clot commits, with no package builds.")
    parser.add_argument("--csv", action="store_true", help="require identical packages and compare tree validators")
    parser.add_argument("binary", type=Path, help="planner for the repeated-location fixture")
    parser.add_argument("revisions", nargs="+")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="identity-") as scratch:
        result = evaluate(Path(scratch), args.binary.resolve(strict=True), args.revisions)
        if args.csv:
            summary(result)
        else:
            print(json.dumps(result, sort_keys=True))
