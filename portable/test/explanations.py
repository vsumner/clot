"""Check live explanations independently of the selector's graph walk."""
import json
import os
import subprocess

from interruption import paused
import two_apps as apps


def query(run, folder, *args, reject=None):
    p = subprocess.run([run.cli, *args], cwd=folder / "app", env=run.env, capture_output=True, timeout=60)
    if reject:
        assert p.returncode == 2 and not p.stdout and reject.encode() in p.stderr, (args, p)
        return
    assert p.returncode == 0, (args, p.stderr)
    return json.loads(p.stdout)


def check(run, live, base, paths, initial, pair):
    report = query(run, live, "diff", "main")
    assert report == query(run, base, "diff", live / "app", base / "app")
    assert report["schema"] == 1 and report["action"] == "diff"
    assert (report["before"], report["after"]) == tuple(p["app"].split("/")[-1] for p in (initial, paths))
    assert not report["added"] and not report["removed"]
    changed = {item["id"]: item for item in report["changed"]}
    assert len(changed) == len(report["changed"])
    assert set(changed) == {key for key in paths if initial[key] != paths[key]}
    assert report["reused"] == sorted(paths.keys() - changed.keys())
    for key, item in changed.items():
        assert (item["before"], item["after"]) == (initial[key], paths[key])
        assert item["archiveChanged"] == key.endswith("/get-tsconfig")
        assert item["narChanged"]
    why = query(run, live, "why", "get-tsconfig")
    assert why["schema"] == 1 and why["action"] == "why" and why["root"] == report["after"]
    matches = {item["id"]: item for item in why["matches"]}
    assert len(matches) == len(why["matches"]) == len(apps.SIDES)
    consumers = []
    for owner, version in zip(apps.SIDES, pair, strict=True):
        shell = apps.SIDES[owner][0]
        slot = owner + "/get-tsconfig"
        via = ["app", shell, owner, owner + "/tsx", slot]
        item = matches[slot]
        assert item["via"] == via and item["version"] == version and item["path"] == paths[slot]
        assert item["parents"] == [owner + "/tsx"] and item["dependencies"] == [owner + "/resolve-pkg-maps"]
        if version != apps.BASE:
            consumers.append(shell)
            assert changed[slot]["versions"] == [apps.BASE, version] and not changed[slot]["changedDependencies"]
            for parent, child in zip(via[1:-1], via[2:], strict=True):
                assert changed[parent]["changedDependencies"] == [child]
    if consumers:
        assert changed["app"]["changedDependencies"] == sorted(consumers)


def refusals(run, live, base, repo):
    nested = repo.create(base / "nested", branch="nested")
    assert run.install(nested, fast=True)["changed"]
    assert not query(run, nested, "diff", "main")["changed"]
    assert not query(run, base, "diff", "nested")["changed"]
    marker = nested / ".git"
    missing = marker.rename(nested / "absent")
    try:
        query(run, base, "diff", "nested", reject="stale Git worktree")
        marker.write_bytes((live / ".git").read_bytes())
        query(run, base, "diff", "nested", reject="stale Git worktree")
    finally:
        marker.unlink(missing_ok=True)
        missing.rename(marker)
    query(run, live, "diff", "ma", reject="expected an exact local branch")
    query(run, live, "why", "get-tsconfig-other", reject="unknown installed")
    all_items = query(run, live, "why")["matches"]
    for name in ("typescript", "esbuild", "get-tsconfig"):
        pair = query(run, live, "why", name)["matches"]
        assert {m["id"] for m in pair} == {o + "/" + name for o in apps.SIDES}
    key = "report/get-tsconfig"
    assert query(run, base, "why", live / "app", key)["matches"] == [x for x in all_items if x["id"] == key]
    link = base / "app/node_modules"
    saved = link.rename(link.with_name("saved"))
    try:
        query(run, live, "diff", "main", reject="does not hold")
        os.symlink(os.readlink(saved), link)
        query(run, live, "diff", "main", reject="not an active lease")
    finally:
        link.unlink(missing_ok=True)
        saved.rename(link)
    fence = "result = explain.diff(results[previous], results[current])"
    with paused(run, "inspect", fence, "diff", live / "app", base / "app") as reader:
        run.call(base, "install", reject="another writer", fast=True)
        saved = link.rename(link.with_name("missing"))
        try:
            out, error = reader.communicate(b"x", timeout=10)
            assert reader.returncode == 2 and not out and b"lease changed during inspection" in error
        finally:
            saved.rename(link)
    manifest = live / "report/package.json"
    raw = manifest.read_bytes()
    manifest.write_bytes(raw + b"\n")
    try:
        query(run, live, "why", "get-tsconfig", reject="no matching local admission")
        query(run, live, "diff", "main", reject="no matching local admission")
    finally:
        manifest.write_bytes(raw)
