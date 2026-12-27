"""Private counterfactual. Hold both split stages fixed and key consumers on A's source too."""
from pathlib import Path
import re

from fixture import HERE
from ts_fixture import identity

PIN = ('providerKey = builtins.hashString "sha256" (builtins.toJSON '
       '(subset (k: builtins.match "packages/package-a/src/.+" k != null)));')


def key_by_source(store):
    store.validate()
    bridge = store.path / "driver/share/clot/tree.nix"
    entry = bridge.read_text()
    original, = re.findall(r"trees = import (/nix/store/\S+-tree.nix) tools", entry)
    route = f"trees = import {original} tools"
    text = (HERE / "tree.nix").read_text()
    assert text == Path(original).read_text() and "providerKey" not in text
    scope = "compile = id: stage:"
    arg = "packet = packet projected;"
    assert text.count(scope) == text.count(arg) == entry.count(route) == 1
    body = text.replace(scope, PIN + "\n        " + scope).replace(arg, arg + "\n            inherit providerKey;")
    with bridge.with_name("by-source.nix").open("x") as out:
        out.write(body)
    bridge.write_text(entry.replace(route, "trees = import ./by-source.nix tools"))


def verify_keys(batch, initial, locations, derivations):
    def check(files, outputs):
        sources = {k: v.decode() for k, v in files.items() if k.startswith("packages/package-a/src/")}
        assert sources
        marker = f'("providerKey","{identity(sources)}")'.encode()
        for reader in batch.readers:
            drv = Path(derivations[outputs["compile:" + reader]])
            assert drv.name.endswith("-clot-ts-compile-" + reader + ".drv")
            assert marker in drv.read_bytes()

    check(batch.base, initial)
    for branch, row in locations.items():
        check(batch.cases[branch][1], row)
