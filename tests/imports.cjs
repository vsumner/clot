// Compare actual CommonJS instances by traversal order, including duplicated peer contexts.
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { readFileSync, realpathSync, readdirSync } = require("node:fs");
const { createRequire } = require("node:module");
const { basename, dirname, join, resolve } = require("node:path");

const project = resolve(process.argv[2]);
const paths = [];
const ids = new Map();

function links(path, pkg) {
  const loader = createRequire(path);
  const names = new Set([...Object.keys(pkg.dependencies ?? {}), ...Object.keys(pkg.peerDependencies ?? {})]);
  return Array.from(names).sort().map(name => {
    const entry = realpathSync(loader.resolve(name));
    assert.equal(basename(entry), "index.js");
    if (!ids.has(entry)) {
      ids.set(entry, paths.length);
      paths.push(entry);
    }
    return [name, ids.get(entry)];
  });
}

const manifest = join(project, "package.json");
const roots = links(manifest, JSON.parse(readFileSync(manifest)));
const instances = [];
for (const entry of paths) {
  const dir = dirname(entry);
  const files = readdirSync(dir).filter(f => f !== "node_modules").sort();
  assert.deepEqual(files, ["index.js", "package.json"]);
  const pkg = JSON.parse(readFileSync(join(dir, "package.json")));
  const bytes = files.map(f => createHash("sha256").update(readFileSync(join(dir, f))).digest("hex"));
  instances.push({ name: pkg.name, version: pkg.version, bytes, links: links(entry, pkg) });
}
for (const [name, id] of [roots, ...instances.map(p => p.links)].flat()) {
  assert.equal(instances[id].name, name);
}
console.log(JSON.stringify({ roots, instances, paths }));
