"""An erased signature change breaks seven readers without changing any JavaScript."""
from pathlib import Path
from tempfile import TemporaryDirectory

from fan_cases import consumers, expand
from fixture import ROOT
from isolated import Scratch
from live_checks import call, change
from ts_fixture import A, MIRROR, emitted, write


def incompatible_input(cli, native, work, original):
    readers = consumers(7)
    members = ("package-a", *readers)
    files = expand(original, len(readers))
    required = b"foo: (message: string) => void ="
    broken = dict(files)
    broken[A] = files[A].replace(b"foo =", required)
    native_root = write(work / "erased-signature", broken)
    native.install(native_root, broken)
    diagnostics = native.build(native_root, failure="TS2554")
    errors = [line for line in diagnostics.splitlines() if "error TS" in line]
    assert len(errors) == len(readers) and all("error TS2554:" in line for line in errors)
    assert {line.split("(")[0] for line in errors} == {f"packages/{m}/src/lib/bar.ts" for m in readers}
    emitted_despite_errors = emitted(native_root, members)

    with TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as temp:
        scratch = Scratch(Path(temp))
        job = scratch.driver(cli)
        job.env["NIX_CONFIG"] += ("\nkeep-going = true\nmax-jobs = 4\ncores = 1"
                                  "\nkeep-build-log = true\ncompress-build-log = false")
        project = write(job.work / "app", files)
        initial = call(job, "install", project, "--frozen", "--mirror", MIRROR)
        lease = project / ".clot-ci"
        old = lease.resolve(strict=True)
        assert old.name == initial["target"]["root"]
        good = emitted(old, members)
        javascript = {k: v for k, v in good.items() if k.endswith(".js")}
        assert len(javascript) == 16
        assert javascript == {k: v for k, v in emitted_despite_errors.items() if k.endswith(".js")}
        reader_files = {k: v for k, v in good.items() if not k.startswith("packages/package-a/")}
        assert len(reader_files) == 56 and reader_files.items() <= emitted_despite_errors.items()
        assert good["packages/package-a/dist/lib/hello-world.d.ts"] != (
            emitted_despite_errors["packages/package-a/dist/lib/hello-world.d.ts"])
        with change(project / A, b"foo =", required):
            call(job, "install", project, "--frozen", "--nix", "--mirror", MIRROR, reject="nix refused")
            call(job, "proof", project, "--frozen", fast=True, reject="admission")
            assert lease.resolve(strict=True) == old and emitted(old, members) == good
            logs = (job.work / "log/drvs").glob("*/*-clot-ts-compile-package-?.drv")
            failed = {p.name.rsplit("-", 1)[-1][0] for p in logs if b"error TS2554:" in p.read_bytes()}
            assert failed == {name[-1] for name in readers}, failed
        assert call(job, "proof", project, "--frozen")["target"] == initial["target"]
        scratch.validate()
    print("All 16 JS files and all 56 consumer outputs stayed identical. Both builds caught seven TS2554 errors.")
    print("Clot kept the previous CI tree and verified the restored source.")
