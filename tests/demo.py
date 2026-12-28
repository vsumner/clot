import json
from pathlib import Path
import subprocess
import tempfile

from bench import linked_worktree, measure
from isolated import inputs, release
from plans import POLICY, invoke
from proof import inspect
from recovery import command
from reference import FIXTURES, LOCKS, ROOT, check_tree, run, seed
from retention import lease, pin, prune, release as release_tree
from store import LocalStore


def companion_demo(store, binary, trace, source, reference):
    pins = store.root / "pins"
    pins.mkdir(mode=0o700)
    env = dict(store.env, CLOT_ROOTS=str(pins))
    trace.write_bytes(b"")
    lock = command(binary, source, "pnpm")
    lock[1] = "lock"
    setup = measure(lock, source, env)
    assert not setup["builds"] and trace.read_text().splitlines() == ["nix"]
    companion = (source / "clot.lock").read_bytes()
    name = json.loads(companion)["root"]
    assert name == reference["root"]
    tree = store.store / name
    print("clot.lock pinned", name, "in", len(companion), "bytes with one Nix call")

    dest = [store.root / f"peer-copy-{i}" for i in range(4)]
    files = ["package.json", LOCKS["pnpm"], "clot.lock"]
    linked_worktree(source, dest[0], files, env)
    for project in dest[1:]:
        run(["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "-q", "--detach", project, "HEAD"], source, env)
    trace.write_bytes(b"")
    single = [*command(binary, dest[0], "pnpm"), "--locked"]
    many = [binary, "install-many", "pnpm", FIXTURES / "archives", POLICY, *dest[1:3]]
    assert not measure(single, dest[0], env)["builds"]
    assert not measure(many, store.root, env)["builds"]
    assert not measure([binary, "activate", "pnpm", dest[3], POLICY], dest[3], env)["builds"]
    assert not trace.read_bytes()
    anchor = pin(pins, tree)
    assert anchor.lstat().st_nlink == 5
    for project in dest:
        assert not (project / "pnpm.plan.json").exists()
        assert (project / "clot.lock").read_bytes() == companion
        assert lease(project, tree).lstat().st_ino == anchor.lstat().st_ino
        assert json.loads(inspect(project, env=env, binary=binary)) == reference
        check_tree(project, "peers", env)
    print("4 linked worktrees, 1 retained generation, 0 install-time Nix calls. The fourth used no mirror. Node and all proofs matched.")

    raw = dest[0] / LOCKS["pnpm"]
    raw.write_bytes(raw.read_bytes() + b"\n")
    live = dest[0] / "node_modules"
    prior = live.lstat().st_ino
    rejected = subprocess.run(single, cwd=dest[0], env=env, text=True, capture_output=True, timeout=30)
    assert rejected.returncode == 2 and "clot.lock" in rejected.stderr
    assert (dest[0] / "clot.lock").read_bytes() == companion and live.lstat().st_ino == prior
    check_tree(dest[0], "peers", env)
    prune(binary, store.root, env, 0)
    for project in dest:
        release_tree(project, tree)
    prune(binary, store.root, env, 1)
    print("A one-byte edit failed closed. Pruning waited for the final worktree to release its root.")


def demo(store):
    trace = store.root / "calls"
    binary = release(store, trace) / "bin/clot"

    def plan(project, adapter, case):
        seed(project, adapter, case)
        result = invoke(binary, adapter, project)
        result.check_returncode()
        name = adapter + ".plan.json"
        assert result.stdout == (FIXTURES / case / name).read_bytes()
        (project / name).write_bytes(result.stdout)

    def install(project, adapter, case, builds, expected=None, warm=False):
        args = command(binary, project, adapter)
        if expected:
            args.extend(["--expect-root", expected])
        files = [project / f for f in ("package.json", LOCKS[adapter], adapter + ".plan.json")] + [POLICY]
        frozen = [p.read_bytes() for p in files]
        trace.write_bytes(b"")
        result = measure(args, project, store.env)
        calls = trace.read_text().splitlines()
        assert calls == (["nix"] if expected or warm else ["nix", "nix-store"])
        assert result["builds"] == builds and frozen == [p.read_bytes() for p in files]
        proof = json.loads(inspect(project, env=store.env, binary=binary))
        assert store.store / proof["root"] == (project / "node_modules").resolve(strict=True).parent
        observed = check_tree(project, case, store.env)
        label = "linked" if expected else "warm" if warm else case
        print(f"{adapter:4} {label:6}  builds {result['builds']}  Nix calls {len(calls)}  Node loaded {observed}")
        return proof

    root = store.root / "first"
    other = store.root / "second"
    plan(root, "npm", "base")
    old = install(root, "npm", "base", 5)
    print("Published", old["root"])
    why = json.loads(inspect(root, "why", "clot-b/clot-leaf", env=store.env, binary=binary))
    assert why["parents"] == ["clot-b"] and not why["direct"]
    print(why["instance"]["id"], "is required by", *why["parents"])
    warm = install(root, "npm", "base", 0, warm=True)
    assert warm == old
    linked_worktree(root, other, ["package.json", LOCKS["npm"], "npm.plan.json"], store.env)
    linked = install(other, "npm", "base", 0, expected=old["root"])
    assert linked == old
    plan(root, "npm", "change")
    new = install(root, "npm", "change", 2)
    delta = json.loads(inspect(root, "diff", old["root"], env=store.env, binary=binary))
    assert delta["current"] == new["root"] and delta["previous"] == old["root"]
    assert len(delta["reused_paths"]) == 3 and [item["id"] for item in delta["replaced"]] == ["clot-b"]
    print("Replaced", delta["replaced"][0]["id"], "and reused", len(delta["reused_paths"]), "package paths")
    assert json.loads(inspect(other, env=store.env, binary=binary)) == old
    check_tree(other, "base", store.env)
    for adapter in ("pnpm", "bun"):
        project = store.root / adapter
        plan(project, adapter, "base")
        seen = install(project, adapter, "base", 1)
        assert {i["path"] for i in seen["instances"]} == {i["path"] for i in old["instances"]}
    project = store.root / "peers"
    plan(project, "pnpm", "peers")
    seen = install(project, "pnpm", "peers", 5)
    left, right = [i for i in seen["instances"] if i["name"] == "clot-adapter"]
    assert left["archive"] == right["archive"] and left["path"] != right["path"]
    print("One archive, two peer instances", left["id"], right["id"])
    companion_demo(store, binary, trace, project, seen)
    if inputs(ROOT) != inputs(store.root / "source"):
        raise RuntimeError("release inputs changed during demo")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("run without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="store-test-") as folder:
        demo(LocalStore(Path(folder)))
    print("Demo passed. Removed the disposable store and fixture worktrees.")
