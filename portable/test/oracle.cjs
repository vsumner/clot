// This fixture probe only runs after the harness has compared files with the pinned tarballs.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { createRequire } = require("node:module");

const root = process.cwd();
const modules = path.join(root, "node_modules");
const manifest = dir => JSON.parse(fs.readFileSync(path.join(dir, "package.json")));
const observed = {};
const packages = new Map();
const entries = fs.readdirSync(modules).filter(n => !n.startsWith(".")).flatMap(n =>
  n.startsWith("@") ? fs.readdirSync(path.join(modules, n)).map(s => n + "/" + s) : [n]);
for (const name of entries.sort()) {
  const dir = fs.realpathSync(path.join(modules, name));
  const pkg = manifest(dir);
  assert.equal(pkg.name, name);
  packages.set(name, dir);
  observed[name] = pkg.version;
}
const edges = [];
function inspect(owner, dir, dev) {
  const req = createRequire(path.join(dir, "package.json"));
  const pkg = manifest(dir);
  const deps = { ...pkg.dependencies, ...(dev ? pkg.devDependencies : {}), ...pkg.optionalDependencies };
  for (const name of Object.keys(deps).sort()) {
    if (!packages.has(name)) {
      assert(Object.hasOwn(pkg.optionalDependencies ?? {}, name));
      assert.throws(() => req.resolve(name + "/package.json"), { code: "MODULE_NOT_FOUND" });
      continue;
    }
    const suffix = name.startsWith("@esbuild/") ? "/bin/esbuild" :
      ["@types/node", "undici-types"].includes(name) ? "/package.json" : "";
    const actual = fs.realpathSync(req.resolve(name + suffix));
    const subpath = path.relative(packages.get(name), actual);
    assert(!subpath.startsWith("..") && !path.isAbsolute(subpath));
    edges.push([owner, name, subpath]);
  }
}
inspect(".", root, true);
for (const [name, dir] of packages) inspect(name, dir, false);

const bins = {};
const binDir = path.join(modules, ".bin");
for (const name of fs.readdirSync(binDir).sort()) {
  const target = fs.realpathSync(path.join(binDir, name));
  fs.accessSync(target, fs.constants.X_OK);
  const [pkg, dir] = [...packages].find(([, dir]) => target.startsWith(dir + "/"));
  bins[name] = pkg + "/" + path.relative(dir, target);
}
assert.deepEqual(Object.keys(bins), ["esbuild", "tsc", "tsserver", "tsx"]);
const req = createRequire(path.join(root, "package.json"));
const engine = req("esbuild");
assert.equal(engine.version, "0.25.5");
const transformed = engine.transformSync("const answer: number = 6 * 7; export {answer};",
  { loader: "ts", target: "es2020", format: "esm" });
engine.stop();
assert.deepEqual(transformed.warnings, []);
assert.equal(transformed.code, "const answer = 6 * 7;\nexport {\n  answer\n};\n");
console.log(JSON.stringify({ observed, edges, bins, javascript: transformed.code }));
