"""Realize a frozen Blood product, retain its verified closure and publish one lease."""
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from pnpm_workspace import FILE, MODES, check_workspace
from inputs import ENGINE, LOCKS, SHARE, SYSTEM, archives, capture, check_bindings, digest, prior, read, require

STORE = Path(ENGINE.get("store", "/nix/store"))
STATE = Path(ENGINE.get("state", "/nix/var/nix"))
ROOT = re.compile(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-clot-(?:portable|zones)-tree")
NIX = ["nix", "--extra-experimental-features", "nix-command", "--option", "allow-import-from-derivation",
       "false", "--option", "substituters", "", "--option", "builders", ""]
USAGE = """usage: clot plan [PROJECT] [--from npm|pnpm|bun]
       clot plan WORKSPACE (--live | --frozen)
       clot install WORKSPACE --frozen [--nix] [--mirror DIR] [--expect ROOT]
       clot install WORKSPACE --live [--nix] [--mirror DIR] [--relink]
       clot proof WORKSPACE (--live [--compare-ci] | --frozen)
       clot install-many (--live | --frozen) [--nix] [--mirror DIR] WORKSPACE WORKSPACE...
       clot install [PROJECT] [--from npm|pnpm|bun] [--nix | --tracked] [--mirror DIR]
       clot install-many [--nix | --tracked] [--mirror DIR] PROJECT PROJECT...
       clot activate-many --tracked [--from npm|pnpm|bun] PROJECT PROJECT...
       clot proof [PROJECT] [--from npm|pnpm|bun]
       clot why [NAME] | clot why PROJECT NAME
       clot diff BRANCH | clot diff PROJECT BASE_PROJECT
       clot select SYSTEM MANIFEST LOCK POLICY
       clot merge LEFT RIGHT
       clot lock PROJECT MIRROR POLICY [--refresh]
       clot install PROJECT MIRROR POLICY (--local | --locked)
       clot activate PROJECT POLICY [--local]
       clot activate-many POLICY PROJECT PROJECT... [--local]
       clot proof PROJECT POLICY [--local]
       clot prune
Set CLOT_ROOTS to a private absolute directory outside the project for all local operations."""


def encode(obj):
    return (json.dumps(obj, indent=2) + "\n").encode()


def command(args, data=None, *, quiet=False, env=None, pass_fds=()):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, timeout=240, env=env,
                            stderr=subprocess.PIPE if quiet else None, pass_fds=pass_fds)
    require(result.returncode == 0, f"{Path(args[0]).name} refused the operation")
    return result.stdout


def frozen(project, policy):
    return dict(manifest=read(project / "package.json", 65536),
                upstream=read(project / "package-lock.json", 1048576),
                policy=read(policy))


def shared(inputs):
    return dict(adapter="npm-v3-flat", manifest_sha256=digest(inputs["manifest"]),
                upstream_sha256=digest(inputs["upstream"]), policy_sha256=digest(inputs["policy"]),
                recipe_sha256=ENGINE["recipe"])


def merge(left, right):
    import tempfile

    with tempfile.TemporaryDirectory() as name:
        files = [Path(name) / s for s in ("left", "right")]
        files[0].write_bytes(left)
        files[1].write_bytes(right)
        merged = command([SHARE / "combine", "merge", *files])
    data = json.loads(merged)
    key = digest(encode(data["shared"]))
    require(all(row["inputs_sha256"] == key for row in data["targets"]), "row belongs to different inputs")
    return merged


def check_import_names(product):
    for zone in product["zones"]:
        for archive in zone["packages"]["archives"]:
            require(archive["name"] not in ENGINE["builtins"], "dependency shadows a Node builtin")


def checked_selection(plan):
    check_import_names(json.loads(plan))
    return plan


def selected(inputs, system=SYSTEM):
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        files = [Path(d) / key for key in inputs]
        for path, data in zip(files, inputs.values(), strict=True):
            path.write_bytes(data)
        return checked_selection(command([SHARE / "select", "select", system, *files]))


def validate(snapshot, current):
    require(snapshot is not None, "missing clot.lock")
    data = json.loads(merge(snapshot, snapshot))
    require(data["shared"] == current, "stale source, policy or recipe, use lock --refresh")
    return data


def target(data):
    for record in data["targets"]:
        if record["system"] == SYSTEM:
            return record
    raise ValueError(f"missing target {SYSTEM}, run lock on this host")


def nix(*args, data=None, quiet=False, pass_fds=()):
    return command([*NIX, args[0], "--offline", *args[1:]], data, quiet=quiet, pass_fds=pass_fds)


def inspect_outputs(outputs):
    from concurrent.futures import ThreadPoolExecutor

    missing = "Nix derivation was collected, run a full install to restore proof metadata"
    for tree, drv in outputs.items():
        require(tree.parent == STORE and ROOT.fullmatch(tree.name), "invalid Nix result")
        require(drv.parent == STORE and drv.suffix == ".drv" and ROOT.fullmatch(drv.stem), "invalid Nix derivation")
        require(drv.is_file(), missing)
    with ThreadPoolExecutor(max_workers=1) as worker:
        integrity = worker.submit(nix, "store", "verify", "--recursive", *outputs, quiet=True)
        wanted = {str(tree): str(drv) for tree, drv in outputs.items()}
        drvs = set(wanted.values())
        info = json.loads(nix("path-info", "--recursive", "--json", "--json-format", "1",
                              *(drv + "^*" for drv in sorted(drvs))))
        require(isinstance(info, dict) and all(isinstance(item, dict) for item in info.values()),
                "invalid Nix path information")
        produced = {path: item["deriver"] for path, item in info.items() if item.get("deriver") in drvs}
        require(produced == wanted, "derivation output mismatch")
        integrity.result()
    require(all(drv.is_file() for drv in outputs.values()), missing)
    return info


def directory_entries(directory):
    if not os.path.lexists(directory):
        return set()
    require(directory.is_dir() and not directory.is_symlink(), "invalid module directory")
    return {entry.name for entry in directory.iterdir()}


def check_layout(directory, packages, bins=(), entry=False, *, flat_root=False):
    wanted = set()
    scopes = {}
    for name in packages:
        head, slash, tail = name.partition("/")
        wanted.add(head)
        if slash:
            scopes.setdefault(head, set()).add(tail)
    if entry:
        wanted.add(".clot-plan.json")
    # The flat tree builder always creates .bin. Zone outputs create it on the first command.
    if bins or flat_root:
        wanted.add(".bin")
        require(directory_entries(directory / ".bin") == set(bins), "unexpected executable layout")
    require(directory_entries(directory) == wanted, "unexpected module layout")
    for scope, names in scopes.items():
        require(directory_entries(directory / scope) == names, "unexpected scoped module layout")


def zone_paths(tree, graph, info):
    owners = {z["id"]: z for z in graph["zones"]}
    independent = sum(z["packages"]["adapter"] == "npm-v3-flat" for z in owners.values()) > 1
    live = "workspace" in graph and graph["workspace"][0]["mode"] == "live"
    pins = {z["id"] for z in owners.values() if z["packages"]["adapter"] == FILE}
    paths, bound, locations = {}, {}, {}
    packages = set()

    def link(directory, name):
        target = os.readlink(directory / name)
        require(target in info and Path(target).parent == STORE, "link outside verified closure")
        return target

    def visit(owner, path):
        if owner in paths:
            require(paths[owner] == path, "contradictory producer")
            return
        paths[owner] = path
        zone = owners[owner]
        directory = tree if owner == graph["entry"] else Path(path) / "node_modules"
        if owner in pins:
            source, = zone["packages"]["archives"]
            label = "clot-" + owner + "-" + source["name"] + "-" + source["version"]
            package = json.loads(read(Path(path) / "package.json", 65536))
            require(Path(path).name.partition("-")[2] == label and not info[path]["references"]
                    and all(package[k] == source[k] for k in ("name", "version")), "wrong workspace provider")
            check_layout(directory, [])
            return
        if live:
            check_layout(directory, pins, entry=True)
            for pin in pins:
                visit(pin, link(directory, pin))
            require(set(info[path]["references"]) == {paths[pin] for pin in pins}, "unexpected live backing")
            return
        if owner != graph["entry"]:
            main = "app.js" if zone["packages"]["adapter"] == "npm-v3-flat" else "index.js"
            require(digest(read(Path(path) / "package.json", 65536)) == zone["manifest"],
                    "producer manifest differs from plan")
            require(digest(read(Path(path) / main, 65536)) == zone["source"],
                    "producer source differs from plan")
            require(Path(path).name.partition("-")[2] == "clot-zone-" + owner, "producer root belongs to another zone")
        refs = set()
        names = [edge["name"] for edge in zone["imports"]]
        bins = []
        for edge in zone["imports"]:
            target = link(directory, edge["name"])
            refs.add(target)
            visit(edge["target"], target)

        plan = zone["packages"]
        archives = {a["integrity"]: a for a in plan["archives"]}
        slots = {i["id"]: i for i in plan["instances"]}
        objects = {}

        def instance(key, parent):
            slot = slots[key]
            source = archives[slot["archive"]]
            target = link(parent, source["name"])
            if key in objects:
                require(target == objects[key], "bound peer differs from host provider")
                return target
            if independent and plan["adapter"] == "npm-v3-flat":
                label = digest(json.dumps([key, slot["archive"]], separators=(",", ":")).encode())
                require(Path(target).name.partition("-")[2] == f"clot-slot-{owner}-{label}", "package belongs to another slot")
            manifest = json.loads(read(Path(target) / "package.json", 1048576))
            require(all(manifest[k] == source[k] for k in ("name", "version")), "package identity differs from plan")
            objects[key] = target
            children = Path(target) / "node_modules"
            deps = {instance(child, children) for child in slot["links"]}
            check_layout(children, (archives[slots[c]["archive"]]["name"] for c in slot["links"]))
            require(set(info[target]["references"]) == deps, "wrong instance references")
            if slot.get("peers"):
                for item in {target, *deps}:
                    require(bound.setdefault(item, owner) == owner, "peer instance shared across owners")
            return target

        for key in plan["layout"]:
            target = instance(key, directory)
            refs.add(target)
            names.append(archives[slots[key]["archive"]]["name"])
            for executable in slots[key]["bins"]:
                bins.append(executable["name"])
                require((directory / ".bin" / executable["name"]).resolve(strict=True)
                        == Path(target) / executable["path"], "wrong executable")
        entry = owner == graph["entry"]
        check_layout(directory, names, bins, entry, flat_root=entry and plan["adapter"] == "npm-v3-flat")
        require(objects.keys() == slots.keys(), "unreachable package")
        require(len(set(objects.values())) == len(objects) and not packages.intersection(objects.values()),
                "unexpected module sharing")
        for key, target in objects.items():
            locations[owner + "/" + key.removeprefix("node_modules/")] = target
        packages.update(objects.values())
        require(refs == set(info[path]["references"]), "producer outputs differ")

    visit(graph["entry"], str(tree))
    expected = pins | {graph["entry"]} if live else owners.keys()
    require(paths.keys() == expected, "incomplete zone closure")
    require(set(info) == packages | set(paths.values()), "unexpected closure")
    return paths | locations


def closure(tree, graph, info):
    if "solution" in graph:
        from typescript import verified_paths
        paths = verified_paths(tree, graph, info)
    else:
        paths = zone_paths(tree, graph, info)
    records = [dict(path=p, narHash=info[p]["narHash"], references=sorted(info[p]["references"]))
               for p in sorted(info)]
    return records, paths


def verify(current, drv, tree, plan, info=None):
    require(tree.parent == STORE and ROOT.fullmatch(tree.name), "invalid Nix result")
    require(read(tree / ".clot-plan.json", 4 << 20) == plan, "installed plan differs from selection")
    if info is None:
        info = inspect_outputs({tree: drv})
    paths, owners = closure(tree, json.loads(plan), info)
    row = dict(system=SYSTEM, inputs_sha256=digest(encode(current)), plan_sha256=digest(plan),
               drv=drv.name, root=tree.name, closure_sha256=digest(encode(paths)))
    return row, paths, owners


def registered_at(anchor, tree):
    # Nix 2.36 indexes an indirect GC root by the SHA-1 of its absolute pathname.
    raw = hashlib.sha1(os.fsencode(anchor), usedforsecurity=False).digest()
    n = int.from_bytes(raw, "little")
    key = "".join("0123456789abcdfghijklmnpqrsvwxyz"[n >> k & 31] for k in range(155, -1, -5))
    auto = STATE / "gcroots/auto" / key
    return (tree.is_dir() and anchor.is_symlink() and os.readlink(anchor) == str(tree)
            and auto.is_symlink() and os.readlink(auto) == str(anchor))


def registered(anchor, tree):
    require(registered_at(anchor, tree), "Nix root no longer registered")


def retain(anchor, tree, writer):
    if os.path.lexists(anchor):
        require(anchor.is_symlink() and os.readlink(anchor) == str(tree), "unexpected anchor")
        require(anchor.lstat().st_nlink == 1, "cannot repair a leased anchor")
        anchor.unlink()
    command(["nix-store", "--option", "substituters", "", "--realise", tree, "--add-root", anchor],
            pass_fds=(writer,))
    registered(anchor, tree)


@contextmanager
def guard(folder, exclusive):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH))
        except BlockingIOError:
            raise ValueError("another writer is active") from None
        yield fd
    finally:
        os.close(fd)


def state():
    name = os.environ.get("CLOT_ROOTS", "")
    directory = Path(name).resolve(strict=True)
    info = directory.stat()
    require(name == str(directory) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
            "CLOT_ROOTS must be an absolute, owner-only directory with mode 0700")
    return directory


def unique(directory, role):
    return directory / ("." + role + "-" + os.urandom(12).hex())


def write(directory, destination, data, recheck=None):
    if prior(destination) == data:
        if recheck:
            recheck()
        return
    tmp = unique(directory, "record")
    try:
        with tmp.open("xb") as f:
            f.write(data)
        if recheck:
            recheck()
        tmp.replace(destination)
    finally:
        tmp.unlink(missing_ok=True)


def receipt_path(directory, binding):
    key = digest(encode([str(SHARE.parent.parent), SYSTEM, binding]))
    return directory / f".admission-{key}.json"


def receipt(directory, row):
    payload = dict(engine=str(SHARE.parent.parent), target=row)
    data = encode(dict(payload=payload, sha256=digest(encode(payload))))
    return receipt_path(directory, row["inputs_sha256"]), data


def find_admission(directory, key, *, missing_ok=False):
    data = prior(receipt_path(directory, key))
    if missing_ok and data is None:
        return None
    require(data is not None, "no matching local admission")
    row = json.loads(data)["payload"]["target"]
    require(row.keys() == {"system", "inputs_sha256", "plan_sha256", "drv", "root", "closure_sha256"}
            and row["system"] == SYSTEM and row["inputs_sha256"] == key
            and all(re.fullmatch("[0-9a-f]{64}", row[field]) for field in ("plan_sha256", "closure_sha256"))
            and data == receipt(directory, row)[1],
            "invalid local admission")
    require(ROOT.fullmatch(row["root"]) and row["drv"].endswith(".drv") and ROOT.fullmatch(row["drv"][:-4]),
            "invalid admitted store paths")
    return row


def admitted(directory, row):
    tree = STORE / row["root"]
    path, data = receipt(directory, row)
    require(prior(path) == data, "no matching local admission")
    anchor = directory / row["root"]
    registered(anchor, tree)
    require(digest(read(tree / ".clot-plan.json", 4 << 20)) == row["plan_sha256"], "stored plan changed")
    return anchor


def owned(directory, link):
    if not os.path.lexists(link):
        return None
    require(link.is_symlink(), f"refusing to replace foreign {link.name}")
    tree = Path(os.readlink(link))
    require(tree.parent == STORE and ROOT.fullmatch(tree.name), f"foreign {link.name} target")
    anchor = directory / tree.name
    registered(anchor, tree)
    require(os.path.samestat(link.lstat(), anchor.lstat()), f"{link.name} is a copy, not an active lease")
    return tree


def publish(directory, link, row, old, recheck):
    anchor = admitted(directory, row)
    tree = STORE / row["root"]
    if old == tree:
        recheck()
        require(owned(directory, link) == old, "lease changed")
        return False
    staged = unique(directory, "stage")
    try:
        os.link(anchor, staged, follow_symlinks=False)
        require(owned(directory, staged) == tree and owned(directory, link) == old, "lease changed")
        recheck()
        require(owned(directory, link) == old, "lease changed")
        require(owned(directory, staged) == tree, "staged lease changed")
        staged.replace(link)
        require(owned(directory, link) == tree, "published lease changed")
    finally:
        staged.unlink(missing_ok=True)
    return True


def admit(directory, candidate, row, recheck, writer):
    tree = STORE / row["root"]
    registered(candidate, tree)
    recheck()
    anchor = directory / tree.name
    previous = registered_at(anchor, tree)
    try:
        if not previous:
            retain(anchor, tree, writer)
        path, data = receipt(directory, row)
        write(directory, path, data, recheck)
    except Exception:
        if not previous and registered_at(anchor, tree) and anchor.lstat().st_nlink == 1:
            anchor.unlink()
        raise


def realize(directory, inputs, mirror, expected, recheck, writer):
    packet = {key: value.decode() for key, value in inputs.items()}
    return build(directory, shared(inputs), selected(inputs), mirror, packet, expected, recheck, writer)


def build(directory, current, plan, mirror, packet, expected, recheck, writer):
    if expected:
        require(digest(plan) == expected["plan_sha256"], "wrong selected plan")
    packet["plan"] = plan.decode()
    args = ["build", "--no-substitute", "--json", "--file", SHARE / "tree.nix",
            "--argstr", "mirror", mirror.resolve(strict=True), "--arg-from-stdin", "snapshot"]
    if expected:
        args += ["--argstr", "expected", STORE / expected["root"], "--argstr", "expectedDrv", STORE / expected["drv"]]
    candidate = unique(directory, "candidate")
    try:
        built, = json.loads(nix(*args, "--out-link", candidate, "tree", data=encode(packet), pass_fds=(writer,)))
        require(set(built["outputs"]) == {"out"}, "expected one Nix output")
        tree = Path(built["outputs"]["out"])
        require(os.readlink(candidate) == str(tree), "inconsistent Nix build result")
        row, _, _ = verify(current, Path(built["drvPath"]), tree, plan)
        require(expected is None or row == expected, "realized contents differ from lock")
        admit(directory, candidate, row, recheck, writer)
        return row
    finally:
        candidate.unlink(missing_ok=True)


def check_live(directory, link, current, plan, row, recheck):
    admitted(directory, row)
    tree = STORE / row["root"]
    require(owned(directory, link) == tree, "project does not hold the locked tree")
    actual, paths, owners = verify(current, STORE / row["drv"], tree, plan)
    require(actual == row, "live contents differ from lock")
    recheck()
    admitted(directory, row)
    require(owned(directory, link) == tree, "lease changed during proof")
    return paths, owners


def prune(directory):
    from projection import prune_views

    prune_views(directory)
    for entry in sorted(directory.iterdir()):
        if re.fullmatch(r"\.(stage-[0-9a-f]{24}|candidate-[0-9a-f]{24}(-[1-9][0-9]?)?)", entry.name) and entry.is_symlink():
            dest = Path(os.readlink(entry))
            if dest.parent == STORE and ROOT.fullmatch(dest.name):
                entry.unlink()
        if re.fullmatch(r"\.record-[0-9a-f]{24}", entry.name) and stat.S_ISREG(entry.lstat().st_mode):
            entry.unlink()
    # An interruption may leave an unused anchor, never a receipt pointing at a removed one.
    retiring = {anchor.name for anchor in directory.iterdir()
                if ROOT.fullmatch(anchor.name) and anchor.is_symlink() and anchor.lstat().st_nlink == 1
                and os.readlink(anchor) == str(STORE / anchor.name)}
    for file in directory.iterdir():
        if not re.fullmatch(r"\.admission-[0-9a-f]{64}\.json", file.name) or not stat.S_ISREG(file.lstat().st_mode):
            continue
        try:
            name = json.loads(read(file))["payload"]["target"]["root"]
            if ROOT.fullmatch(name) and (name in retiring or not os.path.lexists(directory / name)):
                file.unlink()
        except (ValueError, TypeError, KeyError):
            continue
    for name in retiring:
        (directory / name).unlink()
    return dict(unregistered=sorted(retiring))


def project_dir(given, directory):
    name = Path(given)
    project = name.resolve(strict=True)
    require(not name.is_symlink() and project.is_dir(), "expected a direct project directory")
    require(not project.is_relative_to(directory) and not directory.is_relative_to(project)
            and directory.stat().st_dev == project.stat().st_dev, "need separate, same-filesystem state")
    return project


def recheck_dir(given, project, held):
    name = Path(given)
    require(not name.is_symlink() and name.resolve(strict=True) == project and os.path.samestat(os.fstat(held), project.stat()),
            "project changed during publication, rerun install")


def lookup(directory, current, before, option):
    if option == "--local":
        require(before is None, "--local requires a project without clot.lock")
        return find_admission(directory, digest(encode(current)))
    return target(validate(before, current))


def separate(directory, names):
    projects = [project_dir(arg, directory) for arg in names]
    paths = set(projects)
    require(len(paths) == len(projects) and all(paths.isdisjoint(p.parents) for p in paths),
            "expected separate worktrees")
    return projects


def activate_many(directory, args, option, adapter):
    projects = separate(directory, args[2:])
    if args[1] == "--tracked":
        graph = Compilation(projects[0], adapter)
        row = graph.admission(directory)

        def check(project, *, published=False):
            graph.check_directories(project, directory)
            graph.recheck(project, published=published)
    else:
        policy = Path(args[1])
        inputs = frozen(projects[0], policy)
        before = prior(projects[0] / "clot.lock")
        row = lookup(directory, shared(inputs), before, option)

        def check(project, *, published=False):
            require(frozen(project, policy) == inputs and prior(project / "clot.lock") == before,
                    "inputs changed at publication, rerun install" if published else "expected identical frozen worktrees")

    with ExitStack() as locks:
        previous = []
        for project in projects:
            held = locks.enter_context(guard(project, True))
            check(project)
            previous.append((held, owned(directory, project / "node_modules")))
        changed = 0
        for given, project, (held, old) in zip(args[2:], projects, previous, strict=True):
            def recheck():
                recheck_dir(given, project, held)
                check(project)

            changed += publish(directory, project / "node_modules", row, old, recheck)
        for given, project, (held, _) in zip(args[2:], projects, previous, strict=True):
            recheck_dir(given, project, held)
            check(project, published=True)
            require(owned(directory, project / "node_modules") == STORE / row["root"],
                    "lease changed during activation, rerun install")
    return dict(action="activate-many", target=row, changed=changed, total=len(projects))


def local(args, directory, project, option, held, writer):
    op = args[0]
    policy = Path(args[-1])
    inputs = frozen(project, policy)
    current = shared(inputs)
    lock = project / "clot.lock"
    before = prior(lock)

    def recheck(expected=before):
        recheck_dir(args[1], project, held)
        require(frozen(project, policy) == inputs and prior(lock) == expected, "frozen inputs changed, rerun " + op)

    live = owned(directory, project / "node_modules")

    def before_admission():
        recheck()
        require(owned(directory, project / "node_modules") == live, "lease changed before admission")

    if op == "lock":
        old = json.loads(merge(before, before)) if before else None
        stale = old and old["shared"] != current
        require(not stale or option == "--refresh", "stale lock, use lock --refresh to drop all old targets")
        row = realize(directory, inputs, Path(args[-2]), None, before_admission, writer)
        fresh = encode(dict(schema=2, shared=current, targets=[row]))
        merged = merge(fresh, fresh if stale or old is None else before)
        for other in json.loads(merged)["targets"]:
            if other["system"] != SYSTEM:
                require(digest(selected(inputs, other["system"])) == other["plan_sha256"], "stale other plan")
        write(directory, lock, merged, recheck)
        recheck(merged)
        return dict(action="lock", target=row, changed=merged != before, refreshed=bool(stale))
    if option == "--local" and op == "install":
        require(before is None, "--local requires a project without clot.lock")
        row = realize(directory, inputs, Path(args[2]), None, before_admission, writer)
    else:
        row = lookup(directory, current, before, option)
        if op == "install":
            realize(directory, inputs, Path(args[2]), row, before_admission, writer)
    if op == "proof":
        paths, _ = check_live(directory, project / "node_modules", current, selected(inputs), row, recheck)
        return dict(target=row, closure=paths)
    changed = publish(directory, project / "node_modules", row, live, recheck)
    recheck()
    require(owned(directory, project / "node_modules") == STORE / row["root"], "published lease changed")
    return dict(action=op, target=row, changed=changed)


def evaluate(request):
    return json.loads(command([SHARE / "select", "compile"], json.dumps(request).encode()))


def pins(answer, paths):
    """Counterfactual per-zone pins, emitted as evidence only."""
    inputs = {o["key"]: o["digest"] for o in answer["evidence"]}
    records = {}
    for zone in answer["product"]["zones"]:
        owner = zone["id"]
        lock = LOCKS.get(zone["packages"]["adapter"], "package-lock.json")
        records[owner] = dict(system=SYSTEM, manifest=inputs[owner + "/package.json"],
                              upstream=inputs[owner + "/" + lock],
                              source=zone["source"], output=paths[owner],
                              imports={e["name"]: paths[e["target"]] for e in zone["imports"]})
    return records


class Compilation:
    """A product can serve multiple worktrees only if each frozen input and selected archive agrees."""

    def __init__(self, project, adapter, *, snapshot=None, answer=None):
        self.adapter = adapter
        self.request, self.files = snapshot if snapshot is not None else capture(project, adapter)
        self.public = None
        if adapter == "npm":
            document, = self.request["members"][0]["registry"]
            if document["adapter"] == "npm-v3-flat":
                self.public = dict(manifest=document["manifest"].encode(), upstream=document["upstream"].encode(),
                                   policy=document["config"].encode())
        if self.public:
            # The public tree builder replays select on the original bytes, including the policy.
            self.plan = selected(self.public)
            self.product = json.loads(self.plan)
            self.current = shared(self.public)
            reads = sorted(self.request["observations"], key=lambda o: o["key"])
            self.answer = dict(product=self.product, evidence=reads)
        else:
            self.answer = evaluate(self.request) if answer is None else answer
            require(self.answer["evidence"] == sorted(self.request["observations"], key=lambda o: o["key"]),
                    "planner observations differ from checkout")
            self.current = self.product = self.answer["product"]
            check_import_names(self.product)
            self.plan = encode(self.product)
        require(self.product["entry"] == self.request["entry"] and self.product["system"] == SYSTEM,
                "unexpected query result")
        if adapter is None:
            check_bindings(self.request, self.product)
        if "solution" in self.request:
            from typescript import check_solution
            check_solution(adapter, self.answer, self.files)
        elif adapter in MODES:
            check_workspace(adapter, self.answer, self.files)
        self.root = project if adapter in MODES else project.parent
        self.sources = archives(self.root, self.product)
        self.plan_hash = digest(self.plan)
        self.key = digest(encode(self.current)) if self.public else self.plan_hash

    def packet(self, mirror):
        if "solution" in self.request:
            from typescript import contents
            require(mirror is not None, "first realization requires --mirror DIR")
            spec, = self.product["solution"]
            raw = contents(self.files)
            return mirror.resolve(strict=True), dict(files={r["key"]: raw[r["key"]].decode() for r in spec["files"]})
        if self.public:
            require(mirror is not None, "first realization requires --mirror DIR")
            return mirror, {key: value.decode() for key, value in self.public.items()}
        payload = {}
        for owner, raw in self.files.items():
            source = b"" if self.adapter == "live" else raw.get("index.js", raw.get("app.js", b""))
            payload[owner] = dict(manifest=raw["package.json"].decode(), source=source.decode())
        packet = dict(files=payload)
        if self.adapter in LOCKS or any("app.js" in raw for raw in self.files.values()):
            require(mirror is not None, "first realization requires --mirror DIR")
            packet["registry"] = str(mirror.resolve(strict=True))
        return self.root, packet

    def check_directories(self, project, directory):
        for owner in self.files:
            if self.adapter in MODES:
                folder = project if owner == "root" else project / owner
            else:
                folder = project if self.adapter else project.parent / owner
            project_dir(folder, directory)

    def recheck(self, project, *, published=False):
        require(capture(project, self.adapter) == (self.request, self.files)
                and archives(project if self.adapter in MODES else project.parent, self.product, recheck=True) == self.sources,
                "inputs changed at publication, rerun install" if published else "changed before publication")

    def admission(self, directory, *, missing_ok=False):
        row = find_admission(directory, self.key, missing_ok=missing_ok)
        if row is None:
            return None
        require(row["plan_sha256"] == self.plan_hash, "wrong admitted projection")
        if missing_ok:
            try:
                (directory / row["root"]).lstat()
            except FileNotFoundError:
                return None
        return row


def workspace(args, adapter):
    op, given = args[0], Path(args[1])
    project = given.resolve(strict=True)
    require(not given.is_symlink() and project.is_dir(), "expected a direct project directory")
    with guard(project, True) as held:
        graph = Compilation(project, adapter)
        answer = graph.answer

        def recheck():
            recheck_dir(given, project, held)
            graph.recheck(project)

        if op == "plan":
            recheck()
            return encode(dict(**answer, selected=graph.sources))

        directory = state()
        graph.check_directories(project, directory)

        def install(row, route, old):
            changed = publish(directory, project / "node_modules", row, old, recheck)
            recheck_dir(given, project, held)
            graph.recheck(project, published=True)
            require(owned(directory, project / "node_modules") == STORE / row["root"], "published lease changed")
            return encode(dict(target=row, changed=changed, route=route, observations=len(answer["evidence"])))

        if op == "proof" or args[2] == "--tracked":
            with guard(directory, False):
                row = graph.admission(directory, missing_ok=op != "proof")
                if op == "proof":
                    paths, owners = check_live(directory, project / "node_modules", graph.current, graph.plan, row, recheck)
                    return encode(dict(target=row, paths=paths, pins=pins(answer, owners),
                                       observed=answer["evidence"], selected=graph.sources))
                if row is not None:
                    return install(row, "tracked", owned(directory, project / "node_modules"))

        with guard(directory, True) as writer:
            old = owned(directory, project / "node_modules")
            if args[2] == "--tracked":
                row = graph.admission(directory, missing_ok=True)
                if row is not None:
                    return install(row, "tracked", old)

            def before_admission():
                recheck()
                require(owned(directory, project / "node_modules") == old, "lease changed before admission")

            mirror, packet = graph.packet(Path(args[4]) if len(args) == 5 else None)
            row = build(directory, graph.current, graph.plan, mirror, packet, None, before_admission, writer)
            return install(row, "nix", old)


class Checkout:
    def __init__(self, given, project, held, directory, graph=None):
        self.given = given
        self.project = project
        self.held = held
        self.graph = graph if graph is not None else Compilation(project, None)
        self.graph.check_directories(project, directory)
        self.directory = directory
        self.link = project / (".clot-ci" if self.graph.adapter == "frozen" else "node_modules")
        self.old = self.prior()

    def prior(self):
        return owned(self.directory, self.link)

    def install(self, row):
        return publish(self.directory, self.link, row, self.old, self.recheck)

    def recheck(self, *, published=False):
        recheck_dir(self.given, self.project, self.held)
        self.graph.recheck(self.project, published=published)

    def before_admission(self):
        self.recheck()
        require(self.prior() == self.old, "lease changed before admission")

    def confirm(self, row, operation):
        self.recheck(published=operation == "group publication")
        admitted(self.directory, row)
        require(self.prior() == STORE / row["root"],
                f"lease changed during {operation}")

    def proof(self, row):
        return check_live(self.directory, self.link, self.graph.current, self.graph.plan, row, self.recheck)

    def inspect(self, directory):
        import explain

        self.row = self.graph.admission(directory)
        paths, locations = self.proof(self.row)
        origins = command([SHARE / "select", "lineage"], self.graph.plan)
        return dict(root=self.row["root"], rows=explain.indexed(origins, locations, paths))


def inspect(args):
    import explain

    directory = state()
    diff = args[0] == "diff"
    require((2 if diff else 1) <= len(args) <= 3 and all(args), USAGE)
    given = args[1] if len(args) == 3 else "."
    branch = args[1] if diff and len(args) == 2 else None
    baseline = explain.counterpart(branch, command) if branch else (args[2] if diff else given)
    current = project_dir(given, directory)
    previous = project_dir(baseline, directory)
    with ExitStack() as locks:
        locks.enter_context(guard(directory, False))
        checks = {path: Checkout(path, path, locks.enter_context(guard(path, True)), directory)
                  for path in sorted({current, previous})}
        results = {path: check.inspect(directory) for path, check in checks.items()}
        if diff:
            result = explain.diff(results[previous], results[current])
        else:
            result = explain.why(results[current], args[-1] if len(args) > 1 else "")
        if branch:
            require(explain.counterpart(branch, command) == baseline, "baseline worktree changed")
        require(project_dir(given, directory) == current and project_dir(baseline, directory) == previous,
                "project path changed")
        for check in checks.values():
            check.confirm(check.row, "inspection")
        return encode(result)


def main(args):
    if args and args[0] == "install-many":
        from group_install import install_many
        return encode(install_many(args[1:]))
    if args and args[0] in ("why", "diff"):
        return inspect(args)
    if args and args[0] in ("plan", "proof", "install") and (len(args) == 1 or args[1].startswith("--")):
        args.insert(1, ".")
    if len(args) >= 3 and args[0] in ("plan", "install", "proof") and args[2] in ("--live", "--frozen"):
        mode = args[2][2:]
        if args[0] == "plan":
            require(len(args) == 3, USAGE)
            return workspace(args, mode)
        from group_install import workspace_command
        return encode(workspace_command(args, mode))
    adapter = None
    group = args[:2] == ["activate-many", "--tracked"]
    if len(args) >= 4 and (group or args[0] in ("plan", "proof", "install")) and args[2] == "--from":
        adapter = args[3]
        require(adapter in LOCKS, "expected --from npm, pnpm or bun")
        args = args[:2] + args[4:]
    if len(args) == 2 and args[0] in ("plan", "proof"):
        return workspace(args, adapter)
    if len(args) in (2, 4) and args[0] == "install" and (len(args) == 2 or args[2] == "--mirror"):
        args.insert(2, "--tracked")
    if len(args) in (3, 5) and args[0] == "install" and args[2] in ("--nix", "--tracked"):
        require(len(args) == 3 or args[3] == "--mirror", USAGE)
        return workspace(args, adapter)
    require(group or adapter is None, USAGE)
    if len(args) == 5 and args[0] == "select":
        result = subprocess.run([SHARE / "select", *args], stdout=subprocess.PIPE, timeout=240)
        if result.returncode:
            raise SystemExit(result.returncode)
        return checked_selection(result.stdout)
    if len(args) == 3 and args[0] == "merge":
        return merge(read(Path(args[1])), read(Path(args[2])))
    if args == ["prune"]:
        directory = state()
        with guard(directory, True):
            return encode(prune(directory))
    option = args.pop() if args and args[-1] in ("--local", "--locked", "--refresh") else ""
    if args and args[0] == "activate-many":
        require(len(args) >= 4 and (not option or (not group and option == "--local")), USAGE)
        directory = state()
        with guard(directory, False):
            return encode(activate_many(directory, args, option, adapter))
    modes = {"install": (4, ("--local", "--locked")), "activate": (3, ("", "--local")),
             "proof": (3, ("", "--local")), "lock": (4, ("", "--refresh"))}
    if not args or args[0] not in modes:
        raise ValueError(USAGE)
    length, allowed = modes[args[0]]
    require(len(args) == length and option in allowed, USAGE)
    directory = state()
    project = project_dir(args[1], directory)
    with guard(project, True) as held, guard(directory, args[0] in ("install", "lock")) as writer:
        return encode(local(args, directory, project, option, held, writer))


def execute():
    try:
        sys.stdout.buffer.write(main(sys.argv[1:]))
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError) as error:
        print(f"clot: {error}", file=sys.stderr)
        sys.exit(2)
