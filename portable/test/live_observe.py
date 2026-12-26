"""Independent Node observation of all roots in one CommonJS cache."""
import json
import os
from pathlib import Path
import subprocess

from live_native import CONSUMERS, PATH, TOOLS, expected
from reference import sha
from trials import BLOCK

LOAD = r"""
const fs = require("node:fs")
const path = require("node:path")
const assert = require("node:assert/strict")
const {createRequire} = require("node:module")
const {apps, reverse} = JSON.parse(fs.readFileSync(0, "utf8"))
const instances = new Set(), providers = new Set(), files = new Set()
const order = reverse ? ["binding", "lib"] : ["lib", "binding"]
const rows = []
if (reverse) apps.reverse()
for (const {folder, key} of apps) {
    const app = fs.realpathSync(folder)
    const read = createRequire(path.join(app, "index.js"))
    const values = {}, loaded = {}, pins = {}, locations = {}
    for (const name of order) {
        const id = "@zone/" + name
        const consumer = createRequire(read.resolve(id))
        const origin = consumer.resolve("reader")
        const reader = createRequire(origin)
        const provider = consumer.resolve("provider")
        const value = read(id)
        assert.equal(reader.resolve("provider"), provider)
        assert.equal(value.own, consumer("provider"))
        assert.equal(value.reader, consumer("reader"))
        assert.equal(value.reader.peer, reader("provider"))
        instances.add(value.reader)
        providers.add(provider)
        files.add(origin)
        loaded[name] = value
        values[name] = {own:value.own, peer:value.reader.peer, edit:value.reader.edit}
        pins[name] = path.dirname(provider)
        locations[name] = origin
    }
    const actual = read("./")
    assert.equal(actual[0], loaded.lib)
    assert.equal(actual[1], loaded.binding)
    values.sameReader = actual[0].reader === actual[1].reader
    rows.push({key, values, pins, locations})
}
assert.equal(files.size, instances.size)
if (reverse) rows.reverse()
console.log(JSON.stringify({rows, readers:instances.size, providers:providers.size}))
"""


def stamp(data):
    return sha(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())


def observe(apps):
    entries = [dict(key=key, folder=str(folder)) for key, folder in apps.items()]

    def run(reverse):
        return json.loads(subprocess.check_output(
            [*BLOCK, TOOLS / "node", "-e", LOAD], env=dict(HOME="/dev/null", PATH=PATH),
            input=json.dumps(dict(apps=entries, reverse=reverse)).encode(), timeout=60))

    forward = run(False)
    assert forward == run(True)
    assert list(apps) == [r["key"] for r in forward["rows"]]
    return forward


def workers(apps):
    jobs = [dict(key=key, app=str(app)) for key, app in apps.items()]
    probe = Path(__file__).with_name("live_workers.cjs")
    data = subprocess.check_output([*BLOCK, TOOLS / "node", probe], env=dict(HOME="/dev/null", PATH=PATH),
                                   input=json.dumps(jobs).encode(), timeout=120)
    return json.loads(data)


def profile(i):
    row, col = divmod(i, 10)
    pair = 100 + col, 200 + (row + col) % 10
    anchor = CONSUMERS[(3 * col + row) % 4 // 2]
    return f"work-{i + 1:03}", dict(patch=pair, anchor=anchor)


def values(key, options, phase):
    if phase == "base":
        return expected(**options)
    if phase == "write":
        return expected(key + "-write", **options)
    return expected(key + "-save", stale=key + "-write" if phase == "replace" else None, **options)


def verify(apps, options, phase, *, frozen=False, pins=None):
    observed = observe(apps)
    if not frozen:
        assert observed["readers"] == 2 * len(apps)
    sources = {}
    answers = {}
    for row in observed["rows"]:
        key = row["key"]
        content = values(key, options[key], phase)
        assert row["values"] == content, (phase, key, row["values"], content)
        answers[key] = content
        if pins:
            assert row["pins"] == pins[key]
        if frozen:
            assert all(path.startswith("/nix/store/") for path in row["locations"].values())
            continue
        source = apps[key].parent / "reader/index.js"
        ident = source.stat()
        sources[key] = ident.st_dev, ident.st_ino
        for name, path in row["locations"].items():
            direct = options[key]["anchor"] == name
            assert (str(source) == path) == direct
            assert os.path.samefile(source, path) == (direct or phase != "replace")
    assert len(set(sources.values())) == len(sources)
    return dict(readers=observed["readers"], providers=observed["providers"], digest=stamp(answers))
