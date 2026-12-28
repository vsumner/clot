"""Exercise real overlapping verification children, their failures and their publication fence."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from harness import POLICY, Run
from interruption import paused
from zones import Experiment, sources
import zones_reference


CLIENT = r"""
import json, os, pathlib, subprocess, sys, time
slot = pathlib.Path(os.environ["PROBE"])
real = os.environ["REAL_NIX"]
args = sys.argv[1:]
if pathlib.Path(sys.argv[0]).name == "nix-store":
    assert "--add-root" in args and os.environ["FAULT"] in ("register", "orphan")
    subprocess.run([os.environ["REAL_REGISTER"], *args], check=True)
    with open(os.environ["INPUT_FILE"], "ab") as file:
        file.write(b"\n")
    sys.exit(0)
action = args[args.index("--offline") - 1]
if action == "build":
    if os.environ["FAULT"] == "multi":
        output, = json.loads(subprocess.check_output([real, *args]))
        output["outputs"]["other"] = output["outputs"]["out"]
        print(json.dumps([output]))
        sys.exit(0)
    os.execv(real, [real, *args])
assert action in ("path-info", "store")
if action == "path-info":
    assert args[-1].endswith(".drv^*")
else:
    assert "verify" in args and "--recursive" in args
peer = "store" if action == "path-info" else "path-info"
slot.joinpath(action).write_text(str(os.getpid()))
until = time.monotonic() + 4
while not slot.joinpath(peer).exists():
    if time.monotonic() >= until:
        raise RuntimeError("missing concurrent verifier")
    time.sleep(.005)
if action == os.environ["FAIL_JOB"]:
    fault = os.environ["FAULT"]
    if fault == "exit":
        sys.exit(2)
    if fault == "timeout":
        time.sleep(15)
        sys.exit(3)
    if fault in ("wrong", "extra", "unrelated"):
        info = json.loads(subprocess.check_output([real, *args]))
        tree, = [p for p in info if p.endswith("-tree")]
        if fault == "wrong":
            info[tree]["deriver"] = "/nix/store/unknown.drv"
        else:
            info["/nix/store/unknown"] = dict(info[tree])
            if fault == "unrelated":
                info["/nix/store/unknown"]["deriver"] = "/nix/store/other.drv"
        print(json.dumps(info))
        sys.exit(0)
    if fault == "orphan":
        tree = pathlib.Path(args[-1])
        (pathlib.Path(os.environ["CLOT_ROOTS"]) / tree.name).symlink_to(tree)
    else:
        assert fault == "edit"
        with open(os.environ["INPUT_FILE"], "ab") as file:
            file.write(b"\n")
os.execv(real, [real, *args])
"""

SHORT_TIMEOUT = r"""
import os, runpy, subprocess, sys
run = subprocess.run
def limited(cmd, **kw):
    if cmd[0] == "nix" and os.environ["FAIL_JOB"] in cmd:
        kw["timeout"] = 2
    return run(cmd, **kw)
subprocess.run = limited
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def exercise(work, run, project, call):
    fake = work / "commands"
    fake.mkdir()
    client = fake / "nix"
    client.write_text("#!" + sys.executable + " -ISB\n" + CLIENT)
    client.chmod(0o700)
    os.link(client, fake / "nix-store")
    upstream = project / "package-lock.json"
    baseline = upstream.read_bytes()
    jobs = (("path-info", "exit"), ("store", "exit"), ("path-info", "timeout"), ("store", "timeout"),
            ("path-info", "wrong"), ("path-info", "extra"), ("path-info", "unrelated"),
            ("store", "edit"), ("build", "multi"), ("store", "orphan"), ("register", "register"))
    expected = {}
    for job, fault in (*jobs, ("sibling", "register")):
        if job == "sibling":
            if isinstance(run, Run):
                sibling = run.checkout("kept")
                run.local(sibling)
                proof = run.proof(sibling, "--local")
                baseline += b"\n"
                upstream.write_bytes(baseline)
            else:
                sibling = sources(project.parent, work / "kept")
                record = run.install(sibling, "--nix")
                proof = run.proof(sibling, record)
                source = project.parent / "lib/index.js"
                source.write_bytes(source.read_bytes() + b"\n")
            expected = {p.name: p.lstat().st_ino for p in run.roots.iterdir()}
            assert len(expected) == 2
        directory = work / (job + "-" + fault)
        directory.mkdir()
        env = dict(run.env, REAL_NIX=shutil.which("nix"), REAL_REGISTER=shutil.which("nix-store"),
                   PROBE=str(directory), FAIL_JOB=job,
                   FAULT=fault, INPUT_FILE=str(upstream), PATH=str(fake) + ":" + run.env["PATH"])
        prefix = [sys.executable, "-ISB", "-c", SHORT_TIMEOUT] if fault == "timeout" else []
        result = subprocess.run([*prefix, run.cli, *call], env=env, capture_output=True, timeout=35)
        assert result.returncode == 2 and not result.stdout, (fault, result)
        if fault == "multi":
            assert not list(directory.iterdir()) and b"expected one Nix output" in result.stderr
        names = () if fault == "multi" else ("path-info", "store")
        for name in names:
            pid = int((directory / name).read_text())
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            raise AssertionError(f"verifier {name} still running")
        if fault == "timeout":
            assert b"timed out" in result.stderr
        if fault == "exit":
            assert b"nix refused the operation" in result.stderr
        if fault in ("wrong", "extra"):
            assert b"derivation output mismatch" in result.stderr
        if fault == "unrelated":
            assert b"unexpected closure" in result.stderr or b"unexpected zone closure" in result.stderr
        if fault in ("edit", "register", "orphan"):
            assert b"changed" in result.stderr and upstream.read_bytes() == baseline + b"\n"
            upstream.write_bytes(baseline)
        assert not os.path.lexists(project / "node_modules")
        assert {p.name: p.lstat().st_ino for p in run.roots.iterdir()} == expected
    public = isinstance(run, Run)
    current = sibling if public else sibling / "app"
    if public:
        assert run.proof(sibling, "--local") == proof
    else:
        assert run.proof(sibling, record) == proof
    (current / "node_modules").unlink()
    key = current / "package-lock.json"
    content = key.read_bytes()
    again = ["install", current, run.mirror, POLICY, "--local"] if public else ["install", current, "--nix"]
    with paused(run, "admit", "write(directory, path, data, recheck)", *again) as proc:
        key.write_bytes(content + b"\n")
        output, error = proc.communicate(b"x", timeout=10)
        assert proc.returncode == 2 and not output and b"changed" in error
    assert not os.path.lexists(current / "node_modules")
    assert {p.name: p.lstat().st_ino for p in run.roots.iterdir()} == expected
    key.write_bytes(content)
    if public:
        run.activate(sibling, "--local")
        assert run.proof(sibling, "--local") == proof
    else:
        assert run.install(sibling, fast=True)["route"] == "tracked"
        assert run.proof(sibling, record) == proof


def check(cli, zones, fixture):
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        run = Run(cli, fixture, work)
        project = run.checkout("trial")
        exercise(work, run, project, ["install", project, run.mirror, POLICY, "--local"])
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        run = Experiment(zones, work)
        zones_reference.generate(work / "groups")
        project = work / "groups/app"
        exercise(work, run, project, ["install", project, "--nix"])
    print("26 failures left no new receipt or lease. Both prior admissions survived.")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 4:
        raise SystemExit("run admission.py CLOT ZONES FIXTURE without -O")
    check(*map(Path, sys.argv[1:]))
