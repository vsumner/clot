"""Differential checks and publication failures on the pinned public workspace."""
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from live_checks import call, change
from ts_cases import BAR_DECLARATION, EXTRA, forwarding, variant
from ts_fixture import (A, B, BASE_OUTPUT, LAB, MIRROR, Native, PROBE, SRI, TOOLS, emitted, expected,
                        identity, invoke, prepare, sha, unmodified, write)
from ts_multiple import multiple_consumers
from ts_surface import missing_input, reference_redirect
from zones import Experiment


def validate_plan(run, project, files):
    plans = [call(run, "plan", project, "--" + mode, fast=True) for mode in ("live", "frozen")]
    reads = [dict(key=k, present=True, digest=sha(v)) for k, v in sorted(files.items())
             if k not in (".gitignore", "README.md")]
    for result, mode in zip(plans, ("live", "frozen"), strict=True):
        assert result["evidence"] == reads
        graph = result["product"]
        spec, = graph["solution"]
        assert spec.get("compilations", []) == ([] if mode == "live" else [
            {"consumer": "package-b", "providers": ["package-a"]}])
        assert spec["mode"] == mode and spec["files"] == [
            r for r in reads if mode == "frozen" or not r["key"].endswith(".ts")]
        assert {z["id"]: [(e["name"], e["target"]) for e in z["imports"]] for z in graph["zones"]} == {
            "root": [("typescript", "compiler")], "compiler": [], "package-a": [("typescript", "compiler")],
            "package-b": [("package-a", "package-a")]}
        assert result["selected"] == {"compiler/node_modules/typescript": SRI}
    assert plans[0]["product"]["zones"] == plans[1]["product"]["zones"]
    return plans


def input_faults(run, project, archive):
    call(run, "install", project, "--live", fast=True, reject="requires --mirror")
    damaged = run.work / "wrong-mirror"
    damaged.mkdir()
    (damaged / archive.name).write_bytes(b"invalid")
    call(run, "install", project, "--live", "--mirror", damaged, reject="archive integrity mismatch")
    assert not os.path.lexists(project / "node_modules")
    for key, old, new in (
        ("pnpm-lock.yaml", b"link:../package-a", b"link:../package-b"),
        ("pnpm-lock.yaml", b"sha512-p1", b"sha512-a1"),
        ("pnpm-lock.yaml", b"hasBin: true", b"hasBin: false"),
        ("pnpm-workspace.yaml", b"packages/*", b"*/**"),
        ("packages/package-b/package.json", b"workspace:*", b"workspace:^"),
        ("packages/package-b/tsconfig.json", b"../package-a", b"../not-sibling"),
        ("tsconfig.base.json", b"true", b"false"),
        ("tsconfig.json", b"./packages/package-b", b"./packages/package-a"),
        ("package.json", b'"name"', b'"name": "project", "name"'),
    ):
        with change(project / key, old, new):
            for mode in ("--live", "--frozen"):
                call(run, "plan", project, mode, reject="", fast=True)
    for path in ("src/unknown.mts", "src/ignored.spec.ts", "src/lib/remote.d.ts", ".npmrc"):
        extra = project / "packages/package-a" / path
        extra.write_text("unsupported")
        call(run, "plan", project, "--frozen", reject="", fast=True)
        extra.unlink()
    link = project / "packages/package-b/src/other.ts"
    link.symlink_to(project / A)
    call(run, "plan", project, "--live", reject="unsupported TypeScript", fast=True)
    link.unlink()
    link.hardlink_to(project / A)
    call(run, "plan", project, "--frozen", reject="aliased", fast=True)
    link.unlink()
    print("Rejected a wrong archive, stale inputs and non-local sources before publication.")


def compare(run, folder, **options):
    return call(run, "proof", folder, "--live", "--compare-ci", **options)


def output_faults(run, project, reference, native):
    a, b = (project / ("packages/package-" + key) for key in "ab")
    for suffix in ("js", "d.ts", "js.map", "d.ts.map"):
        file = a / ("dist/lib/hello-world." + suffix)
        data = file.read_bytes()
        file.write_bytes(data + b" ")
        compare(run, project, reject="stale generated output")
        file.write_bytes(data)
    with change(b / "dist/lib/bar.d.ts", b"bar()", b"bar(value: string)"):
        invoke(project, [TOOLS / "node", PROBE, project], native.env, failure="TS2554")
        compare(run, project, reject="stale generated output")
    for relative in ("dist/lib/hello-world.js", "dist/index.d.ts", "tsconfig.tsbuildinfo"):
        alias = run.work / "writable-copy"
        alias.hardlink_to(a / relative)
        call(run, "install", project, "--live", fast=True, reject="aliased compiler output")
        compare(run, project, reject="aliased compiler output")
        alias.unlink()
    local = a / "dist/lib"
    saved = local.rename(run.work / "saved")
    local.symlink_to(reference / "packages/package-a/dist/lib")
    compare(run, project, reject="aliased compiler output")
    local.unlink()
    saved.rename(local)
    edge = b / "node_modules/package-a"
    target = os.readlink(edge)
    edge.unlink()
    edge.symlink_to(reference / "packages/package-a")
    compare(run, project, reject="wrong workspace route")
    edge.unlink()
    edge.symlink_to(target)
    assert compare(run, project)["ci"]["artifacts"] == emitted(reference)
    print("Rejected stale JS, declarations, both maps, an incompatible consumer and writable aliases.")


def install(run, project, mode, *flags, **kwargs):
    return call(run, "install", project, mode, "--mirror", MIRROR, *flags, **kwargs)


def relative_sibling(run, native, files):
    altered = dict(files)
    altered[B] = files[B].replace(b"'package-a'", b"'../../../package-a/dist/index.js'")
    native_root = write(run.work / "relative-native", altered)
    native.install(native_root, altered)
    native.build(native_root)
    root = write(run.work / "relative-clot", altered)
    install(run, root, "--live")
    native.build(root)
    install(run, root, "--frozen")
    assert compare(run, root)["ci"]["artifacts"] == emitted(native_root)
    for folder in (native_root, root, root / ".clot-ci"):
        assert invoke(folder, [TOOLS / "node", "--input-type=module", "-e",
                               "import {bar} from './packages/package-b/dist/index.js';bar()"],
                      native.env).splitlines() == expected()["logs"]
    print("Relative sibling import also loaded in pnpm, live and immutable CI.")


def forwarding_edits(run, native, original):
    base, previous = forwarding(original)
    live = write(run.work / "forwarding", base)
    first = install(run, live, "--live")
    before = None
    for label in ("shared", "edited", "line-shift", "narrow"):
        value = "edited" if label == "line-shift" else label
        source = base[A].replace(b"return 'shared'", f"return '{value}'".encode())
        if label == "line-shift":
            source = b"\n" + source
        if value == "narrow":
            source = source.replace(b"(): string", b"(): 'narrow'")
        files = {**base, A: source}
        wanted = expected(value, broad=value != "narrow")
        probe = dict(wanted, forwarded=value, barType=wanted["fooType"])
        if before:
            (live / A).write_bytes(source)
            compare(run, live, reject="admission")
            native.probe(live / ".clot-ci", previous)
            retained = call(run, "install", live, "--live", fast=True)
            assert not retained["changed"] and retained["target"] == first["target"]
        unmodified(live, files)
        control = write(run.work / ("native-" + label), files)
        native.install(control, files)
        native.build(control)
        native.build(live, force=before is None)
        install(run, live, "--frozen")
        current = compare(run, live)["ci"]
        assert current["artifacts"] == emitted(control)
        for folder in (control, live, live / ".clot-ci"):
            native.probe(folder, probe)
        if before:
            for key in ("package-a", "package-b", "root"):
                assert before["outputs"][key] != current["outputs"][key]
            assert before["outputs"]["compiler"] == current["outputs"]["compiler"]
            delta = {k for k, v in current["artifacts"].items() if before["artifacts"][k] != v}
            assert current["outputs"]["package-b"] == current["outputs"]["root"]
            key = "compile:package-b"
            assert (before["outputs"][key] == current["outputs"][key]) == (value == "edited")
            if label == "line-shift":
                stem = "packages/package-a/dist/lib/hello-world"
                assert delta == {stem + ".js.map", stem + ".d.ts.map"}, delta
                print("Changing only emitted maps reused B's compilation and bound the new producer.")
            elif label == "edited":
                js = "packages/package-a/dist/lib/hello-world.js"
                assert delta == {js, js + ".map"}, delta
                source_map = json.loads((live / (js + ".map")).read_bytes())
                assert source_map["sourcesContent"] == [source.decode()]
                with change(live / js, b"return 'edited'", b"return 'shared'"):
                    assert emitted(live) == {**current["artifacts"], js: before["artifacts"][js]}
                    stale = native.probe(live, previous)
                    assert stale["barType"] == probe["barType"] and stale["forwarded"] != value
                    compare(run, live, reject="stale generated output " + js)
                assert compare(run, live)["ci"] == current
            else:
                assert BAR_DECLARATION in delta
                assert not any(k.startswith("packages/package-b/") and k.endswith(".js") for k in delta)
        before, previous = current, probe
    print("B returned shared, edited and narrow. Stale JS passed type checking but failed the value and byte checks.")


def report_controls():
    from ts_results import DATA, read, validate, validate_pair
    from ts_measurements import paired, warm

    def refused(data, typed):
        try:
            validate(data, 100, typed)
        except AssertionError:
            return
        raise AssertionError("inconsistent trial accepted")

    for typed, prefix, labels in ((True, "types", ("edit-099", "edit-100")),
                                  (False, "ts", ("edit-093", "edit-098"))):
        study = read(prefix, 100)
        validate(study, 100, typed)
        a, b = (study["records"][key] for key in labels)
        for field in ("changedOutputs", "hashes"):
            a[field], b[field] = b[field], a[field]
        refused(study, typed)
    for field, value in (("freshNativeMs", None), ("qualificationMs", 0.001)):
        study = read("types", 100)
        if value is None:
            del study["costs"][field]
        else:
            study["costs"][field] = value
        refused(study, True)
    mixed, typed = read("ts", 100), read("types", 100)
    validate_pair(mixed, typed)
    typed["records"]["edit-099"]["outputs"]["package-b"] = mixed["records"]["edit-099"]["outputs"]["package-b"]
    try:
        validate_pair(mixed, typed)
    except AssertionError as err:
        assert "unexpected output shared" in str(err)
    else:
        raise AssertionError("copied consumer path accepted")
    print("Rejected crossed branches, a copied consumer path, a missing phase and an impossible elapsed time.")
    for prefix, left, right, key in (("ts", "edit-003", "edit-008", "package-b"),
                                     ("ts", "edit-003", "edit-002", "compile:package-b"),
                                     ("types", "edit-099", "edit-100", "compile:package-b")):
        trial = read(prefix, 100, split=True)
        validate(trial, 100, prefix == "types")
        rows = trial["records"]
        assert rows[left]["outputs"][key] != rows[right]["outputs"][key]
        rows[left]["outputs"][key] = rows[right]["outputs"][key]
        refused(trial, prefix == "types")
    print("Rejected a crossed runtime, a missed declaration reuse and a collapsed type-sensitive compile.")
    direct, split = read("ts", 100), read("ts", 100, split=True)
    counts = validate(split, 100, False)
    for check, file, args, key, value in (
        (paired, "pairs-ts-100-5", [counts], "newB", 79),
        (warm, "replay-ts", [], "builds", 1),
    ):
        run = json.loads((DATA / "split" / (file + ".json")).read_bytes())
        check(run, direct, split, *args)
        run["samples"][-1][key] = value
        try:
            check(run, direct, split, *args)
        except AssertionError:
            continue
        raise AssertionError("false work count accepted")
    print("Rejected an extra claimed reuse and a build in a zero-build replay.")


def qualification(cli, work):
    original, archive = prepare()
    run = Experiment(cli, work)
    native = Native(work, original, archive)
    reference = write(work / "native", original)
    native.install(reference, original)
    native.build(reference)
    native.probe(reference, expected())
    baseline = emitted(reference)
    assert len(baseline) == 16 and identity(baseline) == BASE_OUTPUT
    root = write(work / "project", original)
    live, frozen = validate_plan(run, root, original)
    input_faults(run, root, archive)
    initial = install(run, root, "--live")
    assert initial["app"] == str(root)
    selector = os.readlink(root / "node_modules")
    compare(run, root, reject="admission")
    first = install(run, root, "--frozen")
    old = first["target"]["root"]
    assert first["app"] == str((root / ".clot-ci").resolve())
    compare(run, root, reject="dist")
    for folder in (root, root / "packages/package-a", root / ".clot-ci"):
        assert invoke(folder, ["node_modules/.bin/tsc", "--version"], native.env).strip() == "Version 5.8.3"
    native.build(root)
    checked = compare(run, root)
    assert checked["target"] == initial["target"] and checked["ci"]["target"] == first["target"]
    assert checked["ci"]["artifacts"] == baseline
    for folder in (root, root / ".clot-ci"):
        native.probe(folder, expected())
        assert emitted(folder) == baseline
    replay = call(run, "install", root, "--frozen", "--nix", "--mirror", MIRROR, "--expect", old)
    assert replay["target"] == first["target"] and not replay["changed"]
    output_faults(run, root, reference, native)

    with change(root / A, b"() =>", b"(value: string) =>"):
        broken = {**original, A: (root / A).read_bytes()}
        other = write(work / "native-fail", broken)
        native.install(other, broken)
        native.build(other, failure="TS2554")
        install(run, root, "--frozen", reject="nix refused")
        assert (root / ".clot-ci").resolve().name == old
        assert emitted(root / ".clot-ci") == baseline
    assert compare(run, root) == checked
    print("The broken public signature failed both builds. The previous frozen lease remained loadable.")

    name, _, files, want = variant(original, 5)
    for k, data in files.items():
        if original.get(k) != data:
            (root / k).write_bytes(data)
    edited_live, edited_frozen = validate_plan(run, root, files)
    assert edited_live["product"] == live["product"] and edited_frozen["product"] != frozen["product"]
    assert not call(run, "install", root, "--live", fast=True)["changed"]
    assert os.readlink(root / "node_modules") == selector
    compare(run, root, reject="admission")
    install(run, root, "--frozen", "--expect", old, reject="selected derivation differs")
    assert emitted(root / ".clot-ci") == baseline
    other = write(work / name, files)
    native.install(other, files)
    native.build(other)
    native.build(root, force=False)
    new = install(run, root, "--frozen")
    assert new["target"]["root"] != old
    assert compare(run, root)["ci"]["artifacts"] == emitted(other)
    for folder in (other, root, root / ".clot-ci"):
        native.probe(folder, want)
    for k in (A, B):
        (root / k).write_bytes(original[k])
    (root / EXTRA).unlink()
    unmodified(root, original)
    restored = call(run, "install", root, "--frozen", "--expect", old, fast=True)
    assert restored["target"] == first["target"] and restored["changed"]
    native.build(root)
    assert len(emitted(root)) == 20
    compare(run, root, reject="unexpected generated output")
    for k in ("package-a", "package-b"):
        shutil.rmtree(root / "packages" / k / "dist")
    native.build(root)
    assert compare(run, root) == checked
    print("Nested source addition matched. Removing it left four stale outputs that comparison caught.")
    relative_sibling(run, native, original)
    forwarding_edits(run, native, original)
    reference_redirect(run, native, original)
    missing_input(run, native, original)
    multiple_consumers(run, native, original, checked["ci"]["outputs"])
    from fan_failure import incompatible_input
    incompatible_input(cli, native, work, original)
    print(f"PASS  pnpm {native.pnpm}, Node {native.node}, TypeScript 5.8.3, 16 baseline outputs {BASE_OUTPUT}")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("use ./check --ts")
    report_controls()
    with TemporaryDirectory(dir=LAB) as temp:
        qualification(Path(sys.argv[1]), Path(temp).resolve())
