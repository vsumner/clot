"""A nested source reference in a declaration can silently widen a downstream return type."""
from live_checks import call
from ts_cases import BAR_DECLARATION, forwarding
from ts_fixture import A, MIRROR, TOOLS, emitted, expected, invoke, unmodified, write


def reference_redirect(run, native, original):
    files, _ = forwarding(original)
    files[A] = b"import { tag } from './tag.js';\n" + original[A].replace(
        b"() =>", b"(): typeof import('../../src/lib/tag.js').tag =>").replace(b"\n};", b"\n  return tag;\n};")
    tag = "packages/package-a/src/lib/tag.ts"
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
        assert len(current["artifacts"]) == 20 and current["artifacts"] == emitted(control)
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
