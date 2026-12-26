"""Run the same frozen zone graph through explicit Nix evaluation or private verified reuse."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import effects as host
from effects import SHARE, STORE, SYSTEM, command, digest, encode, guard, nix, read, require
from npm_zone import archives, capture

USAGE = """usage: clot-zones plan PROJECT
       clot-zones install PROJECT (--nix | --tracked)
       clot-zones proof PROJECT
       clot-zones prune"""


def evaluate(request):
    with tempfile.NamedTemporaryFile() as tmp:
        tmp.write(encode(request))
        tmp.flush()
        return json.loads(command([SHARE / "select", tmp.name]))


def packet(files, plan):
    inputs = {}
    for name, raw in files.items():
        inputs[name] = dict(manifest=raw["package.json"].decode(), source=raw.get("index.js", b"").decode())
    return encode(dict(files=inputs, plan=plan.decode()))


def verify(tree, drv, plan):
    require(tree.parent == STORE and host.ROOT.fullmatch(tree.name) and tree.name.endswith("-clot-zones-tree"),
            "invalid Nix tree")
    require(read(tree / ".clot-plan.json", 4 << 20) == plan, "stale Nix graph")
    info = host.inspect_closure(tree, drv)
    graph = json.loads(plan)
    zones = {z["id"]: z for z in graph["zones"]}
    found = {}
    packages = set()
    peer_owners = {}

    def inspect(owner, path):
        if owner in found:
            require(found[owner] == path, "contradictory producer")
            return
        found[owner] = path
        zone = zones[owner]
        directory = tree if owner == graph["entry"] else path / "node_modules"
        refs = set()
        for edge in zone["imports"]:
            provider = Path(os.readlink(directory / edge["name"]))
            refs.add(str(provider))
            inspect(edge["target"], provider)
        for leaf in zone["leaves"]:
            package = os.readlink(directory / leaf["name"])
            refs.add(package)
            packages.add(package)
            dependencies = set()
            for peer in leaf.get("peers", []):
                provider = os.readlink(directory / peer["name"])
                require(os.readlink(Path(package) / "node_modules" / peer["name"]) == provider,
                        "bound peer differs from host provider")
                for instance in (package, provider):
                    require(peer_owners.setdefault(instance, owner) == owner, "peer instance shared across owners")
                dependencies.add(provider)
            require(set(info[package]["references"]) == dependencies, "unexpected leaf dependency")
        require(refs == set(info[str(path)]["references"]), "producer outputs differ")

    inspect(graph["entry"], tree)
    require(set(found) == set(zones), "incomplete zone closure")
    require(set(info) == packages | {str(p) for p in found.values()}, "unexpected zone closure")
    paths = [dict(path=p, narHash=info[p]["narHash"], references=sorted(info[p]["references"])) for p in sorted(info)]
    row = dict(system=SYSTEM, inputs_sha256=digest(plan), plan_sha256=digest(plan),
               drv=drv.name, root=tree.name, closure_sha256=digest(encode(paths)))
    return row, paths, {key: str(path) for key, path in found.items()}


def realize(state, root, plan, files, recheck):
    candidate = host.unique(state, "candidate")
    try:
        output, = json.loads(nix("build", "--no-substitute", "--json", "--file", SHARE / "tree.nix",
                                 "--argstr", "mirror", root, "--arg-from-stdin", "snapshot", "--out-link",
                                 candidate, "tree", data=packet(files, plan)))
        require(set(output["outputs"]) == {"out"}, "expected one Nix output")
        tree = Path(output["outputs"]["out"])
        require(os.readlink(candidate) == str(tree), "incorrect Nix link")
        row, _, _ = verify(tree, Path(output["drvPath"]), plan)
        host.admit(state, candidate, row, recheck)
        return row
    finally:
        candidate.unlink(missing_ok=True)


def pins(answer, paths):
    """Counterfactual per-zone pins, emitted as evidence only."""
    inputs = {o["key"]: o["digest"] for o in answer["evidence"]}
    records = {}
    for zone in answer["product"]["zones"]:
        owner = zone["id"]
        records[owner] = dict(system=SYSTEM, manifest=inputs[owner + "/package.json"],
                              upstream=inputs[owner + "/package-lock.json"],
                              source=zone["source"], output=paths[owner],
                              imports={e["name"]: paths[e["target"]] for e in zone["imports"]})
    return records


def run(args):
    if args == ["prune"]:
        return host.main(args)
    require((len(args) == 2 and args[0] in ("plan", "proof")) or
            (len(args) == 3 and args[0] == "install" and args[2] in ("--nix", "--tracked")), USAGE)
    given = Path(args[1])
    project = given.resolve(strict=True)
    require(not given.is_symlink() and project.is_dir(), "expected a direct project directory")
    root = project.parent
    with guard(project, True) as held:
        request, files = capture(project)
        answer = evaluate(request)
        product = answer["product"]
        selected = archives(root, product)
        plan = encode(product)
        require(product["entry"] == project.name and product["system"] == SYSTEM, "unexpected query result")

        def recheck():
            host.recheck_dir(given, project, held)
            require(capture(project) == (request, files) and archives(root, product) == selected,
                    "changed before publication")

        if args[0] == "plan":
            recheck()
            return encode(dict(**answer, selected=selected))
        state = host.state()
        for owner in files:
            host.project_dir(root / owner, state)
        if args[0] == "proof" or args[2] == "--tracked":
            with guard(state, False):
                prior = host.receipt_path(state, digest(plan))
                if args[0] == "proof" or prior.exists():
                    row = host.find_admission(state, product)
                    require(row["plan_sha256"] == digest(plan), "wrong admitted projection")
                    if args[0] == "proof":
                        tree = STORE / row["root"]
                        host.admitted(state, row)
                        require(host.owned(state, project / "node_modules") == tree, "live output differs")
                        actual, paths, zones = verify(tree, STORE / row["drv"], plan)
                        require(actual == row, "live closure differs")
                        recheck()
                        return encode(dict(target=row, paths=paths, pins=pins(answer, zones),
                                           observed=answer["evidence"], selected=selected))
                    old = host.owned(state, project / "node_modules")
                    changed = host.publish(state, project, row, old, recheck)
                    return encode(dict(target=row, changed=changed, route="tracked", observations=len(answer["evidence"])))
        with guard(state, True):
            old = host.owned(state, project / "node_modules")

            def before_admission():
                recheck()
                require(host.owned(state, project / "node_modules") == old, "lease changed before admission")

            row = realize(state, root, plan, files, before_admission)
            changed = host.publish(state, project, row, old, recheck)
            return encode(dict(target=row, changed=changed, route="nix", observations=len(answer["evidence"])))


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(run(sys.argv[1:]))
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print(f"clot zones: {error}", file=sys.stderr)
        sys.exit(2)
