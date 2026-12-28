"""Check delayed Node imports and the effect of real paths on binding."""
from contextlib import contextmanager
import json
from pathlib import Path
from select import select
import shutil
import subprocess

from isolated import runtime_root
from live_checks import call
from trials import BLOCK
from ts_fixture import TOOLS, invoke

PROBE = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {join} = require('node:path');
const [link, mode] = process.argv.slice(1);
const root = fs.realpathSync.native(link);
const fd = mode === 'open' ? fs.openSync(join(root, '.clot-plan.json'), 'r') : null;
console.log(JSON.stringify({root, fd}));
process.stdin.once('data', () => {
  const current = fs.realpathSync.native(link);
  assert.notEqual(root, current);
  const load = () => require(join(root, 'packages/dom'));
  const declaration = tree => fs.readFileSync(join(tree, 'packages/utils/dist/index.d.ts'), 'utf8');
  if (fd === null) {
    assert.equal(fs.existsSync(root), false);
    assert.throws(load, {code: 'MODULE_NOT_FOUND'});
  } else {
    assert.equal(typeof load().computePosition, 'function');
    assert.match(declaration(root), /branch-019/);
    fs.closeSync(fd);
  }
  assert.doesNotMatch(declaration(current), /branch-019/);
  assert.equal(typeof require(join(current, 'packages/dom')).computePosition, 'function');
  console.log(current);
});
"""


@contextmanager
def waiting(job, link, mode):
    with subprocess.Popen([*BLOCK, TOOLS / "node", "-e", PROBE, link, mode], env=job.env, cwd=link.parent,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        try:
            assert select([child.stdout], [], [], 15)[0], "reader did not start"
            status = json.loads(child.stdout.readline())
            assert Path(status["root"]) == link.resolve(strict=True)
            fd = status["fd"]
            assert (fd is not None) == (mode == "open")

            def finish():
                line, _ = child.communicate("load\n", timeout=15)
                assert child.returncode == 0 and line.strip() == str(link.resolve(strict=True))

            yield runtime_root(child.pid, fd) if fd is not None else None, finish
        finally:
            if child.poll() is None:
                child.kill()


def replace_during_read(store, job, link, surviving, retired, replace):
    prior = link.resolve(strict=True)
    with waiting(job, link, "path") as (_, path_only), waiting(job, link, "open") as (marker, pinned):
        replace()
        assert call(job, "prune")["unregistered"] == [prior.name]
        roots = store.command("nix-store", "--query", "--roots", prior).splitlines()
        assert marker in {r.split(" -> ")[0] for r in roots}
        store.collect(surviving | retired, set())
        pinned()
        store.collect(surviving, retired - surviving)
        path_only()
    print("After replacement and private GC the open reader loaded both trees. The path-only reader lost the retired tree.")


def check_dist_link(folder, tree, env):
    core = tree / "packages/core"
    compiled = tree / ".clot-compile/core/dist"
    for mode in ("copy", "link"):
        target = folder / mode
        target.mkdir()
        (target / "package.json").write_bytes((core / "package.json").read_bytes())
        (target / "node_modules").symlink_to(core / "node_modules")
        if mode == "copy":
            shutil.copytree(compiled, target / "dist")
        else:
            (target / "dist").symlink_to(compiled)
        probe = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {createRequire} = require('node:module');
const pkg = process.argv[1];
const local = createRequire(pkg + '/dist/index.js');
const physical = require.resolve(pkg);
assert.equal(physical, fs.realpathSync(pkg + '/dist/index.js'));
assert.equal(local.resolve('@floating-ui/utils'), require.resolve(process.argv[2]));
if (process.argv[3] === 'copy') {
  assert.equal(typeof require(pkg).offset, 'function');
} else {
  assert.throws(() => require(pkg), {code: 'MODULE_NOT_FOUND', message: /Cannot find module '@floating-ui\/utils'/});
}
"""
        invoke(folder, [TOOLS / "node", "-e", probe, target, tree / "packages/utils", mode], env)
    print("Copying core kept Node resolution. Symlinking the same dist lost @floating-ui/utils.")
