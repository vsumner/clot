"""Instrument separate CLI runs so the paired trials never pay for profiling."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from time import perf_counter_ns

from harness import POLICY, Run
from zones import Experiment, sources
import zones_reference as npm


TRACE = """
import sys, time
start = int(sys.argv[1])
sys.argv = sys.argv[2:]
tool = sys.argv[0]
marks = {}
events = []
first = []
watch = {"publish", "registered_at", "frozen", "capture", "archives", "command",
         "selected", "evaluate", "admitted", "find_admission", "merge", "verify", "recheck"}
def sample(frame, kind, result):
    if kind not in ("call", "return"):
        return
    f = frame.f_code
    if f.co_filename != tool and not f.co_filename.endswith(("/effects.py", "/npm_zone.py")):
        return
    if f.co_name in ("run", "main") and not first:
        first.append((time.perf_counter_ns() - start) / 1e6)
    if f.co_name not in watch:
        return
    if kind == "call":
        marks[frame] = time.perf_counter_ns()
    elif frame in marks:
        took = time.perf_counter_ns() - marks.pop(frame)
        name = f.co_name
        if name == "command":
            args = list(map(str, frame.f_locals["args"]))
            name = args[0].split("/")[-1]
            if name == "nix":
                name += " " + args[args.index("--offline") - 1]
        events.append([name, round(took / 1e6, 3)])
import threading
threading.setprofile(sample)
sys.setprofile(sample)
namespace = {"__name__": "__main__", "__file__": tool}
with open(tool, "rb") as fh:
    exec(compile(fh.read(), tool, "exec"), namespace)
sys.setprofile(None)
threading.setprofile(None)
import json
print("PROFILE", json.dumps(dict(throughEntry=first[0], spans=events)), file=sys.stderr)
"""


def trace(run, *args):
    cmd = [sys.executable, "-ISB", "-c", TRACE]
    start = perf_counter_ns()
    p = subprocess.run([*cmd, str(start), run.cli, *args], env=run.env,
                       capture_output=True, check=True, timeout=180)
    elapsed = (perf_counter_ns() - start) / 1e6
    assert json.loads(p.stdout)["changed"]
    return dict(total=round(elapsed, 3), **json.loads(p.stderr.split(b"PROFILE ")[-1]))


def profile(root, cli, zones, fixture):
    result = {}
    run = Run(cli, fixture, root)
    source = run.checkout("base")
    local = run.checkout("other")
    admitted = run.checkout("seed")
    result["admit"] = trace(run, "install", admitted, run.mirror, POLICY, "--local")
    result["full"] = trace(run, "install", source, run.mirror, POLICY, "--local")
    result["activate"] = trace(run, "activate", local, POLICY, "--local")
    assert run.proof(source, "--local") == run.proof(local, "--local")
    nested = root / "zones"
    nested.mkdir()
    zones = Experiment(zones, nested)
    example = root / "projects"
    npm.generate(example)
    linked = sources(example, root / "sibling")
    seed = sources(example, root / "admit-zones")
    result["zoneAdmit"] = trace(zones, "install", seed / "app", "--nix")
    result["nix"] = trace(zones, "install", example / "app", "--nix")
    result["tracked"] = trace(zones, "install", linked / "app", "--tracked")
    assert zones.call(example, "proof") == zones.call(linked, "proof")
    for key in ("admit", "zoneAdmit", "nix", "full", "activate", "tracked"):
        commands = [name for name, _ in result[key]["spans"] if name.startswith("nix")]
        if key in ("activate", "tracked"):
            assert not commands
        else:
            assert commands[:1] == ["nix build"] and sorted(commands[1:3]) == ["nix path-info", "nix store"]
            assert commands[3:] == (["nix-store"] if key in ("admit", "zoneAdmit") else [])
    return result


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 4:
        raise SystemExit("run spans.py CLOT CLOT_ZONES FIXTURE without -O")
    with tempfile.TemporaryDirectory() as d:
        print(json.dumps(profile(Path(d).resolve(), *map(Path, sys.argv[1:]))))
