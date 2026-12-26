"""Interrupt real publications and collect only in a validated disposable store."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from fixture import ROOT
from interruption import paused
from isolated import Scratch
from linked import Linked, zone_files
from live_checks import call
import live_model
import live_native as native
from live_pair import proof, publish, save, switch


def paths(result):
    return {p["path"] for p in result["paths"]}


def release_live(project):
    for member in (*native.CONSUMERS, "reader", "app"):
        (project / member / "node_modules").unlink()
    (project / "node_modules").unlink()


def release(project):
    release_live(project)
    (project / ".clot-ci").unlink()


def exercise(cli, work):
    store = Scratch(work)
    run = store.driver(cli)
    source, other = work / "source", work / "other"
    native.seed(source, work / "local-store")
    native.seed(other, work / "local-store", anchor="binding")
    repo = Linked(source, zone_files(source))
    a, b = [repo.create(work / name) for name in ("west", "east")]
    checkpoints = {}

    def collect(name, live, gone):
        store.collect(live, gone)
        checkpoints[name] = dict(live=len(live), released=len(gone))
        print(f"{name:>18}  {len(live)} held  {len(gone)} released", flush=True)

    def verify(root, expected, frozen):
        assert native.observe(root / "app") == expected
        assert native.observe(root / ".clot-ci/@zone/app") == frozen

    def stop(statement, *args, op="install"):
        return paused(run, op, statement, *args, module="projection.py")

    install = ["install", a, "--live"]
    fence = '(gen / "switch").replace(self.link)'
    base = native.expected()
    call(run, "install-many", "--frozen", a, b)
    with paused(run, "write", "f.write(data)", *install):
        directory, = run.roots.glob(".live-*")
        assert not os.listdir(directory) and len(list(run.roots.glob(".record-*"))) == 1
    assert call(run, "prune")["unregistered"] == [] and not list(run.roots.glob(".record-*"))
    (directory / "owner").touch()
    assert call(run, "prune")["unregistered"] == []
    with stop("self.stage(gen, row)", *install):
        assert not os.path.lexists(a / "node_modules")
        assert all((a / n / "node_modules").is_symlink() for n in ("app", "lib", "binding", "reader"))
    assert not os.path.lexists(a / "node_modules")
    call(run, "install-many", "--live", a, b)
    initial = proof(run, a, "--live")
    ci = proof(run, a, "--frozen")
    assert proof(run, b, "--live") == initial and proof(run, b, "--frozen") == ci
    old = paths(initial) | paths(ci)
    assert len(old) == 9
    collect("both", old, set())
    previous = os.readlink(a / "node_modules")
    switch(a, other)
    with stop(fence, *install):
        assert os.readlink(a / "node_modules") == previous
        call(run, *install, reject="another writer")
        call(run, "prune", reject="another writer")
        verify(a, base, base)
        verify(b, base, base)
        stage, = run.roots.glob(".live-*/.generation-*/switch")
        tree = os.readlink(stage.parent / "lease")
        store.validate()
        pending = set(store.command("nix-store", "--query", "--requisites", tree).splitlines())
    assert len(pending) == 3 and len(pending - old) == 1
    collect("before-rename", old | pending, set())
    assert call(run, "prune")["unregistered"] == [Path(tree).name]
    collect("discard-stage", old, pending - old)
    for project in (a, b):
        verify(project, base, base)

    # The editor saves identical bytes after staging. Digest-only revalidation would publish a stale inode.
    with stop("stale, added = self.inspect_view(gen, self.graph.product, False)", *install) as writer:
        save(a / "reader/index.js", "base")
        out, error = writer.communicate(b"x", timeout=30)
        assert writer.returncode == 2 and not out and b"staged workspace changed" in error, error
    assert os.readlink(a / "node_modules") == previous
    verify(a, base, base)
    with stop("retire(self.bay)", *install):
        assert os.readlink(a / "node_modules") != previous
        verify(a, base, base)
    assert not call(run, "prune")["unregistered"]
    collect("after-rename", old | pending, set())
    assert not publish(run, a, "--live", fast=True)["changed"]
    west = proof(run, a, "--live")
    assert paths(west) == pending and west["bindings"]["lib"]["reader"] == "ctx-lib"
    assert proof(run, b, "--live") == initial
    proof(run, a, "--frozen", reject="admission")
    save(a / "reader/index.js", "pending")
    previous = os.readlink(a / "node_modules")
    with stop(fence, *install) as writer:
        save(a / "reader/index.js", "west")
        out, error = writer.communicate(b"x", timeout=30)
        assert writer.returncode == 2 and not out and b"at publication, rerun install" in error, error
    assert os.readlink(a / "node_modules") != previous
    proof(run, a, "--live", reject="refresh")
    verify(a, native.expected("west", stale="pending", anchor="binding"), base)
    verify(b, base, base)
    assert publish(run, a, "--live", fast=True)["changed"]
    revised = native.expected("west", anchor="binding")
    verify(a, revised, base)
    publish(run, a, "--frozen")
    current = paths(proof(run, a, "--frozen")) | paths(proof(run, a, "--live"))
    assert len(current) == 9 and len(old & current) == 2
    collect("divergent", old | current, set())
    verify(a, revised, revised)
    verify(b, base, base)
    release(a)
    assert len(call(run, "prune")["unregistered"]) == 2
    collect("release-west", old, current - old)
    assert proof(run, b, "--live") == initial and proof(run, b, "--frozen") == ci
    verify(b, base, base)
    release(b)
    assert len(call(run, "prune")["unregistered"]) == 2
    collect("release-east", set(), old)
    assert not list(run.roots.iterdir())
    return checkpoints


def check(cli):
    model = live_model.check()
    print(json.dumps(model), flush=True)
    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as tmp:
        return dict(model=model, checkpoints=exercise(cli, Path(tmp)))
