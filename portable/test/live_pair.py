"""Exercise both cross-checkout isolation and resolution parity on real linked worktrees."""
import os
from pathlib import Path
import shutil

from linked import Linked, git, zone_files
from live_checks import call, change
import live_native as native
from zones import sources


def publish(run, root, mode, **kwargs):
    return call(run, "install", root, mode, **kwargs)


def proof(run, root, mode, **kwargs):
    return call(run, "proof", root, mode, **kwargs)


def save(path, marker):
    stage = path.with_suffix(".next")
    native.edit(stage, marker)
    stage.replace(path)


def compare(root, mirror, expected):
    observed = native.observe(root / "app")
    assert observed == native.observe(mirror / "app") == expected
    for owner in native.CONSUMERS:
        for folder in (root, mirror):
            loader = folder / owner / "node_modules/reader/index.js"
            local = folder / "reader/index.js"
            if folder == root:
                resolved, same = loader.resolve() == local, loader.samefile(local)
            else:
                assert (resolved, same) == (loader.resolve() == local, loader.samefile(local))
                assert not local.samefile(root / "reader/index.js")
    return observed


def switch(root, template):
    for path in zone_files(template):
        shutil.copyfile(template / path, root / path)


def paired(run):
    base, mirror = run.work / "base", run.work / "other"
    store = run.work / "store"
    native.seed(base, store)
    different = dict(anchor="binding", patch=11)
    native.seed(mirror, store, **different)
    repo = Linked(base, zone_files(base))
    left, right = [repo.create(run.work / name, branch=name) for name in ("left", "right")]
    native_left = sources(left, run.work / "pnpm-left")
    native_right = sources(mirror, run.work / "pnpm-right")
    for reference in (native_left, native_right):
        native.install(reference, store)
    same = call(run, "install-many", "--live", left, right)["installs"]
    assert same[0]["target"] == same[1]["target"] and same[0]["app"] != same[1]["app"]
    assert not (left / "reader/index.js").samefile(right / "reader/index.js")
    native.edit(left / "reader/index.js", "mine")
    assert native.observe(left / "app") == native.expected("mine")
    assert native.observe(right / "app") == native.expected()
    native.edit(left / "reader/index.js", "base")
    switch(right, mirror)
    git(right, "add", "--", *zone_files(mirror))
    git(right, "commit", "-qm", "Change both providers and reverse which consumer links")
    assert git(left, "rev-parse", "HEAD") != git(right, "rev-parse", "HEAD")
    jobs = call(run, "install-many", "--live", left, right)["installs"]
    assert [j["changed"] for j in jobs] == [False, True] and jobs[0]["target"] != jobs[1]["target"]
    frozen = call(run, "install-many", "--frozen", left, right)["installs"]
    records = []
    for root, oracle, opts, job, ci in zip((left, right), (native_left, native_right), ({}, different),
                                           jobs, frozen, strict=True):
        assert compare(root, oracle, native.expected(**opts)) == native.observe(Path(ci["app"]))
        live = proof(run, root, "--live")
        immutable = proof(run, root, "--frozen")
        assert live["target"] == job["target"] and immutable["target"] == ci["target"]
        assert live["bindings"] == immutable["bindings"] and live["target"] != immutable["target"]
        shared = {k for k in live["outputs"] if live["outputs"][k] == immutable["outputs"][k]}
        assert len(live["paths"]) == 3 and len(immutable["paths"]) == 8 and shared == {"pin-lib", "pin-binding"}
        records.append(dict(live=live, frozen=immutable, git=git(root, "rev-parse", "HEAD").decode()))
    assert proof(run, left, "--live")["bindings"]["lib"]["reader"] == "reader"
    assert proof(run, right, "--live")["bindings"]["binding"]["reader"] == "reader"

    def check(targets):
        for folder, ref, options, ci, (marker, stale) in zip(
                (left, right), (native_left, native_right), ({}, different), frozen, targets, strict=True):
            compare(folder, ref, native.expected(marker, stale=stale, **options))
            assert native.observe(Path(ci["app"])) == native.expected(**options)
            assert (folder / native.LOCK).read_bytes() == (ref / native.LOCK).read_bytes()

    markers = [("base", None), ("base", None)]
    for index, (root, ref) in enumerate(((left, native_left), (right, native_right))):
        label = root.name
        link = root / "node_modules"
        previous = os.readlink(link)
        for folder in (root, ref):
            native.edit(folder / "reader/index.js", label)
        markers[index] = label, None
        check(markers)
        assert proof(run, root, "--live")["target"] == jobs[index]["target"]
        for folder in (root, ref):
            save(folder / "reader/index.js", label + "-saved")
        markers[index] = label + "-saved", label
        check(markers)
        assert os.readlink(link) == previous
        proof(run, root, "--live", reject="refresh")
        proof(run, root, "--frozen", reject="admission")
        native.install(ref, store)
        installed = publish(run, root, "--live", fast=True)
        assert installed["changed"] and installed["route"] == "tracked" and installed["target"] == jobs[index]["target"]
        assert os.readlink(link) != previous
        markers[index] = label + "-saved", None
        check(markers)
        assert not publish(run, root, "--live", fast=True)["changed"]
        current = proof(run, root, "--live")
        before = records[index]["live"]
        assert current["observed"] != before["observed"] and current | {"observed": before["observed"]} == before
        records[index]["refreshed"] = current["observed"]

    # A same-content atomic save also breaks future write propagation through the old inode.
    save(left / "reader/index.js", markers[0][0])
    proof(run, left, "--live", reject="refresh")
    assert publish(run, left, "--live", fast=True)["changed"]
    check(markers)
    assert not call(run, "prune", fast=True)["unregistered"]
    for root, record in zip((left, right), records, strict=True):
        assert proof(run, root, "--live")["target"] == record["live"]["target"]
    print("Linked worktrees, same and reversed peer contexts, independent edits, same-byte save, paired CI and refresh passed.")
    return records


def variants(run):
    records = {}
    for label, options in (("linked", dict(injected=False)), ("all-contexts", dict(dedupe=False))):
        source, store = run.work / label, run.work / "store"
        native.seed(source, store, **options)
        oracle = sources(source, run.work / (label + "-pnpm"))
        native.install(oracle, store)
        ci = publish(run, source, "--frozen")
        job = publish(run, source, "--live")
        assert compare(source, oracle, native.expected(**options)) == native.observe(Path(ci["app"]))
        for folder in (source, oracle):
            native.edit(folder / "reader/index.js", "write")
        compare(source, oracle, native.expected("write", **options))
        for folder in (source, oracle):
            save(folder / "reader/index.js", "save")
        compare(source, oracle, native.expected("save", stale="write", **options))
        result = publish(run, source, "--live", fast=True)
        assert result["changed"] == options.get("injected", True)
        native.install(oracle, store)
        compare(source, oracle, native.expected("save", **options))
        assert proof(run, source, "--live")["target"] == job["target"]
        assert native.observe(Path(ci["app"])) == native.expected(**options)
        records[label] = dict(refresh=result["changed"], live=job["target"], frozen=ci["target"])
    print("One shared reader and two injected readers match native pnpm before and after both save styles.")
    return records


def controls(run):
    source = run.work / "source"
    native.seed(source, run.work / "store")
    repo = Linked(source, zone_files(source))
    left, right = [repo.create(run.work / name) for name in ("left", "right")]
    jobs = call(run, "install-many", "--live", left, right)["installs"]
    before = proof(run, left, "--live")
    pointer = left / "node_modules"
    gen = pointer.resolve().parent
    active = os.readlink(pointer)
    checks = 0

    def refused(why):
        nonlocal checks
        for op in ("install", "proof"):
            call(run, op, left, "--live", fast=op == "install", reject=why)
            checks += 1
        assert os.readlink(pointer) == active
        assert native.observe(right / "app") == native.expected()

    for path, target, reason in (
        (left / "reader/node_modules", os.readlink(left / "reader/node_modules"), "bridge"),
        (gen / "view/.clot/binding/reader", right / "binding/node_modules/reader", "wrong workspace route"),
        (gen / "copies/ctx-binding/node_modules/provider", gen / "lease/pin-lib", "wrong workspace route"),
        (gen / "lease", os.readlink(gen / "lease"), "not an active lease"),
        (pointer, active, "selector"),
    ):
        held = run.work / "held"
        path.rename(held)
        path.symlink_to(target)
        try:
            refused(reason)
        finally:
            path.unlink()
            held.rename(path)
        assert proof(run, left, "--live") == before
    alias = gen / "copies/ctx-binding/index.js"
    held = run.work / "held"
    alias.rename(held)
    os.link(right / "reader/index.js", alias)
    try:
        refused("foreign injected")
    finally:
        alias.unlink()
        held.rename(alias)
    outsider = run.work / "alias"
    os.link(left / "reader/index.js", outsider)
    try:
        refused("alias")
    finally:
        outsider.unlink()
    with change(left / native.LOCK, b"provider: file:binding/", b"provider: file:lib/"):
        refused("wrong injected snapshot")
    assert proof(run, left, "--live") == before

    (left / "reader/node_modules").unlink()
    proof(run, left, "--live", reject="missing workspace bridge")
    assert publish(run, left, "--live", fast=True)["changed"]
    assert proof(run, left, "--live") == before
    assert os.readlink(pointer) == active and native.observe(left / "app") == native.expected()

    moved = run.work / "moved"
    git(source, "worktree", "move", left, moved)
    for op in ("install", "proof"):
        call(run, op, moved, "--live", fast=True, reject="moved")
        checks += 1
    assert not call(run, "prune", fast=True)["unregistered"]
    repo.create(left)
    native.edit(left / "reader/index.js", "new occupant")
    assert publish(run, left, "--live", fast=True)["target"] == jobs[0]["target"]
    assert native.observe(left / "app") == native.expected("new occupant")
    try:
        native.observe(moved / "app")
    except RuntimeError as error:
        assert "MODULE_NOT_FOUND" in str(error), error
    else:
        raise AssertionError("moved checkout silently borrowed the new occupant")
    assert native.observe(right / "app") == native.expected()
    relinked = call(run, "install", moved, "--live", "--relink", fast=True)
    assert relinked["target"] == jobs[0]["target"] and relinked["changed"]
    assert proof(run, moved, "--live") == before
    assert native.observe(moved / "app") == native.expected()
    assert native.observe(left / "app") == native.expected("new occupant")
    assert native.observe(right / "app") == native.expected()
    print(f"{checks} foreign, stale, aliased or moved operations refused. Path reuse cannot supply another checkout.")
    return checks


def growth(run):
    import json
    from trials import BLOCK

    root, store = run.work / "current", run.work / "store"
    native.seed(root, store)
    publish(run, root, "--live")
    old = proof(run, root, "--live")
    fresh = sources(root, run.work / "additional")
    shutil.copytree(fresh / "lib", fresh / "extra")
    for file, before, after in (
        ("pnpm-workspace.yaml", "  - lib", "  - extra\n  - lib"),
        ("extra/package.json", "@zone/lib", "@zone/extra"),
        ("app/package.json", '"@zone/lib":', '"@zone/extra": "workspace:*", "@zone/lib":'),
        ("app/index.js", 'require("@zone/lib")', 'require("@zone/extra"), require("@zone/lib")'),
    ):
        path = fresh / file
        assert before in path.read_text()
        path.write_text(path.read_text().replace(before, after))
    (fresh / native.LOCK).unlink()
    native._pnpm(fresh, store, frozen=False)
    (root / "extra/vendor").mkdir(parents=True)
    switch(root, fresh)
    native.install(fresh, store)
    result = publish(run, root, "--live")
    current = proof(run, root, "--live")
    assert result["changed"] and len(current["paths"]) == 4
    for pin in ("pin-lib", "pin-binding"):
        assert current["outputs"][pin] == old["outputs"][pin]
    assert current["outputs"]["pin-lib"] != current["outputs"]["pin-extra"]
    frozen = publish(run, root, "--frozen")
    script = 'console.log(JSON.stringify(require(".").map(item => item.reader.peer)))'
    for app in (fresh / "app", root / "app", Path(frozen["app"])):
        actual = native.ORACLE.run([*BLOCK, native.TOOLS / "node", "-e", script], app,
                                   dict(PATH=native.PATH, HOME="/dev/null"))
        assert json.loads(actual) == ["provider@1.0.0", "provider@1.0.0", "provider@1.0.1"]
    print("Adding a third consumer retained the previous providers and matched native resolution.")
    return dict(providers=actual, before=old["outputs"], after=current["outputs"])
