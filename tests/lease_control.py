"""Falsify a copy of Clot that checks the live link count but forgets inode equality."""

from pathlib import Path
import tempfile

from isolated import inputs, release, stage
from reference import ROOT
from retention import interrupted
from store import LocalStore


def verify(folder):
    store = LocalStore(folder)
    source = folder / "mutant"
    stage(inputs(ROOT), source)
    file = source / "src/cli/retention.blood"
    code = file.read_text()
    check = "root.file_id() == lease.file_id()"
    assert code.count(check) == 1
    file.write_text(code.replace(check, "lease.file_id().is_some()"))
    store.binary = release(store, project=source) / "bin/clot"
    with tempfile.TemporaryDirectory(dir=store.root, prefix="swapped-") as run:
        try:
            interrupted(store, Path(run))
        except AssertionError as failure:
            result, = failure.args
            assert isinstance(result, tuple) and len(result) == 2, result
            stdout, stderr = result
            assert stdout.startswith(f"{run}/work/node_modules -> .clot/roots/") and not stderr, result
            print("the copied-link test caught publication by the mutant with another genuine lease still live")
        else:
            raise AssertionError("the swapped lease test did not discriminate the missing file identity check")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as temp:
        verify(Path(temp))
