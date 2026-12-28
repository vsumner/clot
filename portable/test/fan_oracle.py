"""Offline native pnpm controls and independent probes of consumer binding and declarations."""
import json
from pathlib import Path
import subprocess
from time import perf_counter_ns

from branches import ms
from trials import BLOCK
from ts_fixture import Native, TOOLS, emitted, identity, unmodified, write
from ts_results import outputs as expected_changes
from ts_worktrees import parallel

PROBE = Path(__file__).with_name("fan_probe.mjs").resolve()


def probe(work, env, rows, *, types=False, reject=None):
    args = [*BLOCK, TOOLS / "node", PROBE, *(["--types"] if types else [])]
    p = subprocess.run(args, input=json.dumps(rows).encode(), capture_output=True, cwd=work, env=env, timeout=120)
    if reject:
        assert p.returncode == 1 and b"ERR_ASSERTION" in p.stderr and reject.encode() in p.stderr, p.stderr[-1500:]
        return
    assert p.returncode == 0, p.stderr[-1500:]
    result = json.loads(p.stdout)
    readers = sum(row["width"] for row in rows)
    assert result["loads"] == 2 * readers and result["typed"] == (readers if types else 0)
    return result


def inspect(work, env, batch, groups, *, types):
    rows = [dict(root=str(group[name]), width=batch.width, probe=case[2])
            for name, case in batch.cases.items() for group in groups]
    result = probe(work, env, rows)
    for field, entry in (("producers", ("package-a",)), ("consumers", batch.readers)):
        paths = {(Path(row["root"]) / "packages" / member).resolve(strict=True) for row in rows for member in entry}
        assert result[field] == len(paths)
    if types:
        def check(start):
            return probe(work, env, rows[start:start + 8], types=True)["typed"]

        result["typed"] = sum(parallel(check, range(0, len(rows), 8)))
        assert result["typed"] == len(rows) * batch.width
    return result


def control(batch, scratch):
    native = Native(scratch, batch.original, batch.archive)

    def build(item):
        name, files = item
        root = write(scratch / name, files)
        native.install(root, files)
        native.build(root)
        unmodified(root, files)
        for member in batch.readers:
            assert (root / "packages" / member / "node_modules/package-a").resolve(strict=True) == (
                root / "packages/package-a")
        return emitted(root, batch.members)

    original = build(("baseline", batch.base))
    assert len(original) == len(batch.members) * 8
    probe(scratch, native.env, [dict(root=str(scratch / "baseline"), width=batch.width, probe=batch.seed)], types=True)
    start = perf_counter_ns()
    branches = [(k, case[1]) for k, case in batch.cases.items()]
    dist = dict(zip(batch.cases, parallel(build, branches), strict=True))
    cost = ms(start)
    folders = {name: scratch / name for name in batch.cases}
    evidence = inspect(scratch, native.env, batch, [folders], types=True)
    assert evidence["producers"] == batch.size and evidence["consumers"] == batch.size * batch.width
    delta = {}
    for name, outputs in dist.items():
        assert original.keys() <= outputs.keys()
        delta[name] = {k: v for k, v in outputs.items() if original.get(k) != v}
        assert len(outputs) == len(original) + 4 * (batch.cases[name][0] == "nested-source")
        profile, _, want = batch.cases[name]
        keys, probe_expected = expected_changes("forwarding" if profile == "annotated" else profile, name)
        if batch.kind == "sweep":
            if profile == "annotated":
                keys.add("packages/package-a/dist/lib/hello-world.js")
            else:
                probe_expected = dict(batch.seed, logs=list(batch.seed["logs"]))
            probe_expected["logs"][1] = name
        assert want == probe_expected
        if profile in ("forwarding", "literal-return", "nested-source", "annotated"):
            keys.update(f"packages/{m}/dist/lib/bar.d.ts{extra}" for m in batch.readers[1:] for extra in ("", ".map"))
        assert delta[name].keys() == keys, (name, delta[name].keys() ^ keys)
    if batch.kind == "types":
        left, right = list(folders.values())[:2]
        row = dict(root=str(left), width=batch.width, probe=batch.cases[left.name][2])
        last = left / "packages" / batch.readers[-1]
        link = last / "node_modules/package-a"
        assert link.is_symlink()
        backup = link.rename(link.with_name("original-provider"))
        try:
            link.symlink_to(right / "packages/package-a")
            probe(scratch, native.env, [row], reject="wrong producer binding")
        finally:
            link.unlink()
            backup.rename(link)
        path = last / "dist/lib/bar.d.ts"
        saved = path.read_bytes()
        foreign = (right / path.relative_to(left)).read_bytes()
        assert saved != foreign and len(saved) == len(foreign)
        try:
            path.write_bytes(foreign)
            probe(scratch, native.env, [row])
            probe(scratch, native.env, [row], types=True, reject="unexpected declaration diagnostics")
        finally:
            path.write_bytes(saved)
        probe(scratch, native.env, [row], types=True)
    print(f"{batch.name} pnpm {native.pnpm}, Node {native.node}, {evidence['typed']} typed consumer checks.")
    return native, dict(inputs=batch.inputs(), lock=batch.lock, original=original, edits=delta, native=evidence,
                        pnpm=native.pnpm, node=native.node, nativeBuildMs=cost, emitted=identity(dist),
                        crossedLinkAndTypeRejected=batch.kind == "types")
