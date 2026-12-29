"""Reject archives that expand past the portable unpack caps."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
INSPECT = ROOT / "nix/inspect-archive.cjs"
BUILD = ROOT / "nix/build.sh"
NODE = Path(os.environ.get("NODE") or shutil.which("node")).resolve()
FIXTURE = ROOT / "fixtures/archives/clot-leaf-1.0.0.tgz"


def inspect(path):
    return subprocess.run([str(NODE), INSPECT, path], capture_output=True, timeout=10)


def bomb(path, size):
    payload = b"\0" * size
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("package/package.json")
        data = b'{"name":"bomb","version":"1.0.0"}\n'
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
        info = tarfile.TarInfo("package/zeros.bin")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))


def extract(tarball, out):
    env = os.environ.copy()
    env.update({
        "out": str(out),
        "tarball": str(tarball),
        "linker": str(ROOT / "tests/archive_link_stub.cjs"),
        "inspect": str(INSPECT),
    })
    # build.sh expects $node/bin/node
    node_root = out.parent / "node-root"
    (node_root / "bin").mkdir(parents=True, exist_ok=True)
    target = node_root / "bin/node"
    if not target.exists():
        target.symlink_to(NODE)
    env["node"] = str(node_root)
    return subprocess.run(["bash", str(BUILD)], env=env, capture_output=True, timeout=30)


def main():
    for fixture in sorted((ROOT / "fixtures/archives").glob("*.tgz")):
        result = inspect(fixture)
        if result.returncode:
            raise AssertionError(("normal archive rejected", fixture.name, result.stderr))
        print("accepted", fixture.name)

    with tempfile.TemporaryDirectory(prefix="archive-caps-", dir=ROOT) as tmp:
        work = Path(tmp)
        good = work / "good"
        built = extract(FIXTURE, good)
        if built.returncode or not (good / "package.json").is_file():
            raise AssertionError(("normal archive failed to build", built.stderr[-400:], built.stdout[-200:]))
        print("normal archive extracted")

        huge = work / "bomb.tgz"
        bomb(huge, (100 << 20) + 1)
        refused = inspect(huge)
        if refused.returncode == 0 or b"archive too large" not in refused.stderr:
            raise AssertionError(("bomb accepted", refused.returncode, refused.stderr))
        print("rejected expanding archive", huge.stat().st_size, "compressed bytes")

        blocked = work / "bomb-out"
        exploded = extract(huge, blocked)
        if exploded.returncode == 0 or (blocked / "zeros.bin").exists():
            raise AssertionError(("bomb extracted", exploded.returncode, exploded.stderr[-400:]))
        print("build rejected expanding archive")

    print("archive cap checks passed")


if __name__ == "__main__":
    main()
