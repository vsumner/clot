"""A nested source reference in a declaration can silently widen a downstream return type."""
from live_checks import call
from ts_cases import BAR_DECLARATION, forwarding
from ts_fixture import A, B, MIRROR, TOOLS, emitted, expected, invoke, unmodified, write


def missing_input(run, native, original):
    body = (b"import meta from '../../../../package.json' with { type: 'json' };\n"
            b"export function bar() { return meta.name; }\n")
    files = {**original, B: b"// @ts-ignore\n" + body}
    control = write(run.work / "native-root-read", files)
    native.install(control, files)
    native.build(control)
    assert (control / BAR_DECLARATION).read_text().startswith("export declare function bar(): string;")
    project = write(run.work / "missing-input", files)
    for directive in (b"// @ts-ignore", b"/* @ts-nocheck */", b"// @ts-expect-error"):
        (project / B).write_bytes(directive + b"\n" + body)
        call(run, "install", project, "--frozen", "--mirror", MIRROR, reject="diagnostic suppression")
        assert not (project / ".clot-ci").is_symlink()
    print("Rejected suppressed reads outside the frozen compilation inputs.")


def reference_redirect(run, native, original):
    files, _ = forwarding(original)
    files[A] = b"import { tag } from './tag.js';\n" + original[A].replace(
        b"() =>", b"(): typeof import('../../src/lib/tag.js').tag =>").replace(b"\n};", b"\n  return tag;\n};")
    tag = "packages/package-a/src/lib/tag.ts"
    files["packages/package-a/src/lib/labels.d.ts/extra.ts"] = b"export const extra = 42;\n"
    run_bar = "import {bar} from './packages/package-b/dist/index.js'; console.log(bar())"
    before = None
    for value in ("red", "tan"):
        files[tag] = f"export const tag = '{value}' as const;\n".encode()
        control = write(run.work / ("redirect-" + value), files)
        native.install(control, files)
        native.build(control)
        if before is None:
            live = write(run.work / "redirect-live", files)
            call(run, "install", live, "--live", "--mirror", MIRROR)
        else:
            (live / tag).write_bytes(files[tag])
        unmodified(live, files)
        native.build(live, force=before is None)
        call(run, "install", live, "--frozen", "--mirror", MIRROR)
        current = call(run, "proof", live, "--live", "--compare-ci")["ci"]
        assert len(current["artifacts"]) == 24 and current["artifacts"] == emitted(control)
        for folder in (control, live, live / ".clot-ci"):
            declaration = (folder / BAR_DECLARATION).read_text().splitlines()[0]
            assert declaration == f'export declare function bar(): "{value}";'
            output = invoke(folder, [TOOLS / "node", "--input-type=module", "-e", run_bar], native.env)
            assert output.splitlines() == [*expected()["logs"], value]
        if before:
            changed = {k for k, v in current["artifacts"].items()
                       if k.endswith(".d.ts") and before["artifacts"][k] != v}
            assert changed == {"packages/package-a/dist/lib/tag.d.ts", BAR_DECLARATION}
            assert before["outputs"]["compile:package-b"] != current["outputs"]["compile:package-b"]
        before = current
    print("A nested declaration edit changed B's inferred literal and runtime value with the same public entry file.")
