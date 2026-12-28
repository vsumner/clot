import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import isolated
from reference import ROOT
from store import LocalStore


def race(store):
    project = store.root / "editing"
    isolated.stage(isolated.inputs(ROOT), project)
    name = "src/plan/plan.blood"
    file = project / name
    original = file.read_bytes()
    stamp = file.stat()
    compile_entry = isolated.compile_entry
    built = []

    def compile_then_edit(tools, folder, entry, output, env):
        assert (folder / name).read_bytes() == original
        assert (folder / "src/cli").exists() == (entry == "clot.main")
        compile_entry(tools, folder, entry, output, env)
        built.append(entry)
        if entry == "clotverify.main":
            assert original.count(b"65536") == 1
            file.write_bytes(original.replace(b"65536", b"65535"))
            os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            assert (file.stat().st_size, file.stat().st_mtime_ns) == (stamp.st_size, stamp.st_mtime_ns)

    with patch.object(isolated, "compile_entry", compile_then_edit):
        try:
            isolated.release(store, project=project)
        except RuntimeError as error:
            assert str(error) == "release inputs changed during compilation", error
        else:
            raise AssertionError("release was selected after an edit between builds")
    assert built == ["clotverify.main", "clot.main"]
    assert "CLOT_TEST_PACKAGE" not in store.env and not (store.root / "package").is_symlink()
    print("both binaries used one snapshot, refused selection after a same-size, same-mtime edit")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as tmp:
        race(LocalStore(Path(tmp)))
