import argparse
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace

from fixture import ROOT
from linked import git
from live_checks import call
from live_native import CONSUMERS, LOCK
from live_observe import observe, profile, stamp, values, workers
from live_results import qualify, read, store
from live_worktrees import parallel
from reference import sha


def inspect(work, selected=None):
    full = read(100)
    counts = qualify(full, full, 100)
    work = work.absolute()
    assert work.resolve(strict=True) == work and work.parent == ROOT / ".lab/portable"
    assert re.fullmatch(r"live-[a-z0-9_]+\.noindex", work.name)
    assert (work / "roots").resolve(strict=True) == work / "roots"
    cli = (work / "review-tools/clot/bin/clot").resolve(strict=True)
    assert str(cli) in {full["cli"], read("confirmation")["trials"]["cli"]}
    cases = full["cases"]
    if selected:
        if selected not in cases:
            raise ValueError("choose work-001 through work-100")
        cases = {selected: cases[selected]}
    check = store(full)
    env = dict(PATH=os.environ["PATH"], HOME=str(work.parent / "home"), CLOT_ROOTS=str(work / "roots"),
               TMPDIR=str(work.parent), NIX_REMOTE="daemon", NIX_USER_CONF_FILES="/dev/null", LC_ALL="C",
               NIX_CONFIG="experimental-features = nix-command\nallow-import-from-derivation = false\n"
                          "substituters =\nbuilders =\naccept-flake-config = false")
    run = SimpleNamespace(cli=cli, env=env)

    def proof(key):
        project, case = work / key, cases[key]
        assert project.resolve(strict=True) == project
        assert git(project, "rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines() == [case["head"], case["tree"]]
        assert git(project, "branch", "--show-current").decode() == key
        assert git(project, "rev-parse", "--path-format=absolute", "--git-common-dir") == os.fsencode(work / "main/.git")
        assert git(project, "status", "--porcelain") == b"M reader/index.js"
        assert sha((project / LOCK).read_bytes()) == case["lock"]
        actual = call(run, "proof", project, "--live")
        assert actual["target"] == case["live"] and stamp(actual["observed"]) == case["edited"]
        for owner in CONSUMERS:
            pin = "pin-" + owner
            assert actual["outputs"][pin] == case["outputs"][pin]
        frozen = project / ".clot-ci"
        assert frozen.resolve(strict=True) == Path(case["outputs"]["root"])
        assert os.path.samestat(frozen.lstat(), (work / "roots" / case["frozen"]["root"]).lstat())
        call(run, "proof", project, "--frozen", fast=True, reject="admission")

    parallel(proof, cases)
    apps = {key: work / key / "app" for key in cases}
    apps.update({key + "-ci": work / key / ".clot-ci/@zone/app" for key in cases})
    options = dict(profile(i) for i in range(100))
    observed = observe(apps)
    answers = {"live": {}, "frozen": {}}
    for row in observed["rows"]:
        name = row["key"]
        key = name.removesuffix("-ci")
        ci = name != key
        assert row["values"] == values(key, options[key], "base" if ci else "refresh")
        assert row["pins"] == {owner: cases[key]["outputs"]["pin-" + owner] for owner in CONSUMERS}
        answers["frozen" if ci else "live"][key] = row["values"]
    identity = workers(apps)
    paths = 2 if selected else counts["providers"]
    readers = 4 if selected else counts["frozen"] + counts["live"]
    assert observed["readers"] == readers and observed["providers"] == paths
    assert identity == dict(workers=len(apps), loads=len(apps) * 2, paths=paths,
                            sharedCacheHits=len(apps) * 2 - paths, workerCacheHits=0)
    result = dict(verified=check, checkouts=len(cases), readers=readers, identity=identity)
    if selected:
        result.update(case=selected, direct=cases[selected]["anchor"],
                      live=answers["live"][selected], frozen=answers["frozen"][selected])
    else:
        for mode, rows in answers.items():
            assert stamp(rows) == full["observed"]["refresh"][mode]["digest"]
    return result


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description="Verify and load the exact synthetic review worktrees")
    parser.add_argument("work", type=Path)
    parser.add_argument("branch", nargs="?")
    args = parser.parse_args()
    print(json.dumps(inspect(args.work, args.branch), indent=2))
