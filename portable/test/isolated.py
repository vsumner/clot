"""Run the linked-project interruption test with real collection in a fresh private store."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, urlsplit

from fixture import HERE, ROOT, expected as selected_packages, host, sri
from retention import check
from zones import Experiment, behavior
import zones_reference as npm


def output_count():
    return 10 + len(selected_packages(host()))


def runtime_root(pid, fd):
    if host() == "x86_64-linux":
        return f"/proc/{pid}/fd/{fd}"
    return f"{{libproc/{pid}/fd/{fd}}}"


class Scratch:
    def __init__(self, tmp, keep=True):
        self.path = tmp
        self.dirs = {k: str(tmp / k) for k in ("store", "state", "log")}
        self.uri = "local?" + "&".join(f"{k}={v}" for k, v in self.dirs.items())
        self.marker = tmp / "created-by-test"
        self.marker.write_text(self.uri)
        (tmp / "conf").mkdir()
        (tmp / "home").mkdir()
        self.env = dict(PATH=os.environ["PATH"], HOME=str(tmp / "home"), TMPDIR=str(tmp),
                        LC_ALL="C", NIX_USER_CONF_FILES="/dev/null", NIX_CONF_DIR=str(tmp / "conf"),
                        NIX_STORE_DIR=self.dirs["store"], NIX_STATE_DIR=self.dirs["state"],
                        NIX_LOG_DIR=self.dirs["log"], NIX_REMOTE=self.uri,
                        NIX_CONFIG="sandbox = false\nbuild-users-group =\nsubstituters =\nbuilders =\n"
                                   "experimental-features = nix-command\nallow-import-from-derivation = false\n"
                                   "keep-outputs = false\nkeep-derivations = " + ("true" if keep else "false"))
        self.validate()

    def command(self, tool, *args):
        return subprocess.check_output([tool, "--store", self.uri, *args], cwd=self.path,
                                       env=self.env, text=True, timeout=90).strip()

    def validate(self):
        if (self.path.parent != ROOT or not self.path.name.startswith("zone-gc-")
                or self.path != self.path.resolve(strict=True) or self.marker.is_symlink()
                or self.marker.read_text() != self.uri or self.env["NIX_REMOTE"] != self.uri
                or self.env["NIX_STATE_DIR"] != str(self.path / "state")
                or self.env["NIX_STORE_DIR"] != str(self.path / "store")
                or any(Path(v) != self.path / k or Path(v).resolve() != Path(v) for k, v in self.dirs.items())):
            raise RuntimeError("refusing any store outside this disposable project directory")
        url = urlsplit(json.loads(self.command("nix", "store", "info", "--offline", "--json"))["url"])
        logical = self.command("nix", "eval", "--offline", "--raw", "--expr", "builtins.storeDir")
        db = self.path / "state/db/db.sqlite"
        if (url.scheme != "local" or url.path or url.netloc or dict(parse_qsl(url.query)) != self.dirs
                or logical != self.dirs["store"] or not db.is_file() or db.resolve(strict=True) != db):
            raise RuntimeError("wrong Nix database or physical store")

    def collect(self, live, gone):
        self.validate()
        if not live | gone or any(Path(p).parent != self.path / "store" for p in live | gone):
            raise RuntimeError("non-local collection targets")
        deadline = time.monotonic() + 20
        while True:
            self.validate()
            dead = set(self.command("nix-store", "--gc", "--print-dead").splitlines())
            assert not live & dead, "a leased output became collectible"
            pending = {p for p in gone if os.path.lexists(p)}
            if pending <= dead:
                self.validate()
                self.command("nix-store", "--gc")
                pending = {p for p in gone if os.path.lexists(p)}
                if not pending:
                    break
            # A runtime root can outlive its last named lease briefly.
            for item in pending - dead:
                roots = self.command("nix-store", "--query", "--roots", item).splitlines()
                pattern = r"/proc/[0-9]+/fd/[0-9]+$" if host() == "x86_64-linux" else r"\{libproc/"
                assert all(re.match(pattern, r.split(" -> ")[0]) for r in roots), "unexpected root after lease release"
            assert time.monotonic() < deadline, "released paths still live in the isolated store"
            print(f"Rechecking {len(pending - dead)} temporarily held paths", file=sys.stderr)
            time.sleep(0.25)
        assert all(Path(p).is_dir() for p in live)

    def driver(self, cli, *, baseline=False):
        release = cli.resolve(strict=True).parents[1]
        assert release.parent == Path("/nix/store") and cli.resolve().name == "clot"
        original = release / "share/clot"
        driver = self.path / "driver"
        shutil.copytree(release / "bin", driver / "bin")
        share = driver / "share/clot"
        share.mkdir(parents=True)
        (share / "select").symlink_to((original / "select").resolve(strict=True))
        shutil.copy2(original / "policy.json", share / "policy.json")
        engine = json.loads((original / "engine.json").read_bytes())
        assert engine["system"] == host()
        (share / "engine.json").write_text(json.dumps({**engine, **self.dirs}))
        entry = (original / "tree.nix").read_text()
        pins, = re.findall(r"builtins.readFile (/nix/store/\S+-clot-tools.json)\)", entry)
        tools = {name: field["value"] for name, field in json.loads(Path(pins).read_bytes()).items()}
        assert Path(tools["builder"]).read_bytes() == (HERE / "build.py").read_bytes()
        assert Path(tools["peerSource"]).read_bytes() == (HERE / "zones/peer_source.py").read_bytes()
        assert Path(tools["publish"]).read_bytes() == (HERE / "zones/emit.py").read_bytes()
        assert Path(tools["tsBuilder"]).read_bytes() == (HERE / "zones/ts_build.py").read_bytes()
        tree, = re.findall(r"tree = import (/nix/store/\S+-tree.nix) tools", entry)
        if baseline:
            assert cli.resolve() == Path("/nix/store/wqx1v6xhgy5wlr4vk1wfh0g736cm0bg7-clot-portable/bin/clot")
            original_tree = "78db85a8f85b929ed3e9dcfad30a4afdc498193aa0631ead66cb3bfbbb4271f9"
            assert hashlib.sha256(Path(tree).read_bytes()).hexdigest() == original_tree
        else:
            assert Path(tree).read_bytes() == (HERE / "tree.nix").read_bytes()
            assert Path(tools["tsSplit"]).read_bytes() == (HERE / "zones/ts_split.py").read_bytes()
            assert Path(tools["tsNode"]).read_bytes() == (HERE / "zones/ts_node.py").read_bytes()
            assert tools["tsProfile"] == (HERE / "node16.json").read_text()
        # Only this scratch store lives outside /nix/store.
        unpack = Path(tools["builder"]).read_text()
        assert unpack.count('target.parent == Path("/nix/store")') == 1
        (share / "build.py").write_text(unpack.replace('target.parent == Path("/nix/store")',
                                                      'target.parent == out.parent'))
        tools["builder"] = str(share / "build.py")
        # Pinned host tools run by absolute path, outside the test store's dependency closure.
        (share / "pins").write_text(json.dumps(tools))
        entry = entry.replace("builtins.readFile " + pins, "builtins.readFile ./pins")
        entry = entry.replace("builtins.mapAttrs (_: v: builtins.appendContext v.value v.context) pins", "pins")
        assert "appendContext" not in entry
        (share / "tree.nix").write_text(entry)
        exp = Experiment(driver / "bin/clot", self.path)
        exp.env = dict(self.env, CLOT_ROOTS=str(exp.roots))
        return exp


def flat_bins(run):
    from differential import package, project

    policy = run.work / "policy.json"
    config = json.loads((HERE / "policy.json").read_bytes())
    config["requiredOptional"] = {system: [] for system in config["requiredOptional"]}
    policy.write_text(json.dumps(config))
    for label, name, fields in (("plain", "dep", {}), ("tool", "dep", {"bin": {"demo": "index.js"}}),
                                ("filtered", "dep", {"optionalDependencies": {"path": "1.0.0"}}),
                                ("builtin", "path", {})):
        work = run.work / label
        app = work / "app"
        mirror = app / "vendor"
        mirror.mkdir(parents=True)
        npm.archive(app, name, 0, **fields)
        data = (mirror / (name + ".tgz")).read_bytes()
        (mirror / (hashlib.sha512(data).hexdigest() + ".tgz")).write_bytes(data)
        manifest, lock = project(name=name)
        lock["packages"]["node_modules/" + name].update(fields, integrity=sri(data, "sha512"))
        if label == "filtered":
            other = "linux" if host() == "aarch64-darwin" else "darwin"
            lock["packages"]["node_modules/path"] = package("path", "1.0.0", optional=True, os=[other])
        (app / "package.json").write_text(json.dumps(manifest))
        (app / "package-lock.json").write_text(json.dumps(lock))
        if label == "builtin":
            args = [run.cli, "select", host(), app / "package.json", app / "package-lock.json", policy]
            result = subprocess.run(args, capture_output=True, env=run.env, timeout=15)
            assert result.returncode == 2 and not result.stdout and b"shadows a Node builtin" in result.stderr
            run.call(work, "install", mirror, policy, "--local", reject="shadows a Node builtin")
            run.call(work, "lock", mirror, policy, reject="shadows a Node builtin")
            assert not os.path.lexists(app / "node_modules") and not (app / "clot.lock").exists()
            continue
        installed = run.call(work, "install", mirror, policy, "--local")
        assert run.call(work, "proof", policy, "--local")["target"] == installed["target"]
        bins = app / "node_modules/.bin"
        assert {path.name for path in bins.iterdir()} == set(fields.get("bin", {}))
        if "bin" in fields:
            assert (bins / "demo").samefile(app / "node_modules/dep/index.js")
        if label == "plain":
            missing_lease(run, app, "activate", app, policy, "--local")
            assert run.call(work, "activate", policy, "--local", fast=True)["changed"]


def missing_lease(run, project, *args):
    from interruption import paused

    link = project / "node_modules"
    link.unlink(missing_ok=True)
    with paused(run, "publish", "return True", *args) as process:
        link.unlink()
        output, error = process.communicate(b"x", timeout=15)
        assert process.returncode == 2 and not output and b"lease changed" in error, (output, error)


def prune_retry(run):
    from interruption import paused
    from negatives import encode
    from reference import sha

    work = run.work / "prune"
    npm.generate(work)
    row = run.install(work)["target"]
    link = work / "app/node_modules"
    anchor = run.roots / row["root"]
    receipt, = run.roots.glob(".admission-*.json")
    saved = receipt.read_bytes()
    link.unlink()
    anchor.unlink()
    run.call(work, "proof", reject="no longer registered")
    receipt.write_bytes(b"{}")
    run.install(work, reject="payload")
    assert receipt.read_bytes() == b"{}" and not os.path.lexists(anchor)
    incomplete = json.loads(saved)
    del incomplete["payload"]["target"]["closure_sha256"]
    incomplete["sha256"] = sha(encode(incomplete["payload"]))
    receipt.write_bytes(encode(incomplete))
    run.install(work, reject="invalid local admission")
    assert receipt.read_bytes() == encode(incomplete) and not os.path.lexists(anchor)
    receipt.write_bytes(saved)
    assert run.install(work)["target"] == row
    assert os.path.samestat(link.lstat(), anchor.lstat())
    link.unlink()
    with paused(run, "prune", "for name in retiring:", "prune"):
        assert not receipt.exists() and anchor.is_symlink()
    assert run.install(work)["target"] == row
    assert run.call(work, "proof")["target"] == row
    assert not run.install(work, fast=True)["changed"]


def late_edit(run):
    from interruption import paused

    first, last = run.work / "first", run.work / "last"
    npm.generate(first)
    shutil.copytree(first, last)
    row = run.install(first)["target"]
    link = last / "app/node_modules"
    for edited, args in [(last, ("install", last / "app")),
                         (first, ("activate-many", "--tracked", first / "app", last / "app"))]:
        source = edited / "lib/index.js"
        before = source.read_bytes()
        with paused(run, "publish", "staged.replace(link)", *args) as process:
            source.write_bytes(before + b"\n")
            output, error = process.communicate(b"x", timeout=15)
            assert process.returncode == 2 and not output and b"rerun" in error, (output, error)
        assert link.resolve(strict=True).name == row["root"]
        run.call(edited, "proof", reject="no matching local admission")
        source.write_bytes(before)
        for work in (first, last):
            assert not run.install(work, fast=True)["changed"]
            assert run.call(work, "proof")["target"] == row
        link.unlink()
    missing_lease(run, last / "app", "install", last / "app", "--tracked")
    assert run.install(last, fast=True)["changed"]


def without_derivations(tmp, cli, fixture=None):
    scratch = Scratch(tmp, keep=False)
    run = scratch.driver(cli)
    source = tmp / "app-fixture"
    if fixture:
        import mixed

        expected = mixed.generate(fixture, source)
        options = ("--mirror", fixture / "mirror")
        registry = [source / "typescript/package.json", source / "typescript/package-lock.json",
                    source / "app/package-lock.json"]
        original = {path: path.read_bytes() for path in registry}
        for path, data in original.items():
            path.write_bytes(data.replace(b"zod", b"path"))
        run.call(source, "plan", reject="shadows a Node builtin")
        for path, data in original.items():
            path.write_bytes(data)
        swapped(run, source, fixture)
        assert not list(run.roots.iterdir()) and not os.path.lexists(source / "app/node_modules")
    else:
        npm.generate(source)
        options = ()
    initial = run.call(source, "install", "--tracked", *options)
    proof = run.call(source, "proof")
    assert proof["target"] == initial["target"] and len(proof["paths"]) == (output_count() if fixture else 5)
    if not fixture:
        expected = npm.observe(source)
    published = (source / "app/node_modules").lstat()
    drv = tmp / "store" / initial["target"]["drv"]
    assert drv.is_file()
    scratch.collect({p["path"] for p in proof["paths"]}, set())
    assert not drv.exists()
    if fixture:
        mixed.observe(fixture, source, expected)
    else:
        behavior(source, expected)
    assert not run.install(source, fast=True)["changed"]
    refused = subprocess.run([run.cli, "proof", source / "app"], env=run.env,
                             capture_output=True, timeout=60)
    assert refused.returncode == 2 and not refused.stdout and b"run a full install" in refused.stderr, refused
    restored = run.call(source, "install", "--nix", *options)
    assert not restored["changed"] and drv.is_file() and run.call(source, "proof") == proof
    assert restored["target"] == initial["target"]
    assert os.path.samestat(published, (source / "app/node_modules").lstat())
    return dict(node=expected, diagnostic=refused.stderr.decode().splitlines()[-1],
                proofRestored=True, linkUnchanged=True)


def swapped(run, project, fixture):
    """Change only a disposable expression. Both import names and Nix reference sets survive."""
    import re

    entry = run.cli.parents[1] / "share/clot/tree.nix"
    original = entry.read_text()
    definition, = re.findall(r"tree = import (/nix/store/\S+-tree.nix) tools", original)
    recipe = Path(definition).read_text()
    needle = 'path = toString outputs.${edge.target};'
    assert recipe.count(needle) == 1
    mutant = entry.with_name("swapped.nix")
    mutant.write_text(recipe.replace(needle, 'path = toString (if edge.target == "lib" then outputs.binding '
                                     'else if edge.target == "binding" then outputs.lib else outputs.${edge.target});'))
    try:
        entry.write_text(original.replace(definition, "./swapped.nix"))
        run.call(project, "install", "--nix", "--mirror", fixture / "mirror",
                 reject="producer manifest differs")
    finally:
        entry.write_text(original)


def named_holds(scratch, roots, live, released, size):
    """Check each retained output against Nix's own root listing before any collection."""
    scratch.validate()
    wanted = {path: set() for path in live | released}
    for app in live:
        if not app.endswith("-clot-zones-tree"):
            continue
        closure = scratch.command("nix-store", "--query", "--requisites", app).splitlines()
        assert len(closure) == size and set(closure) <= live
        for path in closure:
            wanted[path].add(str(roots / Path(app).name) + " -> " + app)
    assert {path for path, links in wanted.items() if links} == live
    mapping = {}
    for path, expected in wanted.items():
        observed = scratch.command("nix-store", "--query", "--roots", path).splitlines()
        named = {line for line in observed if not line.startswith(("{libproc/", "/proc/"))}
        assert named == expected, (path, named, expected)
        mapping[Path(path).name] = sorted(Path(line.split(" -> ")[1]).name for line in named)
    counts = [len(names) for names in mapping.values()]
    digest = hashlib.sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest()
    return dict(two=counts.count(2), one=counts.count(1), none=counts.count(0), sha256=digest)


def combined(cli, fixture, *, collect=True):
    import mixed
    from linked import Linked, replace_leaf, zone_files
    from retention import exercise

    mixed.prepare(fixture)
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as name:
        tmp = Path(name)
        scratch = Scratch(tmp)
        run = scratch.driver(cli)
        base, change = tmp / "base", tmp / "change"
        initial = mixed.generate(fixture, base)
        edited = mixed.generate(fixture, change, edit="lib")
        repo = Linked(base, zone_files(base))

        def observe(project, expected):
            return mixed.observe(fixture, project, expected)

        observations = []

        def inspect(live, gone):
            if not collect:
                observations.append(named_holds(scratch, run.roots, live, gone, count))
            if not live:
                scratch.validate()
                package, = (p for p in gone if "-clot-pkg-zod-" in p)
                with (Path(package) / "package.json").open("rb") as held:
                    roots = scratch.command("nix-store", "--query", "--roots", package).splitlines()
                    marker = runtime_root(os.getpid(), held.fileno())
                    assert marker in {r.split(" -> ")[0] for r in roots}, "missing test runtime hold"
                    if collect:
                        assert package not in scratch.command("nix-store", "--gc", "--print-dead").splitlines()

        count = output_count()
        def edit(project):
            replace_leaf(project, change, name="provider")

        report = exercise(run, scratch.collect if collect else None, repo, edit, initial, edited, observe,
                          count, 4, fixture / "mirror", inspect=inspect)
        report["runtimeHold"] = True
        if not collect:
            both = (count - 4, 8, 0)
            totals = [(item["two"], item["one"], item["none"]) for item in observations]
            assert totals == [both, both, (0, count, 4), (0, 0, count)]
            assert observations[0] == observations[1]
            report["namedRoots"] = dict(zip(report["checkpoints"], observations, strict=True))
            return report
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as name:
        report["recovery"] = without_derivations(Path(name), cli, fixture)
    return report


def peer_retention(tmp, cli):
    import peer_context as peer
    from linked import Linked, replace_leaf, zone_files

    scratch = Scratch(tmp, keep=False)
    run = scratch.driver(cli)
    base, edit = tmp / "old", tmp / "identical"
    _, old = peer.graph(base, 1)
    _, new = peer.graph(edit, 0)
    repo = Linked(base, zone_files(base))
    a, b = [repo.create(tmp / name) for name in ("first", "second")]
    initial = run.install(a, "--nix")
    before = run.call(a, "proof")
    assert before["target"] == initial["target"] == run.install(b, fast=True)["target"]
    link = b / "app/node_modules"
    held = link.lstat()
    replace_leaf(b, edit, "binding", "provider")

    # Only the disposable store's prepared expression sees the broken binding.
    entry = run.cli.parents[1] / "share/clot/tree.nix"
    original = entry.read_text()
    definition, = re.findall(r"tree = import (/nix/store/\S+-tree.nix) tools", original)
    recipe = Path(definition).read_text()
    assert recipe.count("bindingOwner = zone.id;") == 1
    mutant = entry.with_name("collapsed.nix")
    mutant.write_text(recipe.replace("bindingOwner = zone.id;", 'bindingOwner = "collapsed";'))
    previous = {f.name: f.lstat().st_ino for f in run.roots.iterdir()}
    try:
        entry.write_text(original.replace(definition, "./collapsed.nix"))
        run.install(b, "--nix", reject="peer instance shared across owners")
        assert os.path.samestat(held, link.lstat())
        assert {f.name: f.lstat().st_ino for f in run.roots.iterdir()} == previous
        peer.resolve(b, old)
    finally:
        entry.write_text(original)

    changed = run.install(b, "--nix")
    after = run.call(b, "proof")
    assert changed["changed"] and after["target"] == changed["target"]
    first, second = [{row["path"] for row in proof["paths"]} for proof in (before, after)]
    assert len(first) == len(second) == 7 and len(first & second) == 3
    source, = (tmp / "store").glob("*-clot-peer-source-reader-1.0.0")
    scratch.collect(first | second, {str(source)})
    for tree, expected in ((a, old), (b, new)):
        assert not run.install(tree, fast=True)["changed"]
        peer.resolve(tree, expected)
    assert not source.exists()
    for project, retained, released, result in ((b, first, second - first, changed), (a, set(), first, initial)):
        (project / "app/node_modules").unlink()
        pruned = json.loads(subprocess.check_output([run.cli, "prune"], env=run.env, timeout=30))
        assert pruned == dict(unregistered=[result["target"]["root"]])
        scratch.collect(retained, released)
        if retained:
            peer.resolve(a, old)
    assert not list(run.roots.iterdir())
    return dict(before=old, after=new, shared=len(first & second), live=len(first | second),
                collapsedRefused=True, sourceReclaimed=True)


if __name__ == "__main__":
    if not __debug__ or host() != "aarch64-darwin" or len(sys.argv) != 2:
        raise SystemExit("run isolated.py CLOT_ZONES on Apple Silicon macOS without -O")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as name:
        local = Scratch(Path(name))
        result = check(local.driver(Path(sys.argv[1])), local.collect)
    from group_retention import prune_race
    for exercise in (flat_bins, prune_retry, prune_race, late_edit):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as name:
            exercise(Scratch(Path(name)).driver(Path(sys.argv[1])))
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as name:
        result["dropDerivations"] = without_derivations(Path(name), Path(sys.argv[1]))
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="zone-gc-", suffix=".noindex") as name:
        result["peerControl"] = peer_retention(Path(name), Path(sys.argv[1]))
    print(json.dumps(result, indent=2))
