import os
from pathlib import Path

from fixture import sri
from linked import Linked, git, zone_files
from live_checks import call
import live_native as native
from live_observe import observe, workers
from live_pair import save
from reference import sha
from zones import sources


def generate(folder, store, owners, tag):
    for owner in owners:
        native.archive(folder / owner, "provider", 1, entry=f'module.exports={{tag:"{tag}",visits:[]}}\n')
    (folder / native.LOCK).unlink()
    native._pnpm(folder, store, frozen=False)
    return (folder / native.LOCK).read_bytes()


def same_version(run):
    source, store = run.work / "source", run.work / "store"
    native.seed(source, store, patch=(1, 1))
    before = generate(source, store, native.CONSUMERS, "same")
    repo = Linked(source, zone_files(source))
    roots = {key: repo.create(run.work / key, branch=key) for key in "abc"}
    refs = {key: sources(source, run.work / ("native-" + key)) for key in roots}
    vendor = "binding/vendor/provider.tgz"
    original = (source / vendor).read_bytes()
    assert original == (source / "lib/vendor/provider.tgz").read_bytes()
    for path in refs.values():
        native.install(path, store)

    def batch(mode, changed, fast=False):
        rows = call(run, "install-many", mode, *roots.values(), fast=fast)["installs"]
        for key, row in zip(roots, rows, strict=True):
            assert row["changed"] == (key in changed)
            assert row["route"] == ("tracked" if fast or key not in changed else "nix")
        return {key: row["target"] for key, row in zip(roots, rows)}

    def pointers():
        return {k: tuple(os.readlink(p / name) for name in ("node_modules", ".clot-ci")) for k, p in roots.items()}

    modes = ("--live", "--frozen")
    initial = {mode: batch(mode, "abc") for mode in modes}
    assert all(t["a"] == t["b"] == t["c"] for t in initial.values())
    mid = roots["b"]
    old = {mode: call(run, "proof", mid, mode)["outputs"] for mode in modes}
    saved = pointers()
    candidate = sources(source, run.work / "alternative")
    updated = generate(candidate, store, ("binding",), "middle")
    altered = (candidate / vendor).read_bytes()
    assert altered != original
    assert updated == before.replace(sri(original, "sha512").encode(), sri(altered, "sha512").encode(), 1)
    (mid / vendor).write_bytes(altered)
    stale = sources(source, run.work / "stale")
    (stale / vendor).write_bytes(altered)
    native._refuse(lambda: native.install(stale, store), "ERR_PNPM_TARBALL_INTEGRITY")
    for mode in modes:
        for op in ("plan", "proof", "install"):
            call(run, op, mid, mode, fast=True, reject="stale local archive")
        call(run, "install-many", mode, *roots.values(), fast=True, reject="stale local archive")
    assert saved == pointers()
    native.install(candidate, store)
    refs["b"] = candidate
    (mid / native.LOCK).write_bytes(updated)
    git(mid, "commit", "-qam", "Change only the bytes and integrity of one peer")
    assert set(git(mid, "diff", "--name-only", "HEAD^", "HEAD").decode().splitlines()) == {vendor, native.LOCK}
    pin = initial["--frozen"]["b"]["root"]
    call(run, "install", mid, "--frozen", "--expect", pin, reject="differs")
    assert saved == pointers()
    changes = {}
    for mode in modes:
        targets = batch(mode, "b")
        assert targets["a"] == targets["c"] == initial[mode]["b"] != targets["b"]
        new = call(run, "proof", mid, mode)["outputs"]
        delta = {k for k, v in new.items() if v != old[mode][k]}
        assert delta == {"root", "pin-binding"} | ({"app", "ctx-binding", "binding"} if mode == "--frozen" else set())
        assert batch(mode, "", fast=True) == targets
        changes[mode[2:]] = sorted(delta)
    assert not Path(saved["b"][0]).exists()
    assert {k for k, link in pointers().items() if saved[k] != link} == {"b"}
    call(run, "install", mid, "--frozen", "--expect", pin, fast=True, reject="different frozen snapshot")
    ci = {k: p / ".clot-ci/@zone/app" for k, p in roots.items()}
    live = {k: p / "app" for k, p in roots.items()}
    control = {k: p / "app" for k, p in refs.items()}
    expected = workers(control)
    assert expected == dict(workers=3, loads=6, paths=6, sharedCacheHits=0, workerCacheHits=0)
    combined = live | {key + "-ci": path for key, path in ci.items()}
    actual = workers(combined)
    assert actual == dict(workers=6, loads=12, paths=3, sharedCacheHits=9, workerCacheHits=0)
    held = observe(ci)
    assert held["readers"] == held["providers"] == 3
    for phase in ("base", "write", "replace", "refresh"):
        if phase == "refresh":
            for path in refs.values():
                native.install(path, store)
            batch("--live", "abc", fast=True)
        elif phase != "base":
            edit = save if phase == "replace" else native.edit
            for key in roots:
                for folder in (roots[key], refs[key]):
                    edit(folder / "reader/index.js", key + "-" + phase)
        left, right = observe(live), observe(control)
        assert left["readers"] == right["readers"] == 6 and left["providers"] == 3
        for row, ref, frozen in zip(left["rows"], right["rows"], held["rows"], strict=True):
            assert row["values"] == ref["values"] and row["pins"] == frozen["pins"]
            assert row["values"]["binding"]["peer"]["tag"] == ("middle" if row["key"] == "b" else "same")
            if phase == "base":
                assert row["values"] == frozen["values"]
        assert observe(ci) == held
    print("Same-version repin changed only B. Across one Node cache, exact provider paths share mutable exports.")
    return dict(locks=[sha(before), sha(updated)], archives=[sha(original), sha(altered)], changed=changes,
                identity=dict(pnpm=expected, clot=actual))
