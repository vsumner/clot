import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from trials import BLOCK, DAEMON


TRACE = """
import json, sys, time
from collections import defaultdict
from functools import wraps
from pathlib import Path
tool = Path(sys.argv[1])
sys.path.insert(0, str(tool.parent))
import host, group_install
events = defaultdict(list)
def watch(namespace, name):
    original = getattr(namespace, name)
    @wraps(original)
    def measured(*args, **kwargs):
        label = name
        if name == "command":
            argv = [str(item) for item in args[0]]
            label = Path(argv[0]).name
            if label == "nix":
                label += " " + argv[argv.index("--offline") - 1]
            elif label == "select":
                label += " " + argv[1]
        begin = time.monotonic_ns()
        try:
            return original(*args, **kwargs)
        finally:
            events[label].append((begin, time.monotonic_ns()))
    setattr(namespace, name, measured)
for key in ("command", "capture", "archives", "check_bindings", "admitted", "publish", "verify", "admit"):
    watch(host, key)
    if hasattr(group_install, key):
        setattr(group_install, key, getattr(host, key))
for key in ("verify_all", "realize_many", "compile_checkouts"):
    watch(group_install, key)
watch(host.Checkout, "confirm")
if "--live" in sys.argv:
    import projection
    for key in ("inspect_view", "aliases", "prepare", "install", "stage", "confirm"):
        watch(projection.LiveCheckout, key)
    for key in ("check_contents", "retire"):
        watch(projection, key)
result = json.loads(host.main(sys.argv[2:]))
summary = {k: dict(calls=len(ts), sumMs=round(sum(b-a for a, b in ts)/1e6, 3),
                   spanMs=round((max(b for a, b in ts)-min(a for a, b in ts))/1e6, 3))
           for k, ts in events.items()}
print(json.dumps(dict(result=result, spans=summary)))
"""


def trace_archives(cli, folder):
    entry = cli.parents[1] / "share/clot/tree.nix"
    text = entry.read_text()
    recipe, = re.findall(r"tree = import (/nix/store/\S+-tree.nix) tools", text)
    source = Path(recipe).read_text()
    needle = 'value = if builtins.hashFile "sha512"'
    assert source.count(needle) == 1
    source = source.replace(needle, 'value = builtins.trace (if vendor then "clot-vendor" else "clot-registry") '
                                   '(if builtins.hashFile "sha512"').replace("else stored;", "else stored);")
    folder.chmod(0o700)
    (folder / "observed.nix").write_text(source)
    if entry.is_symlink():
        assert entry.parent.is_relative_to(folder)
        entry.parent.chmod(0o700)
        entry.unlink()
    entry.write_text(text.replace(recipe, str(folder / "observed.nix")))


def profile(study, source, start, plain_driver):
    from branches import revision
    from trials import inventory

    samples = {}
    size = len(study.names)
    for arm in ("plain", "batch"):
        folder = study.folder / ("observed-" + arm)
        if arm == "plain":
            cli = plain_driver(study.cli, folder)
        else:
            shutil.copytree(study.cli.parents[1], folder, symlinks=True)
            cli = folder / "bin/clot"
        trace_archives(cli, folder)
        states = study.state("profile", arm)
        run = states[study.names[0]]
        run.cli = cli
        for phase in ("admit", "fresh", "repeat"):
            if phase == "fresh":
                study.release(states)
            prefix = DAEMON if phase == "admit" else BLOCK
            mirror = ["--mirror", study.fixture / "mirror"] if phase == "admit" else []
            args = [*prefix, sys.executable, "-ISB", "-c", TRACE, cli, "install-many", *mirror,
                    *(study.projects[n][0] / "app" for n in study.names)]
            proc = subprocess.run(args, capture_output=True, timeout=240, env=run.env, check=True)
            data = json.loads(proc.stdout)
            results = data["result"]["installs"]
            assert len(results) == size
            for name, record in zip(study.names, results, strict=True):
                assert record["target"] == study.records[name]["target"] and record["changed"] == (phase != "repeat")
                anchor = run.roots / record["target"]["root"]
                assert os.path.samestat(anchor.lstat(), (study.projects[name][0] / "app/node_modules").lstat())
            spans = data["spans"]
            assert spans["select compile-many"]["calls"] == 1 and spans["publish"]["calls"] == size
            assert spans["confirm"]["calls"] == size
            archives = {name: proc.stderr.count(("trace: clot-" + name).encode()) for name in ("registry", "vendor")}
            if phase == "admit":
                assert all(spans[key]["calls"] == 1 for key in ("nix build", "nix store", "nix path-info"))
                assert spans["nix-store"]["calls"] == size and spans["verify"]["calls"] == size
                assert archives["vendor"] == 5 * size and archives["registry"] > 0
            else:
                assert not any(k.startswith("nix") for k in spans) and not any(archives.values())
            samples[arm + "-" + phase] = dict(spans=spans, archives=archives)
        study.release(states)
    assert source == revision()
    return dict(schema=1, source=source, cli=str(study.cli), start=start, end=inventory(), size=size, samples=samples)
