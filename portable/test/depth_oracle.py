"""Diff the two frozen pnpm builds and probe their emitted modules independently."""
import json
from pathlib import Path
import subprocess

from depth_fixture import LOCK, PACKAGES, REV, identifier
from depth_native import Native, build
from trials import BLOCK
from ts_fixture import TOOLS, emitted, identity, invoke, sha, unmodified, write
from ts_worktrees import parallel

PROBE = Path(__file__).with_name("depth_probe.cjs").resolve()
ORIGINAL = "5dda2add4be1dede08d493ae1c0e177330b6782b0533c912c7f5c9fddfabfeaf"


def observation(root, probe, *, raw=False, types=True, uneven=False):
    compiler = (root / "node_modules/typescript").resolve(strict=True)
    return dict(root=str(root), compiler=str(compiler), raw=raw, types=types, uneven=uneven, **probe)


def execute(work, env, rows, reject=None):
    p = subprocess.run([*BLOCK, TOOLS / "node", PROBE], cwd=work, env=env, input=json.dumps(rows).encode(),
                       capture_output=True, timeout=120)
    if reject:
        assert p.returncode == 1 and reject.encode() in p.stderr and not p.stdout, p.stderr[-1200:]
        return
    assert not p.returncode, p.stderr[-1500:]
    out = json.loads(p.stdout)
    for entry, row in zip(rows, out, strict=True):
        x, y = 11 + entry.get("middle", 0), 37 + entry.get("outer", 0)
        assert row == dict(plain=[11, y], offset=[x, y + 5 + entry.get("leaf", 0)],
                           typed=entry["types"], strategy=entry.get("strategy", ""), terminals=2 if entry["uneven"] else 0)
    return out


def inspect(work, env, rows):
    def chunk(i):
        return execute(work, env, rows[i:i + 8])

    results = [row for group in parallel(chunk, range(0, len(rows), 8)) for row in group]
    return dict(count=len(results), typed=sum(r["typed"] for r in results), observations=identity(results),
                terminals=sum(r["terminals"] for r in results))


def changes(kind):
    name = {"leaf": "utils/dist/index", "types": "utils/dist/index",
            "middle": "core/dist/middleware/offset", "outer": "dom/dist/index"}[kind]
    extensions = [".d.ts", ".d.ts.map"] if kind == "types" else [".js", ".js.map"]
    if kind == "leaf":
        extensions.append(".d.ts.map")
    return {"packages/" + name + ext for ext in extensions}


def redirects(work, env, first, second):
    invoke(work, [TOOLS / "node", PROBE.with_name("depth_redirect.cjs"), first, second], env)


def controls(work, native, batch):
    root = work / "base"
    execute(work, native.env, [observation(root, {"leaf": 1})], reject="ERR_ASSERTION")
    execute(work, native.env, [observation(root, {"strategy": "stale"})], reject="Assignment diagnostics [positive=TS2322,negative=TS2322]")
    files = dict(batch.base)
    key = "packages/core/package.json"
    files[key] = files[key].replace(b"workspace:^", b"workspace:*")
    invalid = write(work / "stale", files)
    invoke(invalid, [*native.args, "--offline"], native.env, failure="ERR_PNPM_OUTDATED_LOCKFILE")
    unmodified(invalid, files)


def native_control(batch, work):
    native = Native(work, batch.base, batch.archives)

    def pair(item):
        key, files, expected = item
        direct = write(work / key, files)
        native.install(direct, files, batch.edges)
        build(direct, native.env)
        unmodified(direct, files)
        full = emitted(direct, batch.members)
        public = work / ("raw-" + key)
        filtered = native.filtered(public, batch.raw, files)
        assert {k: v for k, v in full.items() if k.split("/")[1] in PACKAGES} == filtered
        assert len(filtered) == 176
        if batch.uneven:
            assert len(full) == 184
            for ext in (".js", ".js.map"):
                assert full["packages/light/dist/index" + ext] == full["packages/heavy/dist/index" + ext]
            assert full["packages/light/dist/index.d.ts"] != full["packages/heavy/dist/index.d.ts"]
        return full, [observation(public, expected, raw=True), observation(direct, expected, uneven=batch.uneven)]

    original, probes = pair(("base", batch.base, {}))
    assert identity({k: v for k, v in original.items() if k.split("/")[1] in PACKAGES}) == ORIGINAL
    controls(work, native, batch)
    result = parallel(pair, [(k, f, p) for k, (_, f, p) in batch.cases.items()])
    edits = {}
    for (name, (kind, _, _)), (dist, rows) in zip(batch.cases.items(), result, strict=True):
        assert dist.keys() == original.keys()
        edits[name] = {k: v for k, v in dist.items() if original[k] != v}
        assert edits[name].keys() == changes(kind), (name, edits[name].keys())
        probes.extend(rows)
    checked = inspect(work, native.env, probes)
    assert checked["typed"] == checked["count"] == 2 * (1 + batch.size)
    return dict(original=original, edits=edits, probes=checked, pnpm=native.version,
                node=str((TOOLS / "node").resolve()), upstream=REV, rawLock=LOCK,
                focusedLock=sha(batch.base["pnpm-lock.yaml"]), projected=identifier(batch.base))
