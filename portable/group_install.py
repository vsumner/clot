from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path

from host import (ROOT, SHARE, STORE, USAGE, Checkout, Compilation, admit, admitted, command, encode,
                  guard, inspect_outputs, nix, receipt_path, registered, separate, state, unique, verify)
from inputs import capture, digest, read, require


def verify_all(jobs, candidates, built):
    outputs = {}
    for item in built:
        require(set(item["outputs"]) == {"out"}, "expected one Nix output")
        tree = Path(item["outputs"]["out"])
        require(tree not in outputs, "duplicate derivation output")
        outputs[tree] = Path(item["drvPath"])
    require(len(outputs) == len(candidates) == len(jobs), "incomplete Nix batch")
    holds = {}
    for link in candidates:
        tree = Path(os.readlink(link))
        require(tree in outputs and tree not in holds, "inconsistent Nix batch")
        registered(link, tree)
        holds[tree] = link
    info = inspect_outputs(outputs)
    seen, checked = set(), {}
    for tree, drv in outputs.items():
        key = digest(read(tree / ".clot-plan.json", 4 << 20))
        require(key in jobs and key not in checked, "unexpected installed plan")
        graph = jobs[key].graph
        closure, pending = {}, [str(tree)]
        while pending:
            path = pending.pop()
            if path not in closure:
                closure[path] = info[path]
                pending.extend(info[path]["references"])
        row, _, _ = verify(graph.current, drv, tree, graph.plan, closure)
        checked[key] = (holds[tree], row)
        seen.update(closure)
    require(seen == info.keys(), "unexpected paths in Nix batch")
    return checked


@contextmanager
def hold_providers(directory, pending, writer):
    if not pending:
        yield
        return
    from typescript import projection, providers

    with ExitStack() as holds:
        while pending:
            link = unique(directory, "candidate")
            require(not os.path.lexists(link), "provider hold already exists")
            holds.callback(link.unlink, missing_ok=True)
            built, = json.loads(nix("build", "--no-substitute", "--json", "--file", SHARE / "tree.nix",
                                    "--arg-from-stdin", "snapshot", "--out-link", link, "providers",
                                    data=encode([r for _, r in pending]), pass_fds=(writer,)))
            tree = Path(built["outputs"]["out"])
            registered(link, tree)
            info = inspect_outputs({tree: Path(built["drvPath"])})
            index = json.loads(read(tree / "index.json", 1 << 20))
            require(isinstance(index, list) and len(index) == len(pending), "wrong provider index")
            require(set(info[str(tree)]["references"]) == {p for row in index for p in row.values()},
                    "provider holds differ from the index")
            next_layer = []
            for (job, request), row in zip(pending, index, strict=True):
                graph = job.graph.product
                known = request.setdefault("interfaces", {})
                known.update(projection(graph, row, info, known))
                if providers(graph) != known.keys():
                    next_layer.append((job, request))
            pending = next_layer
        yield


def active_interfaces(job):
    if job.old is None or not os.path.lexists(receipt_path(job.directory, job.graph.key)):
        return None
    from typescript import retained_projection

    try:
        row = job.graph.admission(job.directory)
        if row["root"] != job.old.name:
            return None
        admitted(job.directory, row)
    except (ValueError, KeyError, TypeError, OSError):
        return None
    return retained_projection(job.graph.product, job.old)


def realize_many(directory, jobs, mirror, writer, expected=None):
    requests, pending = [], []
    for job in jobs.values():
        root, packet = job.graph.packet(mirror)
        packet["plan"] = job.graph.plan.decode()
        requests.append(dict(snapshot=json.dumps(packet), mirror=str(root),
                             expected=str(STORE / expected) if expected else ""))
        if any(s.get("compilations") for s in job.graph.product.get("solution", [])):
            held = active_interfaces(job)
            if held is None:
                pending.append((job, requests[-1]))
            else:
                requests[-1]["interfaces"] = held
                requests[-1]["expected"] = requests[-1]["expected"] or str(job.old)
    with hold_providers(directory, pending, writer):
        publish_batch(directory, jobs, requests, writer)


def publish_batch(directory, jobs, requests, writer):
    first = unique(directory, "candidate")
    links = [first, *(directory / f"{first.name}-{i}" for i in range(1, len(jobs)))]
    require(not any(os.path.lexists(link) for link in links), "candidate already exists")
    try:
        built = json.loads(nix("build", "--no-substitute", "--json", "--file", SHARE / "tree.nix",
                               "--arg-from-stdin", "snapshot", "--out-link", first, "trees", data=encode(requests),
                               pass_fds=(writer,)))
        checked = verify_all(jobs, links, built)

        def retain(key):
            link, row = checked[key]
            admit(directory, link, row, jobs[key].before_admission, writer)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(retain, jobs))
    finally:
        for link in links:
            link.unlink(missing_ok=True)


def evaluate_frames(frames):
    answers = json.loads(command([SHARE / "select", "compile-many"], b"\n".join(frames)))
    require(isinstance(answers, list) and len(answers) == len(frames) and all(isinstance(a, dict) for a in answers),
            "incomplete planner response")
    return answers


def checkout(arg, path, fd, directory, graph):
    if graph.adapter == "live":
        from projection import LiveCheckout
        return LiveCheckout(arg, path, fd, directory, graph)
    return Checkout(arg, path, fd, directory, graph)


def compile_checkouts(args, projects, held, directory, mode=None):
    snapshots, answers, frames = [], [], []
    size = 0
    for project in projects:
        snapshot = capture(project, mode)
        frame = json.dumps(snapshot[0]).encode()
        require(len(frame) <= 1048576, "oversized zone input")
        if size + len(frame) + 1 > 8388608:
            answers.extend(evaluate_frames(frames))
            frames, size = [], 0
        size += len(frame) + (1 if frames else 0)
        snapshots.append(snapshot)
        frames.append(frame)
    answers.extend(evaluate_frames(frames))
    jobs = []
    for arg, path, fd, snapshot, answer in zip(args, projects, held, snapshots, answers, strict=True):
        graph = Compilation(path, mode, snapshot=snapshot, answer=answer)
        jobs.append(checkout(arg, path, fd, directory, graph))
    return jobs


def compare_ci(job, row):
    from typescript import inventory
    graph = Compilation(job.project, "frozen")
    require(graph.files == job.graph.files, "workspace changed before comparison")
    ci = Checkout(job.given, job.project, job.held, job.directory, graph)
    frozen = graph.admission(job.directory)
    _, owners = ci.proof(frozen)
    expected = inventory(graph.product, owners)
    for _ in range(2):
        actual = inventory(graph.product, owners, local=job.project)
        for key, fingerprint in expected.items():
            require(actual[key] == fingerprint, "stale generated output " + key)
        ci.confirm(frozen, "comparison")
        job.confirm(row, "comparison")
    return dict(target=frozen, outputs=owners, artifacts=expected)


def workspace_command(args, mode):
    op, given, _, *options = args
    if op == "proof":
        require(not options or (mode == "live" and options == ["--compare-ci"]), USAGE)
        directory = state()
        project, = separate(directory, [given])
        with guard(project, True) as held, guard(directory, False):
            graph = Compilation(project, mode)
            require(not options or "solution" in graph.product, USAGE)
            job = checkout(given, project, held, directory, graph)
            row = graph.admission(directory)
            paths, owners = job.proof(row)
            extra = {"ci": compare_ci(job, row)} if options else {}
            return dict(mode=mode, target=row, paths=paths, outputs=owners, observed=graph.answer["evidence"], **extra,
                        bindings={z["id"]: {e["name"]: e["target"] for e in z["imports"]}
                                  for z in graph.product["zones"] if z["imports"]})
    expected = None
    if mode == "frozen" and len(options) >= 2 and options[-2] == "--expect":
        options, expected = options[:-2], options[-1]
        require(ROOT.fullmatch(expected), "expected a Clot root basename")
    relink = mode == "live" and options[-1:] == ["--relink"]
    if relink:
        options.pop()
    flags = options[:-2] if options[-2:-1] == ["--mirror"] else options
    require(flags in ([], ["--nix"]), USAGE)
    return install_many([*options, given], single=mode, expected=expected, relink=relink)["installs"][0]


@contextmanager
def batch_guard(directory, jobs, force):
    by_key = {}
    for job in jobs:
        by_key.setdefault(job.graph.key, job)

    def missing():
        return {key: job for key, job in by_key.items()
                if job.graph.admission(directory, missing_ok=True) is None}

    if not force:
        with guard(directory, False):
            if not missing():
                yield {}, None
                return
    # Another install or prune can run between the two guards.
    with guard(directory, True) as writer:
        yield by_key if force else missing(), writer


def install_many(args, *, single=None, expected=None, relink=False):
    mode = single
    if not single and args and args[0] in ("--frozen", "--live"):
        mode, args = args[0][2:], args[1:]
    force = args[:1] == ["--nix"]
    if force or args[:1] == ["--tracked"]:
        args = args[1:]
    mirror = None
    if args[:1] == ["--mirror"]:
        require(len(args) >= (3 if single else 4) and args[1] and not args[1].startswith("--"), USAGE)
        mirror = Path(args[1])
        args = args[2:]
    require((len(args) == 1 if single else 2 <= len(args) <= 100) and all(s and not s.startswith("--") for s in args), USAGE)
    directory = state()
    projects = separate(directory, args)
    require(len({(p.stat().st_dev, p.stat().st_ino) for p in projects}) == len(args), "duplicate checkout identity")
    with ExitStack() as locks:
        held = [locks.enter_context(guard(path, True)) for path in projects]
        jobs = compile_checkouts(args, projects, held, directory, mode)
        if mode and mirror is not None:
            require(all("solution" in job.graph.product for job in jobs), USAGE)
        missing, writer = locks.enter_context(batch_guard(directory, jobs, force))
        if mode == "live":
            for job in jobs:
                job.prepare(relink)
        if missing:
            for job in jobs:
                if job.graph.key not in missing:
                    admitted(directory, job.graph.admission(directory))
            realize_many(directory, missing, mirror, writer, expected)
        rows = [job.graph.admission(directory) for job in jobs]
        for job, row in zip(jobs, rows, strict=True):
            admitted(directory, row)
            require(expected is None or row["root"] == expected, "different frozen snapshot")
            if missing:
                job.before_admission()
        results = []
        for job, row in zip(jobs, rows, strict=True):
            changed = job.install(row)
            route = "nix" if job.graph.key in missing else "tracked"
            results.append(dict(target=row, changed=changed, route=route,
                                observations=len(job.graph.answer["evidence"])))
            if mode:
                app = job.project if mode == "live" else STORE / row["root"]
                if "solution" not in job.graph.product:
                    app = app / ("app" if mode == "live" else "@zone/app")
                results[-1].update(mode=mode, app=str(app))
        for job, row in zip(jobs, rows, strict=True):
            job.confirm(row, "group publication")
    return dict(action="install-many", installs=results)
