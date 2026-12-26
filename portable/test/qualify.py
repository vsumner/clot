"""Compare actual npm and Clot results, then test exact native lock additions."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from fixture import FILES, HERE, host, expected
from harness import POLICY, experiment
from reference import observe, reference, sha


def direct(run, plan, row):
    packet = {k: (run.fixture / name).read_bytes().decode() for k, name in zip(("manifest", "upstream"), FILES)}
    packet.update(policy=POLICY.read_bytes().decode(), plan=plan.decode())
    args = ["nix", "--extra-experimental-features", "nix-command", "--option", "allow-import-from-derivation",
            "false", "--option", "substituters", "", "--option", "builders", "", "build", "--offline",
            "--no-substitute", "--no-link", "--json", "--file", HERE / "default.nix", "--argstr", "mirror",
            run.mirror, "--arg-from-stdin", "snapshot", "tree"]
    result = json.loads(subprocess.check_output(args, input=json.dumps(packet).encode(), timeout=180))
    assert result == [dict(drvPath="/nix/store/" + row["drv"], outputs=dict(out="/nix/store/" + row["root"]))]


def qualify(run, pair=None):
    oracle = reference(run.fixture, run.work)
    assert set(oracle["packages"]) == expected(host())
    first = run.checkout("first")
    plan = run.call("select", host(), first / "package.json", first / "package-lock.json", POLICY, raw=True)
    assert set(json.loads(plan)["layout"]) == {"node_modules/" + k for k in expected(host())}
    assert not (first / "node_modules").exists()
    row = run.lock(first)["target"]
    assert row["plan_sha256"] == sha(plan)
    direct(run, plan, row)
    assert not (first / "node_modules").exists()
    local = first / "clot.lock"
    initial = local.read_bytes()
    assert not run.lock(first)["changed"]
    assert local.read_bytes() == initial
    if pair:
        partner = run.work / "other.lock"
        partner.write_bytes(pair)
        other = run.checkout("foreign", pair)
        run.activate(other, reject="missing target")
        run.install(other, reject="missing target")
        assert not os.path.lexists(other / "node_modules")
        merged = run.call("merge", local, partner, raw=True)
        assert merged == run.call("merge", partner, local, raw=True)
        assert run.lock(other)["changed"] and (other / "clot.lock").read_bytes() == merged
        local.write_bytes(merged)
        assert not run.lock(first)["changed"] and local.read_bytes() == merged
        assert run.call("merge", local, partner, raw=True) == merged
    frozen = local.read_bytes()
    second = run.checkout("second", frozen)
    assert run.install(first) == dict(action="install", target=row, changed=True)
    assert run.activate(second) == dict(action="activate", target=row, changed=True)
    proofs = []
    anchor = run.roots / row["root"]
    assert anchor.lstat().st_nlink == 3
    for p in (first, second):
        lease = p / "node_modules"
        assert os.path.samestat(lease.lstat(), anchor.lstat())
        assert observe(run.fixture, run.work, p) == oracle
        proof = run.proof(p)
        assert proof["target"] == row and len(proof["closure"]) == len(oracle["packages"]) + 1
        proofs.append(proof)
        assert not run.activate(p)["changed"]
        assert os.path.samestat(lease.lstat(), anchor.lstat())
        assert (p / "clot.lock").read_bytes() == frozen
    assert proofs[0] == proofs[1]
    assert run.call("prune") == dict(unregistered=[])
    return dict(system=host(), selector=sha(plan), local=initial.decode(), lock=frozen.decode(),
                proof=proofs[0], npm=oracle, linkCount=anchor.lstat().st_nlink)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--other", type=Path)
    args = parser.parse_args()
    with experiment(args.cli, args.fixture) as run:
        result = qualify(run, args.other.read_bytes() if args.other else None)
        print(json.dumps(result, indent=2))
