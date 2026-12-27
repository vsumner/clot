"""Optional diagnostics applied only to the verified disposable Nix driver."""
import json
import math
from pathlib import Path
import re

from depth_paths import CLOSURE
from fixture import HERE
from ts_fixture import identity, sha

CLOCK = """
    import resource
    import time
    previous = resource.getrusage(resource.RUSAGE_CHILDREN)
    begin = time.monotonic_ns()
"""
DONE = """
    end = time.monotonic_ns()
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = used.ru_utime + used.ru_stime - previous.ru_utime - previous.ru_stime
    print("CLOT-COMPILE " + json.dumps(dict(project=owner, output=out.name, start=begin,
          ms=round((end - begin) / 1e6, 3), cpuMs=round(1000 * cpu, 3), exit=built.returncode)),
          file=sys.stderr, flush=True)
"""


def trace_compiler(store):
    store.validate()
    share = store.path / "driver/share/clot"
    pins = json.loads((share / "pins").read_bytes())
    data = Path(pins["tsNode"]).read_text()
    assert data == (HERE / "zones/ts_node.py").read_text()
    before, after = "    built = subprocess.run(", "    if built.returncode:"
    assert data.count(before) == data.count(after) == 1
    traced = share / "trace-tsc.py"
    traced.write_text(data.replace(before, CLOCK + before).replace(after, DONE + after))
    (share / "pins").write_text(json.dumps(dict(pins, tsNode=str(traced))))


def timings(store, expected):
    records = {}
    for path in (store.path / "log/drvs").glob("*/*.drv"):
        for line in path.read_bytes().splitlines():
            if line.startswith(b"CLOT-COMPILE "):
                row = json.loads(line.removeprefix(b"CLOT-COMPILE "))
                out = str(store.path / "store" / row["output"])
                assert out in expected and out not in records
                assert path.parent.name + path.name == Path(expected[out]).name
                assert row["exit"] == 0 and type(row["start"]) is int and row["start"] > 0
                assert all(math.isfinite(row[k]) and row[k] > 0 for k in ("ms", "cpuMs"))
                label = row["output"].partition("-")[2]
                assert label in {"clot-zone-" + row["project"], "clot-ts-compile-" + row["project"]}
                records[out] = row
    assert records.keys() == expected.keys()
    return list(records.values())


def force_source(store, force):
    store.validate()
    assert force in ("heavy", "light", "all")
    bridge = store.path / "driver/share/clot/tree.nix"
    entry = bridge.read_text()
    pin, = re.findall(r"trees = import (/nix/store/\S+-tree.nix) tools", entry)
    text = (HERE / "tree.nix").read_text()
    assert Path(pin).read_text() == text and entry.count(pin) == 3 and "providerKey" not in text
    scope = 'build "clot-ts-compile-${id}" splitScript "compile" (toolInputs // {'
    assert text.count(scope) == 1
    condition = "true" if force == "all" else 'id == "' + force + '"'
    extra = """(if FORCE then {
            providerKey = builtins.hashString "sha256" (builtins.toJSON
              (builtins.mapAttrs (_: v: builtins.hashString "sha256" v) (subset (k: builtins.any
                (p: builtins.match "packages/${p}/src/.+" k != null) stage.providers))));
          } else {}) // {""".replace("FORCE", condition)
    with bridge.with_name("by-source.nix").open("x") as out:
        out.write(text.replace(scope, scope[:-1] + extra))
    bridge.write_text(entry.replace(pin, "./by-source.nix"))


def source_key(files, name):
    keys = {k: sha(v) for k, v in files.items() if k.endswith(".ts") and k.split("/")[1] in CLOSURE[name]}
    assert keys
    return identity(keys)


def confirm_keys(batch, initial, locations, derivations, force):
    verified = set()
    for files, paths in [(batch.base, initial), *((batch.cases[k][1], v) for k, v in locations.items())]:
        for name in batch.members:
            if not CLOSURE[name]:
                continue
            artifact = paths["compile:" + name]
            drv = Path(derivations[artifact])
            assert drv.name.endswith("-clot-ts-compile-" + name + ".drv")
            data = drv.read_bytes()
            if force in (name, "all"):
                key = source_key(files, name)
                assert f'("providerKey","{key}")'.encode() in data
                verified.add(artifact)
            else:
                assert b"providerKey" not in data
    return len(verified)
