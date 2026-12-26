from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path

from host import (SHARE, USAGE, Checkout, admit, admitted, digest, encode, guard, inspect_outputs,
                  nix, publish, read, receipt_path, registered, require, separate, state, unique, verify)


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


def realize_many(directory, jobs, mirror, writer):
    requests = []
    for job in jobs.values():
        root, packet = job.graph.packet(job.project.parent, mirror)
        packet["plan"] = job.graph.plan.decode()
        requests.append(dict(snapshot=json.dumps(packet), mirror=str(root)))
    first = unique(directory, "candidate")
    links = [first, *(directory / f"{first.name}-{i}" for i in range(1, len(jobs)))]
    require(not any(os.path.lexists(link) for link in links), "candidate already exists")
    try:
        built = json.loads(nix("build", "--no-substitute", "--json", "--file", SHARE / "tree.nix",
                               "--arg-from-stdin", "snapshot", "--out-link", first, "trees", data=encode(requests)))
        checked = verify_all(jobs, links, built)

        def retain(key):
            link, row = checked[key]
            admit(directory, link, row, jobs[key].before_admission, writer)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(retain, jobs))
    finally:
        for link in links:
            link.unlink(missing_ok=True)


def install_many(args):
    force = args[:1] == ["--nix"]
    if force or args[:1] == ["--tracked"]:
        args = args[1:]
    mirror = None
    if args[:1] == ["--mirror"]:
        require(len(args) >= 4 and args[1], USAGE)
        mirror = Path(args[1])
        args = args[2:]
    require(2 <= len(args) <= 100 and all(s and not s.startswith("--") for s in args), USAGE)
    directory = state()
    projects = separate(directory, args)
    with ExitStack() as locks:
        jobs = []
        for arg, path in zip(args, projects, strict=True):
            held = locks.enter_context(guard(path, True))
            jobs.append(Checkout(arg, path, held, directory))
        missing = {}
        for job in jobs:
            key = job.graph.key
            if force or not os.path.lexists(receipt_path(directory, key)):
                missing.setdefault(key, job)
        writer = locks.enter_context(guard(directory, bool(missing)))
        for job in jobs:
            if job.graph.key not in missing:
                admitted(directory, job.graph.admission(directory))
        if missing:
            realize_many(directory, missing, mirror, writer)
        rows = [job.graph.admission(directory) for job in jobs]
        for job, row in zip(jobs, rows, strict=True):
            admitted(directory, row)
            job.before_admission()
        results = []
        for job, row in zip(jobs, rows, strict=True):
            changed = publish(directory, job.project, row, job.old, job.recheck)
            route = "nix" if job.graph.key in missing else "tracked"
            results.append(dict(target=row, changed=changed, route=route,
                                observations=len(job.graph.answer["evidence"])))
    return dict(action="install-many", installs=results)
