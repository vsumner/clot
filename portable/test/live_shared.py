"""Exercise the case where every checkout starts with identical live and frozen Nix objects."""
import os
import sys

from branches import revision
from linked import Linked, git, zone_files
from live_checks import call
import live_native as native
from live_observe import observe, profile, stamp, values
from live_pair import save
from live_results import read
from reference import sha
from zones import Experiment


def shared(cli, work, scratch, size):
    source = revision()
    run = Experiment(cli, work)
    name, options = profile(0)
    case = read(100)["cases"][name]
    base = work / "main"
    lock = native.seed(base, scratch / "store", **options)
    assert sha(lock) == case["lock"]
    (base / ".gitignore").write_text("node_modules\n/.clot-ci\n")
    repo = Linked(base, zone_files(base))
    names = [profile(i)[0] for i in range(size)]
    projects = {k: repo.create(work / k, branch=k) for k in names}
    head = git(base, "rev-parse", "HEAD").decode()
    assert git(base, "rev-parse", "HEAD^{tree}").decode() == case["tree"]
    for key, folder in projects.items():
        assert git(folder, "rev-parse", "HEAD").decode() == head
        assert git(folder, "branch", "--show-current").decode() == key
    assert len({(p / "reader/index.js").stat().st_ino for p in projects.values()}) == size

    for mode in ("live", "frozen"):
        receipts = call(run, "install-many", "--" + mode, *projects.values())["installs"]
        assert len(receipts) == size and all(r["target"] == case[mode] and r["changed"] for r in receipts)
    roots = {mode: run.roots / case[mode]["root"] for mode in ("live", "frozen")}
    pins = {k: case["outputs"]["pin-" + k] for k in native.CONSUMERS}
    apps, phases, selectors = {}, {}, {}
    for key, folder in projects.items():
        apps[key] = folder / "app"
        apps[key + "-ci"] = folder / ".clot-ci/@zone/app"
        phases[key] = "base"
        selectors[key] = os.readlink(folder / "node_modules")
    assert len(set(selectors.values())) == size
    samples = []
    chosen = names[size // 2]

    def inspect(replacement=None):
        fork = chosen if replacement else None
        result = observe(apps)
        assert result["providers"] == 2 and result["readers"] == 2 * (size + 1 + int(fork is not None))
        answers = {}
        for row in result["rows"]:
            label = row["key"]
            key = label.removesuffix("-ci")
            frozen = key != label
            phase = "base" if frozen and key != fork else phases[key]
            assert row["pins"] == pins and row["values"] == values(key, options, phase), label
            answers[label] = row["values"]
            locations = row["locations"]
            project = projects[key]
            if frozen:
                outputs = replacement["outputs"] if key == fork else case["outputs"]
                assert locations == dict(lib=outputs["reader"] + "/index.js",
                                         binding=outputs["ctx-binding"] + "/index.js")
                anchor = run.roots / replacement["target"]["root"] if key == fork else roots["frozen"]
                assert os.path.samestat((project / ".clot-ci").lstat(), anchor.lstat())
            else:
                gen = (project / "node_modules").resolve(strict=True).parent
                local = project / "reader/index.js"
                injected = gen / "copies/ctx-binding/index.js"
                assert locations == dict(lib=str(local), binding=str(injected))
                assert local.samefile(injected) == (phase != "replace")
                assert os.path.samestat((gen / "lease").lstat(), roots["live"].lstat())
                assert os.readlink(project / "node_modules") == selectors[key]
        samples.append(stamp(answers))
        assert roots["live"].lstat().st_nlink == size + 1
        assert roots["frozen"].lstat().st_nlink == size + 1 - int(fork is not None)

    inspect()
    for phase, order in (("write", names), ("replace", reversed(names)),
                         ("refresh", (names[i * 17 % size] for i in range(size)))):
        for key in order:
            root = projects[key]
            path = root / "reader/index.js"
            if phase == "write":
                native.edit(path, key + "-write")
            elif phase == "replace":
                save(path, key + "-save")
            else:
                call(run, "proof", root, "--live", fast=True, reject="refresh")
                row = call(run, "install", root, "--live", fast=True)
                assert row["route"] == "tracked" and row["changed"] and row["target"] == case["live"]
                changed = os.readlink(root / "node_modules")
                assert changed != selectors[key]
                selectors[key] = changed
            phases[key] = phase
            inspect()
        assert set(phases.values()) == {phase}
        print(f"Checked every app in both orders after each of {size} {phase} operations.", file=sys.stderr)

    root = projects[chosen]
    pin = ("--expect", case["frozen"]["root"])
    call(run, "install", root, "--frozen", *pin, reject="differs")
    assert os.path.samestat((root / ".clot-ci").lstat(), roots["frozen"].lstat())
    changed = call(run, "install", root, "--frozen")
    proof = call(run, "proof", root, "--frozen")
    assert changed["target"] == proof["target"] != case["frozen"]
    assert proof["outputs"].keys() == case["outputs"].keys()
    kept = {k for k, path in proof["outputs"].items() if path == case["outputs"][k]}
    assert kept == {"pin-lib", "pin-binding"}
    inspect(proof)
    native.edit(root / "reader/index.js", "base")
    phases[chosen] = "base"
    restored = call(run, "install", root, "--frozen", *pin, fast=True)
    assert restored["route"] == "tracked" and restored["changed"] and restored["target"] == case["frozen"]
    assert call(run, "proof", root, "--frozen")["target"] == case["frozen"]
    assert call(run, "prune", fast=True)["unregistered"] == [changed["target"]["root"]]
    inspect()
    assert all((p / native.LOCK).read_bytes() == lock for p in projects.values())
    assert {p for p in run.roots.iterdir() if p.is_symlink()} == set(roots.values())
    assert revision() == source
    return dict(schema=1, source=source, cli=str(cli), size=size, head=head, tree=case["tree"], lock=case["lock"],
                live=case["live"], frozen=case["frozen"], fork=chosen, changed=changed["target"],
                kept=sorted(kept), samples=samples)
