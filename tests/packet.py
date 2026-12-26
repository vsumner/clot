"""Compare a single packet with the native lock and its companion, using only synthetic lock inputs."""

import argparse
import contextlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from companion import invoke
from install import DENY
from isolated import release
from layers import LOCAL
from native import digest, graph
from proof import inspect
from reference import (FIXTURES, LOCKS, ROOT, check_tree, command, environment, registry,
                       registry_data, run, seed)
from standalone import evidence, install
from store import LocalStore

CASES = [("base", manager) for manager in LOCKS] + [("peers", "pnpm")]


def prime(folder):
    env = environment(folder / "home")
    with registry(registry_data(0)):
        for case, manager in [*CASES, ("change", "bun")]:
            src = FIXTURES / case
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                project = Path(tmp)
                shutil.copyfile(src / "package.json", project / "package.json")
                run([*LOCAL, *command(manager, False)], project, env)
                assert (project / LOCKS[manager]).read_bytes() == (src / LOCKS[manager]).read_bytes()
                check_tree(project, case, env)
    return env


def split(packet):
    # Test-only framing. No graph is serialized. Blood validates the header and the source.
    head, end, lock = packet.partition(b"\n}\n")
    assert end and len(head + end) <= 4096 and lock
    return head + end, lock


def write(project, manifest, manager, header, lock=None):
    project.mkdir()
    (project / "package.json").write_bytes(manifest)
    if header is not None:
        (project / "clot.lock").write_bytes(header)
    if lock is not None:
        (project / LOCKS[manager]).write_bytes(lock)


def frozen(project, manager, env, *, error=None):
    def inputs():
        return {p.name: p.read_bytes() for p in project.iterdir() if p.is_file()}

    before = inputs()
    outcome = subprocess.run([*DENY, *command(manager, True)], cwd=project, env=env,
                             capture_output=True, text=True, timeout=60)
    assert inputs() == before
    if error:
        assert outcome.returncode > 0 and error in outcome.stderr + outcome.stdout, outcome
        assert not (project / "node_modules").exists()
    else:
        assert not outcome.returncode, outcome.stderr
    return outcome.returncode


def bun_control(store, folder, packet, env):
    changed = (FIXTURES / "change/package.json").read_bytes()
    header, raw = split(packet)
    stale = folder / "stale"
    write(stale, changed, "bun", header, raw)
    frozen(stale, "bun", env, error="lockfile is frozen")
    invoke(stale, "bun", error="stale root", env=store.env, binary=store.binary)
    assert not (stale / "node_modules").is_symlink()
    outcomes = {}
    for name, contents in [("packet", packet), ("invalid", b"broken"), ("absent", None)]:
        project = folder / name
        write(project, changed, "bun", contents)
        frozen(project, "bun", env)
        outcomes[name] = json.loads(check_tree(project, "change", env))["clot-b"]
        assert not (project / "bun.lock").exists()
    assert set(outcomes.values()) == {"1.1.0/2.0.0"}
    print("Bun refused a stale bun.lock. Without it, the changed version loaded in all three controls.",
          file=sys.stderr)
    return outcomes


def trial(store, folder, case, manager, newline, env):
    lockname = LOCKS[manager]
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        project = Path(tmp)
        seed(project, manager, case)
        if newline:
            with (project / lockname).open("ab") as stream:
                stream.write(b"\n")
        plan = f"{manager}.plan.json"
        shutil.copyfile(FIXTURES / case / plan, project / plan)
        before = install(store, project, manager, case)
        invoke(project, manager, lock=True, env=store.env, binary=store.binary)
        header = (project / "clot.lock").read_bytes()
        raw = (project / lockname).read_bytes()
        assert json.loads(header)["root"] == before["root"]
        proof = inspect(project, binary=store.binary, env=store.env)
        manifest = (project / "package.json").read_bytes()
        packet = header + raw
        assert split(packet) == (header, raw)
        single = folder / "single"
        write(single, manifest, manager, packet)
        old = store.closure(store.store / before["root"])
    store.collect()
    assert not any(p.exists() for p in old) and not (store.store / before["drv"]).exists()

    # Reconstruct exactly the two files a repository would normally have in a fresh project.
    assert {p.name for p in single.iterdir()} == {"clot.lock", "package.json"}
    packet = (single / "clot.lock").read_bytes()
    manifest = (single / "package.json").read_bytes()
    decoded = folder / "decoded"
    write(decoded, manifest, manager, *split(packet + b"\n"))
    invoke(decoded, manager, error="clot.lock", env=store.env, binary=store.binary)
    assert not (decoded / "node_modules").is_symlink()
    (decoded / lockname).write_bytes(split(packet)[1])
    invoke(decoded, manager, env=store.env, binary=store.binary)
    assert not list(decoded.glob("*.plan.json"))
    tree = (decoded / "node_modules").resolve(strict=True).parent
    after = evidence(store, tree, case)
    rebuilt_proof = inspect(decoded, binary=store.binary, env=store.env)
    assert before == after and rebuilt_proof == proof
    imports = graph(decoded, env)[0]

    dual = folder / "dual"
    write(dual, manifest, manager, header, raw)
    dual_code = frozen(dual, manager, env)
    assert graph(dual, env)[0] == imports and check_tree(dual, case, env) == check_tree(decoded, case, env)
    reason = {"npm": "existing package-lock.json", "pnpm": "ERR_PNPM_NO_LOCKFILE"}.get(manager)
    code = frozen(single, manager, env, error=reason)
    if not code:
        assert manager == "bun" and graph(single, env)[0] == imports
    control = bun_control(store, folder, packet, env) if manager == "bun" and not newline else None
    print(f"{case:5} {manager:4} extra newline {int(newline)} · {len(packet)} bytes · "
          f"collected {len(old)} outputs · identical replay · native pair / packet exits {dual_code} / {code}", file=sys.stderr)
    return dict(case=case, manager=manager, newline=newline, bytes=len(packet), packet=digest(packet),
                original=before, rebuilt=after, proof=digest(proof.encode()), rebuilt_proof=digest(rebuilt_proof.encode()),
                collected=len(old), dual_exit=dual_code, single_exit=code, bun_changed=control)


def verify(store):
    with contextlib.redirect_stdout(sys.stderr):
        store.binary = release(store) / "bin/clot"
    env = prime(store.root / "managers")
    versions = {m: run([*DENY, m, "--version"], store.root, env) for m in LOCKS}
    results = []
    print("Rebuilding from a single file after collection in a disposable store", file=sys.stderr)
    for case, manager in CASES:
        for newline in (False, True):
            with tempfile.TemporaryDirectory(dir=store.root) as folder:
                results.append(trial(store, Path(folder), case, manager, newline, env))
    print("All eight replays matched after unpacking. All eight native pairs passed unchanged.", file=sys.stderr)
    print("Without a native lock, npm and pnpm refused installation. Bun installed a changed version.", file=sys.stderr)
    return dict(schema=1, versions=versions, trials=results)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as directory:
        data = verify(LocalStore(Path(directory)))
    if args.json:
        print(json.dumps(data, indent=2))
