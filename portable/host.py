"""Local effects for Clot's two-target npm experiment."""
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
import tempfile

SHARE = Path(__file__).resolve().parents[1] / "share/clot"
ENGINE = json.loads((SHARE / "engine.json").read_bytes())
SYSTEM = ENGINE["system"]
STORE = Path(ENGINE.get("store", "/nix/store"))
STATE = Path(ENGINE.get("state", "/nix/var/nix"))
ROOT = re.compile(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-clot-(?:portable|zones)-tree")
NIX = ["nix", "--extra-experimental-features", "nix-command", "--option", "allow-import-from-derivation",
       "false", "--option", "substituters", "", "--option", "builders", ""]
USAGE = """usage: clot select SYSTEM MANIFEST LOCK POLICY
       clot merge LEFT RIGHT
       clot lock PROJECT MIRROR POLICY [--refresh]
       clot install PROJECT MIRROR POLICY (--local | --locked)
       clot activate PROJECT POLICY [--local]
       clot activate-many POLICY PROJECT PROJECT... [--local]
       clot proof PROJECT POLICY [--local]
       clot prune
Set CLOT_ROOTS to a private absolute directory outside the project for all local operations."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, indent=2) + "\n").encode()


def command(args, data=None, *, quiet=False):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, timeout=240,
                            stderr=subprocess.PIPE if quiet else None)
    require(result.returncode == 0, f"{Path(args[0]).name} refused the operation")
    return result.stdout


def read(path, limit=4096):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= limit, f"expected bounded regular {path.name}")
        data = f.read(limit + 1)
        require(len(data) == st.st_size, "input size changed while reading")
        return data


def prior(path):
    try:
        return read(path)
    except FileNotFoundError:
        return None


def frozen(project, policy):
    return dict(manifest=read(project / "package.json", 65536),
                upstream=read(project / "package-lock.json", 1048576),
                policy=read(policy))


def shared(inputs):
    return dict(adapter="npm-v3-flat", manifest_sha256=digest(inputs["manifest"]),
                upstream_sha256=digest(inputs["upstream"]), policy_sha256=digest(inputs["policy"]),
                recipe_sha256=ENGINE["recipe"])


def merge(left, right):
    with tempfile.TemporaryDirectory() as name:
        files = [Path(name) / s for s in ("left", "right")]
        files[0].write_bytes(left)
        files[1].write_bytes(right)
        merged = command([SHARE / "combine", "merge", *files])
    data = json.loads(merged)
    key = digest(encode(data["shared"]))
    require(all(row["inputs_sha256"] == key for row in data["targets"]), "row belongs to different inputs")
    return merged


def selected(inputs, system=SYSTEM):
    with tempfile.TemporaryDirectory() as d:
        files = [Path(d) / key for key in inputs]
        for path, data in zip(files, inputs.values(), strict=True):
            path.write_bytes(data)
        return command([SHARE / "select", "select", system, *files])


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


def nix(*args, data=None, quiet=False):
    return command([*NIX, args[0], "--offline", *args[1:]], data, quiet=quiet)


def inspect_closure(tree, drv):
    from concurrent.futures import ThreadPoolExecutor

    require(drv.parent == STORE and drv.suffix == ".drv" and ROOT.fullmatch(drv.stem), "invalid Nix derivation")
    missing = "Nix derivation was collected, run a full install to restore proof metadata"
    require(drv.is_file(), missing)
    # The ^* installable follows every output of the selected derivation.
    with ThreadPoolExecutor(max_workers=1) as worker:
        integrity = worker.submit(nix, "store", "verify", "--recursive", tree, quiet=True)
        info = json.loads(nix("path-info", "--recursive", "--json", "--json-format", "1", str(drv) + "^*"))
        require(isinstance(info, dict) and all(isinstance(item, dict) for item in info.values()),
                "invalid Nix path information")
        produced = [path for path, record in info.items() if record.get("deriver") == str(drv)]
        require(produced == [str(tree)], "derivation output mismatch")
        integrity.result()
    require(drv.is_file(), missing)
    return info


def closure(tree, drv, plan):
    info = inspect_closure(tree, drv)
    objects = {}
    for slot in plan["instances"]:
        link = tree / slot["id"].removeprefix("node_modules/")
        objects[slot["id"]] = os.readlink(link)
    require(len(info) == 1 + len(objects) and set(info) == {str(tree), *objects.values()}, "unexpected closure")
    require(set(info[str(tree)]["references"]) == set(objects.values()), "incomplete root")
    for slot in plan["instances"]:
        owner = objects[slot["id"]]
        require(set(info[owner]["references"]) == {objects[k] for k in slot["links"]}, "wrong instance references")
    return [dict(path=path, narHash=info[path]["narHash"], references=sorted(info[path]["references"]))
            for path in sorted(info)]


def verify(current, drv, tree, plan):
    require(tree.parent == STORE and ROOT.fullmatch(tree.name) and drv.parent == STORE
            and drv.suffix == ".drv" and ROOT.fullmatch(drv.stem), "invalid Nix result")
    require(read(tree / ".clot-plan.json", 4 << 20) == plan, "installed plan differs from selection")
    paths = closure(tree, drv, json.loads(plan))
    row = dict(system=SYSTEM, inputs_sha256=digest(encode(current)), plan_sha256=digest(plan),
               drv=drv.name, root=tree.name, closure_sha256=digest(encode(paths)))
    return row, paths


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


def retain(anchor, tree):
    if os.path.lexists(anchor):
        require(anchor.is_symlink() and os.readlink(anchor) == str(tree), "unexpected anchor")
        require(anchor.lstat().st_nlink == 1, "cannot repair a leased anchor")
        anchor.unlink()
    command(["nix-store", "--option", "substituters", "", "--realise", tree, "--add-root", anchor])
    registered(anchor, tree)


@contextmanager
def guard(folder, exclusive):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if exclusive else fcntl.LOCK_SH)
        except BlockingIOError:
            raise ValueError("another writer is active") from None
        yield os.fstat(fd)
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


def find_admission(directory, current):
    key = digest(encode(current))
    data = prior(receipt_path(directory, key))
    require(data is not None, "no matching local admission")
    row = json.loads(data)["payload"]["target"]
    require(row["system"] == SYSTEM and row["inputs_sha256"] == key and data == receipt(directory, row)[1],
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
    require(link.is_symlink(), "refusing to replace foreign node_modules")
    tree = Path(os.readlink(link))
    require(tree.parent == STORE and ROOT.fullmatch(tree.name), "foreign node_modules target")
    anchor = directory / tree.name
    registered(anchor, tree)
    require(os.path.samestat(link.lstat(), anchor.lstat()), "node_modules is a copy, not an active lease")
    return tree


def publish(directory, project, row, old, recheck):
    link = project / "node_modules"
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
        staged.replace(link)
    finally:
        staged.unlink(missing_ok=True)
    return True


def admit(directory, candidate, row, recheck):
    tree = STORE / row["root"]
    registered(candidate, tree)
    recheck()
    anchor = directory / tree.name
    previous = registered_at(anchor, tree)
    try:
        if not previous:
            retain(anchor, tree)
        path, data = receipt(directory, row)
        write(directory, path, data, recheck)
    except Exception:
        if not previous and registered_at(anchor, tree) and anchor.lstat().st_nlink == 1:
            anchor.unlink()
        raise


def realize(directory, inputs, mirror, expected, recheck):
    current = shared(inputs)
    plan = selected(inputs)
    if expected:
        require(digest(plan) == expected["plan_sha256"], "wrong selected plan")
    packet = {key: value.decode() for key, value in inputs.items()}
    packet["plan"] = plan.decode()
    args = ["build", "--no-substitute", "--json", "--file", SHARE / "tree.nix",
            "--argstr", "mirror", mirror.resolve(strict=True), "--arg-from-stdin", "snapshot"]
    if expected:
        args += ["--argstr", "expected", STORE / expected["root"], "--argstr", "expectedDrv", STORE / expected["drv"]]
    candidate = unique(directory, "candidate")
    try:
        built, = json.loads(nix(*args, "--out-link", candidate, "tree", data=encode(packet)))
        require(set(built["outputs"]) == {"out"}, "expected one Nix output")
        tree = Path(built["outputs"]["out"])
        require(os.readlink(candidate) == str(tree), "inconsistent Nix build result")
        row, _ = verify(current, Path(built["drvPath"]), tree, plan)
        require(expected is None or row == expected, "realized contents differ from lock")
        admit(directory, candidate, row, recheck)
        return row
    finally:
        candidate.unlink(missing_ok=True)


def check_live(directory, project, inputs, row):
    admitted(directory, row)
    tree = STORE / row["root"]
    require(owned(directory, project / "node_modules") == tree, "project does not hold the locked tree")
    actual, paths = verify(shared(inputs), STORE / row["drv"], tree, selected(inputs))
    require(actual == row, "live contents differ from lock")
    return dict(target=actual, closure=paths)


def prune(directory):
    removed = []
    for entry in sorted(directory.iterdir()):
        if re.fullmatch(r"\.(stage|candidate)-[0-9a-f]{24}", entry.name) and entry.is_symlink():
            dest = Path(os.readlink(entry))
            if dest.parent == STORE and ROOT.fullmatch(dest.name):
                entry.unlink()
        if re.fullmatch(r"\.record-[0-9a-f]{24}", entry.name) and stat.S_ISREG(entry.lstat().st_mode):
            entry.unlink()
    for anchor in sorted(directory.iterdir()):
        if (ROOT.fullmatch(anchor.name) and anchor.is_symlink() and anchor.lstat().st_nlink == 1
                and os.readlink(anchor) == str(STORE / anchor.name)):
            anchor.unlink()
            removed.append(anchor.name)
    for file in directory.iterdir():
        if not re.fullmatch(r"\.admission-[0-9a-f]{64}\.json", file.name) or not stat.S_ISREG(file.lstat().st_mode):
            continue
        try:
            name = json.loads(read(file))["payload"]["target"]["root"]
            if ROOT.fullmatch(name) and not os.path.lexists(directory / name):
                file.unlink()
        except (ValueError, TypeError, KeyError):
            continue
    return dict(unregistered=removed)


def project_dir(given, directory):
    name = Path(given)
    project = name.resolve(strict=True)
    require(not name.is_symlink() and project.is_dir(), "expected a direct project directory")
    require(not project.is_relative_to(directory) and not directory.is_relative_to(project)
            and directory.stat().st_dev == project.stat().st_dev, "need separate, same-filesystem state")
    return project


def recheck_dir(given, project, held):
    name = Path(given)
    require(not name.is_symlink() and name.resolve(strict=True) == project and os.path.samestat(held, project.stat()),
            "project changed before publication")


def lookup(directory, current, before, option):
    if option == "--local":
        require(before is None, "--local requires a project without clot.lock")
        return find_admission(directory, current)
    return target(validate(before, current))


def activate_many(directory, args, option):
    policy = Path(args[1])
    projects = [project_dir(arg, directory) for arg in args[2:]]
    paths = set(projects)
    require(len(paths) == len(projects) and all(paths.isdisjoint(p.parents) for p in paths),
            "expected separate worktrees")
    inputs = frozen(projects[0], policy)
    before = prior(projects[0] / "clot.lock")
    row = lookup(directory, shared(inputs), before, option)

    def check(project):
        require(frozen(project, policy) == inputs and prior(project / "clot.lock") == before,
                "expected identical frozen worktrees")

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

            changed += publish(directory, project, row, old, recheck)
    return dict(action="activate-many", target=row, changed=changed, total=len(projects))


def local(args, directory, project, option, held):
    op = args[0]
    policy = Path(args[-1])
    inputs = frozen(project, policy)
    current = shared(inputs)
    lock = project / "clot.lock"
    before = prior(lock)

    def recheck():
        recheck_dir(args[1], project, held)
        require(frozen(project, policy) == inputs and prior(lock) == before, "frozen inputs changed")

    live = owned(directory, project / "node_modules")

    def before_admission():
        recheck()
        require(owned(directory, project / "node_modules") == live, "lease changed before admission")

    if op == "lock":
        old = json.loads(merge(before, before)) if before else None
        stale = old and old["shared"] != current
        require(not stale or option == "--refresh", "stale lock, use lock --refresh to drop all old targets")
        row = realize(directory, inputs, Path(args[-2]), None, before_admission)
        fresh = encode(dict(schema=2, shared=current, targets=[row]))
        merged = merge(fresh, fresh if stale or old is None else before)
        for other in json.loads(merged)["targets"]:
            if other["system"] != SYSTEM:
                require(digest(selected(inputs, other["system"])) == other["plan_sha256"], "stale other plan")
        write(directory, lock, merged, recheck)
        return dict(action="lock", target=row, changed=merged != before, refreshed=bool(stale))
    if option == "--local" and op == "install":
        require(before is None, "--local requires a project without clot.lock")
        row = realize(directory, inputs, Path(args[2]), None, before_admission)
    else:
        row = lookup(directory, current, before, option)
        if op == "install":
            realize(directory, inputs, Path(args[2]), row, before_admission)
    if op == "proof":
        result = check_live(directory, project, inputs, row)
        recheck()
        return result
    changed = publish(directory, project, row, live, recheck)
    return dict(action=op, target=row, changed=changed)


def main(args):
    if len(args) == 5 and args[0] == "select":
        os.execv(SHARE / "select", ["clot-select", *args])
    if len(args) == 3 and args[0] == "merge":
        return merge(read(Path(args[1])), read(Path(args[2])))
    if args == ["prune"]:
        directory = state()
        with guard(directory, True):
            return encode(prune(directory))
    option = args.pop() if args and args[-1] in ("--local", "--locked", "--refresh") else ""
    if args and args[0] == "activate-many":
        require(len(args) >= 4 and option in ("", "--local"), USAGE)
        directory = state()
        with guard(directory, False):
            return encode(activate_many(directory, args, option))
    modes = {"install": (4, ("--local", "--locked")), "activate": (3, ("", "--local")),
             "proof": (3, ("", "--local")), "lock": (4, ("", "--refresh"))}
    if not args or args[0] not in modes:
        raise ValueError(USAGE)
    length, allowed = modes[args[0]]
    require(len(args) == length and option in allowed, USAGE)
    directory = state()
    project = project_dir(args[1], directory)
    with guard(project, True) as held, guard(directory, args[0] in ("install", "lock")):
        return encode(local(args, directory, project, option, held))


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(main(sys.argv[1:]))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"clot: {error}", file=sys.stderr)
        sys.exit(2)
