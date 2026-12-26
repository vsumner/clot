"""Compare staged and single-request builds in fresh disposable stores at one path."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from branches import branch_set, revision, sha, verify_git
from fixture import ROOT, host
from isolated import Scratch
from twin_checks import proof_of
import two_apps as apps


def produced(store):
    store.validate()
    info = json.loads(store.command("nix", "path-info", "--offline", "--all", "--json", "--json-format", "1"))
    assert all(Path(path).parent == store.path / "store" for path in info)
    return {path: row["deriver"] for path, row in info.items() if row.get("deriver")}


def trial(cli, fixture, root, data, staged):
    store = Scratch(root)
    run = store.driver(cli)
    assert not store.command("nix", "path-info", "--offline", "--all")
    size = data["size"]
    count = {2: 42, 16: 88, 100: 212}[size]
    projects, locks = branch_set(root, fixture, root, size)
    assert json.loads(json.dumps(verify_git(projects))) == data["git"]
    names = list(projects)[1:]
    targets, active, built, steps = {}, {}, {}, []
    recorded = data["clot"]["branches"]

    def apply(tag, group, new_paths, *, to_main=False):
        single = group == ["main"]
        paths = [projects[k][0] / "app" for k in group]
        args = ["install", *paths] if single else ["install-many"]
        if new_paths:
            args += ["--mirror", fixture / "mirror"]
        if not single:
            args += paths
        env = run.env if new_paths else dict(run.env, PATH="/no-nix")
        result = subprocess.run([run.cli, *args], env=env, cwd=root, capture_output=True, timeout=300)
        assert result.returncode == 0, (tag, result.stderr[-1000:])
        response = json.loads(result.stdout)
        receipts = [response] if single else response["installs"]
        for key, row in zip(group, receipts, strict=True):
            wanted = "main" if to_main and key == names[0] else key
            target = row["target"]
            assert row["route"] == ("tracked" if wanted in targets else "nix")
            assert row["changed"] == (active.get(key) != wanted) and row["observations"] == 26
            assert target["plan_sha256"] == recorded[wanted]["target"]["plan_sha256"]
            assert targets.setdefault(wanted, target) == target
            active[key] = wanted

        for name, expected in active.items():
            link = projects[name][0] / "app/node_modules"
            anchor = run.roots / targets[expected]["root"]
            assert link.is_symlink() and os.path.samestat(link.lstat(), anchor.lstat())
            assert link.resolve(strict=True) == root / "store" / anchor.name
        current = produced(store)
        assert built.items() <= current.items()
        additions = set(current) - set(built)
        log = re.findall(r"building '([^']+[.]drv)'", result.stderr.decode())
        assert len(log) == len(additions) and set(log) == {current[p] for p in additions}, (tag, len(log), len(additions))
        intermediates = [p for p in additions if p.endswith("-clot-peer-source-reader-1.0.0")]
        assert len(intermediates) == int(not built) and len(additions) - len(intermediates) == new_paths
        built.update(current)
        summary = dict(step=tag, checkouts=len(group), links=sum(r["changed"] for r in receipts),
                       admitted=sum(r["route"] == "nix" for r in receipts), builds=len(log),
                       newPaths=new_paths, total=len(built) - 1)
        steps.append(summary)
        print(tag, summary, file=sys.stderr, flush=True)

    if staged:
        apply("base", ["main"], 32)
        for n, new in ((2, 10), (16, 46), (100, 124)):
            if n <= size:
                apply("grow-" + str(n), names[:n], new)
    else:
        apply("all", names, count - 1)
        first, versions = projects[names[0]]
        apps.apply(first, locks, apps.DEFAULT)
        apply("one", names, 1, to_main=True)
        original = apps.observe(fixture, first, locks)
        assert sha(original) == data["npm"]["main"]["oracle"]
        apps.apply(first, locks, versions)
        apply("restore", names, 0)
        apply("base-last", ["main"], 0)

    assert active == {k: k for k in projects} and len(targets) == size + 1
    cases, objects, equivalent = {}, {}, {}
    for name, (project, pair) in projects.items():
        proof, paths = proof_of(run, project, dict(target=targets[name]))
        observed = apps.observe(fixture, project, locks, pair)
        assert sha(observed) == data["npm"][name]["oracle"]
        assert sha(proof["observed"]) == recorded[name]["observed"]
        assert len(paths) == 32 and built[paths["app"]] == str(root / "store" / targets[name]["drv"])
        ordinary = data["clot"]["base"] | recorded[name]["outputs"]
        assert ordinary.keys() == paths.keys()
        for label, path in paths.items():
            assert equivalent.setdefault(ordinary[label], path) == path
        for item in proof["paths"]:
            assert objects.setdefault(item["path"], item) == item
        cases[name] = dict(target=targets[name], paths=paths, oracle=sha(observed))
    assert len(objects) == len(equivalent) == count and set(objects) == set(equivalent.values())
    assert set(objects) == {p for p in built if "-clot-peer-source-" not in Path(p).name}
    for old, new in equivalent.items():
        row = data["clot"]["objects"][old]
        assert objects[new]["references"] == sorted(equivalent[p] for p in row["references"])
        if not row["references"]:
            assert objects[new]["narHash"] == row["narHash"]
    assert json.loads(json.dumps(verify_git(projects))) == data["git"]
    store.validate()
    return dict(cases=cases, objects=objects, recipes=built), steps


def check(cli, fixture, data):
    assert host() == "aarch64-darwin" and data["size"] in (2, 16, 100) and data["leases"] == data["size"] + 1
    assert str(cli) == data["cli"]
    apps.prepare(fixture)
    source = revision()
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as tmp, \
            TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as retired:
        root = Path(tmp)
        expected, first = trial(cli, fixture, root, data, True)
        root.rename(Path(retired) / "first")
        root.mkdir(mode=0o700)
        actual, second = trial(cli, fixture, root, data, False)
        assert expected == actual
    assert source == revision()
    return dict(source=source, cli=str(cli), size=data["size"], inputDigest=sha(data["git"]), staged=first, grouped=second,
                roots=len(actual["cases"]), paths=len(actual["objects"]), built=len(actual["recipes"]),
                stagedDigest=sha(expected), groupedDigest=sha(actual))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--against", type=Path, required=True)
    args = parser.parse_args()
    evidence = json.loads(args.against.read_bytes())
    print(json.dumps(check(args.cli.resolve(strict=True), args.fixture.resolve(strict=True), evidence), indent=2))
