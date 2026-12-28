"""Offline checks against a scratch copy. Run with Blood 0.0.23 on PATH."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import subprocess
import tempfile

PORTABLE = Path(__file__).resolve().parents[1]
PAIRS = (
    ("select", "clotselect", "driver", "clotdriver", "select(input: Frozen)"),
    ("ledger", "ledger", "combine", "combine", "merge(left: str, right: str)"),
)
FIELDS = {"Invalid": "reason: str", "Frozen": "system: str manifest: str upstream: str config: str"}
FORBIDDEN = re.compile(r"\b(needs|provide|service|extern|unsafe|ffi|dbg|allow_ffi|allow_callbacks)\b"
                       r"|\bstd\s*\.\s*(sys|os|perf|rt|ffi)\b")


def require(ok, detail):
    if not ok:
        raise AssertionError(detail)


def blood(root, *args, fails=False):
    proc = subprocess.run(["blood", "--json", *args], cwd=root, capture_output=True, text=True,
                          env=dict(os.environ, BLOOD_OFFLINE="1", BLOOD_NO_VERDICT_CACHE="1"), timeout=90)
    require(proc.returncode == int(fails), (args, proc.returncode, proc.stdout, proc.stderr))
    return json.loads(proc.stdout)


def stage(root):
    binary = Path(shutil.which("blood")).resolve(strict=True)
    shutil.copytree(PORTABLE / "src", root / "src")
    shutil.copytree(PORTABLE.parent / "src/plan", root / "src/plan")
    shutil.copytree(binary.parents[1] / "pkg/yaml", root / "pkg/yaml")
    shutil.copy2(PORTABLE / "workspace.blood", root)


def boundary(root):
    data = blood(root, "map", "src", "--sig", "--deps", "--all", "--limit", "100000")
    edges = {(e["from"], e["to"]) for e in data["deps"]}
    require(not data["cycles"] and not data["skipped"], (data["cycles"], data["skipped"]))
    expected = {(f"src/{host}", f"src/{core}") for core, _, host, _, _ in PAIRS}
    expected.update({("src/select", "src/plan"), ("src/plan", "pkg/yaml"), ("src/plan", "pkg/yaml/doc")})
    require(edges == expected, edges)
    for source in (root / "src/plan").rglob("*.blood"):
        require(not FORBIDDEN.search(source.read_text()), f"possible host effect in {source}")
    changed = set()
    for core, name, _, _, operation in PAIRS:
        package = root / "src" / core
        manifest = " ".join((package / "package.blood").read_text().split())
        dep = 'Dep { name: "clotplan", caps: [] }' if core == "select" else ""
        require(manifest == f'Package {{ name: "{name}" caps: [] deps: [{dep}] }}', manifest)
        for path in package.rglob("*.blood"):
            require(not FORBIDDEN.search(path.read_text()), f"possible host effect in {path}")
        # Blood's map omits record fields and includes synthesized trait implementations.
        expected = {"pub struct Invalid", f"pub fn {operation} -> str fails {{ Invalid }}"}
        if core == "select":
            expected.add("pub struct Frozen")
            expected.add("pub fn render(snapshot: str) -> str fails { Invalid }")
            expected.add("pub fn lineage(snapshot: str) -> str fails { Invalid }")
        exports = [s for s in data["sigs"] if s["module"] == f"src/{core}" and s["kind"] != "impl"]
        changed.update((core, sig) for sig in expected ^ {s["sig"] for s in exports})
        for item in exports:
            if item["kind"] == "struct":
                key = item["name"].split(".")[-1]
                text = (root / item["file"]).read_text()
                fields = re.findall(rf"\bpub\s+struct\s+{key}\s*\{{([^{{}}]*)\}}", text)
                require(len(fields) == 1 and " ".join(fields[0].split()) == FIELDS.get(key), item)
    return changed


def controls(root):
    for core, name, _, _, _ in PAIRS:
        (root / "src" / core / "probe.blood").write_text(f"""namespace {name}
pub fn probe(path: str) -> str fails {{ std.sys.IoError, std.Malformed }} {{
    provide {{ std.sys.SystemFs }} {{ std.sys.Fs.read_text(path)? }}
}}
""")
    errors = blood(root, "--all-errors", "check", "src", fails=True)["diagnostics"]
    for core, name, host, caller, _ in PAIRS:
        require(any(f"src/{core}/probe.blood" in e and "does not declare capability `.Fs`" in e
                    for e in errors), errors)
        (root / "src" / core / "probe.blood").write_text(f"""namespace {name}
pub fn probe(read: str -> str) -> str {{ read("workspace.blood") }}
""")
        (root / "src" / host / "probe.blood").write_text(f"""namespace {caller}
priv fn injected() -> str needs {{ std.sys.Fs }} {{
    {name}.probe({{ path => std.sys.Fs.read_text(path) ?? "" }})
}}
""")
    blood(root, "check", "src")
    changed = boundary(root)
    require(changed == {(core, "pub fn probe(read: str -> str) -> str") for core, *_ in PAIRS}, changed)
    print("Both packages rejected direct Fs. Blood accepted host callbacks, the interface check caught both.")


def replay(root):
    def run(*args, fails):
        result = blood(root, "test", "--engine", "vm", *args, fails=fails)
        require(result["executed"] == 1 and result["failed"] == int(fails), result)
        observation = result["choices"][0]["observation"]
        if fails:
            require(observation["detail"].startswith("assertion_failed"), observation)
        else:
            require(result["passed"] == 1 and result["choices"][0]["replay_passed"], result)
        return observation

    source = root / "src/ledger/merge.blood"
    original = source.read_text()
    require(original.count("a.targets.reverse()") == 1, "merge control no longer bound")
    source.write_text(original.replace("a.targets.reverse()", ""))
    failure = run("src/ledger", "-k", "compatible union", "--seed", "1", fails=True)
    token = failure["reduced"]
    require(token and token != failure["original"] and failure["probes"] > 0, failure)
    require(run("--replay", token, fails=True)["detail"] == failure["detail"], failure)
    source.write_text(original)
    run("--replay", token, fails=False)
    print(f"Merge ordering fault failed, shrank and replayed. Restored code passed {token!r}.")


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("run boundary.py with Blood 0.0.23 on PATH")
    with tempfile.TemporaryDirectory(prefix="clot-boundary-") as tmp:
        root = Path(tmp)
        stage(root)
        version = blood(root, "--version")
        require(version["version"] == "0.0.23", version)
        blood(root, "load", "--stage-only", ".")
        blood(root, "check", "src")
        diff = boundary(root)
        require(not diff, diff)
        print("Blood 0.0.23 checked five dependency edges and both host-to-planner interfaces.")
        replay(root)
        controls(root)
