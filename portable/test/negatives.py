"""Try stale, conflicting, missing and modified records through the public CLI."""
import copy
import json
import os
from pathlib import Path
import shutil
import sys

from harness import POLICY, experiment
from reference import sha, tarball


def encode(data):
    return (json.dumps(data, indent=2) + "\n").encode()


def tests(run, merged):
    original = json.loads(merged)
    row = next(i for i, r in enumerate(original["targets"]) if r["system"] == run.system)
    target = run.checkout("current", merged)
    lock = target / "clot.lock"
    upstream = target / "package-lock.json"
    manifest = target / "package.json"
    wrong = run.work / "wrong.lock"
    result = run.install(target)
    current = original["targets"][row]
    assert current == result["target"]
    installed = target / "node_modules"
    inode = installed.lstat().st_ino
    for key in ("manifest_sha256", "upstream_sha256", "policy_sha256", "recipe_sha256"):
        fake = copy.deepcopy(original)
        fake["shared"][key] = "f" * 64
        wrong.write_bytes(encode(fake))
        run.call("merge", wrong, wrong, reject="different inputs")
        for r in fake["targets"]:
            r["inputs_sha256"] = sha(encode(fake["shared"]))
        lock.write_bytes(encode(fake))
        run.activate(target, reject="stale")
        run.install(target, reject="stale")
    for field, error in (("drv", "nix refused"), ("root", "nix refused"),
                         ("plan_sha256", "wrong selected plan"), ("closure_sha256", "contents differ")):
        other = copy.deepcopy(original)
        item = other["targets"][row]
        item[field] = ("a" if item[field][0] != "a" else "b") + item[field][1:]
        wrong.write_bytes(encode(other))
        lock.write_bytes(merged)
        run.call("merge", lock, wrong, reject="conflicting target")
        run.call("merge", wrong, lock, reject="conflicting target")
        lock.write_bytes(wrong.read_bytes())
        run.activate(target, reject="no matching local admission")
        run.install(target, reject=error)
        assert installed.lstat().st_ino == inode
    for invalid in (merged[:-1], merged + b" ", b"{}", merged.replace(b'"schema": 2', b'"schema": 2, "schema": 2')):
        lock.write_bytes(invalid)
        run.activate(target, reject="refused")
    missing = copy.deepcopy(original)
    missing["targets"].pop(row)
    if missing["targets"]:
        lock.write_bytes(encode(missing))
        run.install(target, reject="missing target")
        run.activate(target, reject="missing target")
        run.lock(target)
        assert lock.read_bytes() == merged
    lock.write_bytes(merged)
    for path in (manifest, upstream):
        content = path.read_bytes()
        metadata = path.stat()
        changed = content.replace(b"\n", b" ", 1)
        assert changed != content and json.loads(content) == json.loads(changed)
        path.write_bytes(changed)
        os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        run.activate(target, reject="stale")
        run.install(target, reject="stale")
        run.lock(target, reject="stale")
        assert lock.read_bytes() == merged
        assert sha(run.call("select", run.system, manifest, upstream, POLICY, raw=True)) == current["plan_sha256"]
        path.write_bytes(content)
    bad = run.work / "mirror"
    bad.mkdir()
    for entry in run.mirror.glob("*.tgz"):
        shutil.copyfile(entry, bad / entry.name)
    selected = json.loads(upstream.read_bytes())["packages"]["node_modules/esbuild"]
    path = tarball(run.fixture, selected)
    item = bad / path.name
    item.unlink()
    run.call("install", target, bad, POLICY, "--locked", reject="nix refused")
    shutil.copyfile(path, item)
    data = path.read_bytes()
    item.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    run.call("install", target, bad, POLICY, "--locked", reject="nix refused")
    assert path.read_bytes() == data and installed.lstat().st_ino == inode
    assert run.proof(target)["target"] == current and lock.read_bytes() == merged
    assert not run.activate(target)["changed"]
    upstream.write_bytes(upstream.read_bytes() + b"\n")
    updated = run.lock(target, "--refresh")
    assert updated["refreshed"] and updated["target"]["plan_sha256"] == current["plan_sha256"]
    assert updated["target"]["drv"] != current["drv"] and updated["target"]["root"] != current["root"]
    single = json.loads(lock.read_bytes())
    assert single["targets"] == [updated["target"]]
    if len(original["targets"]) == 2:
        stale = copy.deepcopy(single)
        stale["targets"] = original["targets"].copy()
        stale["targets"][row] = single["targets"][0]
        wrong.write_bytes(encode(stale))
        run.call("merge", lock, wrong, reject="inconsistent target inputs")
    print("shared pins, transplanted rows, target conflicts, stale equal-size edits, missing or damaged bytes and explicit refresh passed")


if __name__ == "__main__":
    cli, fixture, pair = map(Path, sys.argv[1:])
    with experiment(cli, fixture) as r:
        tests(r, pair.read_bytes())
