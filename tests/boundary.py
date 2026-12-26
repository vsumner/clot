import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from reference import ROOT

BLOOD = ROOT / ".clot/tools/bin/blood"
EDGES = {("src/plan", "pkg/yaml"), ("src/plan", "pkg/yaml/doc"), ("src/verify", "src/plan"),
         ("src/cli", "src/verify"), ("src/cli", "src/plan")}
FORBIDDEN = re.compile(r"\b(needs|provide|service|extern|unsafe|ffi|dbg|allow_ffi|allow_callbacks)\b"
                       r"|\bstd\s*\.\s*(sys|os|perf|rt|ffi)\b")


def blood(cwd, *args, reject=None):
    p = subprocess.run([BLOOD, *args], cwd=cwd, text=True, capture_output=True, timeout=90)
    if reject is None:
        if p.returncode:
            raise AssertionError((args, p.stdout, p.stderr))
    elif not p.returncode or reject not in p.stdout + p.stderr:
        raise AssertionError((args, "expected", reject, p.stdout, p.stderr))
    return p.stdout


def pure(folder):
    for source in sorted(folder.rglob("*.blood")):
        for n, line in enumerate(source.read_text().splitlines(), 1):
            if not line.lstrip().startswith("//") and FORBIDDEN.search(line):
                raise ValueError(f"{source}:{n}: planner cannot request host effects")


def graph():
    data = json.loads(blood(ROOT, "--json", "map", "src", "--sig", "--deps", "--all", "--limit", "100000"))
    edges = {(e["from"], e["to"]) for e in data["deps"]}
    exports = [s for s in data["sigs"] if s["module"] == "src/plan" and s["kind"] == "fn"]
    if edges != EDGES or data["cycles"] or data["skipped"] or not exports:
        raise AssertionError((edges, data["cycles"], data["skipped"], exports))
    if any("needs" in s["sig"] for s in exports):
        raise AssertionError(exports)
    plan = ROOT / "src/plan"
    if not re.search(r"(?m)^\s*caps:\s*\[\]\s*$", (plan / "package.blood").read_text()):
        raise AssertionError("planner must explicitly declare caps: []")
    pure(plan)
    pure(ROOT / "pkg/yaml")
    print(f"compiler map: {len(edges)} directed edges, {len(exports)} effect-free planner exports")


def effects(tmp):
    package = tmp / "plan"
    shutil.copytree(ROOT / "src/plan", package)
    shutil.copytree(ROOT / "pkg/yaml", tmp / "yaml")
    workspace = 'Workspace { toolchain: "0.0.23"\n members: ["plan", "yaml", "caller"] }\n'
    (tmp / "workspace.blood").write_text(workspace)
    caller = tmp / "caller"
    caller.mkdir()
    (caller / "package.blood").write_text('''Package {
    name: "caller"
    entry: "caller.main"
    caps: [.Fs, .Stdio, .Env]
    deps: [Dep { name: "clotplan", caps: [] }]
}''')
    (caller / "main.blood").write_text('''namespace caller
pub fn main() -> u8 {
    provide { std.sys.Host } {
        let text = clotplan.probe("workspace.blood") catch { _ => return 1 }
        std.sys.Stdio.write_out(text) catch { _ => return 2 }
        0
    }
}''')
    control = package / "effect.blood"
    control.write_text('''namespace clotplan
pub fn probe(path: str) -> str needs { std.sys.Fs } fails { std.sys.IoError, std.Malformed } {
    std.sys.Fs.read_text(path)?
}
''')
    blood(tmp, "load", "--stage-only", ".")
    blood(tmp, "check", "caller")
    if blood(tmp, "run", "caller.main") != workspace:
        raise AssertionError("passed capability control did not read its manifest")
    try:
        pure(package)
    except ValueError as error:
        if str(control) not in str(error):
            raise
    else:
        raise AssertionError("caller-supplied effect escaped the planner gate")
    control.write_text(control.read_text() + '''
pub fn direct() -> str fails { std.sys.IoError, std.Malformed } {
    provide { std.sys.SystemFs } { probe("workspace.blood")? }
}
''')
    blood(tmp, "check", "plan", reject="does not declare capability")
    print("Blood refused direct Fs provision, accepted caller-supplied Fs, planner gate rejected it")


def transitions(tmp):
    shutil.copy2(ROOT / "workspace.blood", tmp)
    for name in ["src", "pkg"]:
        shutil.copytree(ROOT / name, tmp / name)
    blood(tmp, "load", "--stage-only", ".")
    blood(tmp, "check", "src")
    source = tmp / "src/cli/install.blood"
    valid = source.read_text()
    prefix = valid[:valid.index("    let held = retain(")]
    variants = {
        "skip retain": prefix + valid[valid.index("    let ready = stage("):].replace("move held", "move built"),
        "skip stage": valid.replace("    let ready = stage(move held, session)?\n", "").replace("publish(move ready, job", "publish(move held, job"),
        "publish twice": valid.replace("    let result = publish(", "    let _ = publish(move ready, job, snapshot, session)?\n    let result = publish("),
        "drop": valid + "\npriv fn forget(move token: Permit) {}\n",
    }
    expected = {
        "skip retain": "expected `clot.Retained`, found `clot.Realized`",
        "skip stage": "expected `clot.Staged`, found `clot.Retained`",
        "publish twice": "use_after_move", "drop": "linear_not_consumed",
    }
    for name, mutant in variants.items():
        if mutant == valid:
            raise AssertionError(("control no longer bound", name))
        source.write_text(mutant)
        blood(tmp, "check", "src", reject=expected[name])
        print("compiler rejected", name, expected[name])
    source.write_text(valid)
    blood(tmp, "check", "src")


if __name__ == "__main__":
    graph()
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="boundary-") as folder:
        effects(Path(folder))
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="transitions-") as folder:
        transitions(Path(folder))
