"""No publication or admission may start with a foreign destination."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from harness import POLICY, Run
from zones_reference import generate


def check(cli, project, roots, operations, kind):
    live = project / "node_modules"
    env = dict(os.environ, CLOT_ROOTS=str(roots), PATH="/no-nix")
    for expected in ("foreign node_modules", "no longer registered"):
        if expected.startswith("foreign"):
            live.mkdir()
        else:
            live.symlink_to("/nix/store/" + "z" * 32 + "-clot-" + kind + "-tree")
        token = live.lstat()
        for operation in operations:
            p = subprocess.run([cli, *operation], env=env, capture_output=True, timeout=40)
            assert p.returncode == 2 and not p.stdout and expected.encode() in p.stderr, (operation, p)
            assert not list(roots.iterdir()) and os.path.samestat(live.lstat(), token)
            assert not os.path.lexists(project / "clot.lock")
        if live.is_symlink():
            live.unlink()
        else:
            live.rmdir()


def preflight(command, zone_cli, fixture, work):
    run = Run(command, fixture, work)
    package = run.checkout("public")
    check(run.cli, package, run.roots, [
        ("install", package, run.mirror, POLICY, "--local"),
        ("lock", package, run.mirror, POLICY),
    ], "portable")
    home = work / "projects"
    generate(home)
    app = home / "app"
    check(zone_cli.resolve(strict=True), app, run.roots, [
        ("install", app, "--nix"), ("install", app, "--tracked"),
    ], "zones")
    print("Eight full operations refused before Nix, no registration and no admission")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 4:
        raise SystemExit("run preflight.py CLOT CLOT_ZONES FIXTURE without -O")
    with tempfile.TemporaryDirectory() as name:
        preflight(*map(Path, sys.argv[1:]), Path(name).resolve())
