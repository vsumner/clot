const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const { out, dependencies, identity } = process.env;
const manifest = JSON.parse(fs.readFileSync(path.join(out, "package.json"), "utf8"));
const links = JSON.parse(dependencies);
if (identity) {
  assert.deepEqual({ name: manifest.name, version: manifest.version }, JSON.parse(identity));
  const supported = new Set(["name", "version", "main", "license", "dependencies", "peerDependencies"]);
  for (const key of Object.keys(manifest)) {
    assert(supported.has(key), "unsupported archive field " + key);
  }
}
const declared = { ...manifest.dependencies };
for (const [name, range] of Object.entries(manifest.peerDependencies ?? {})) {
  assert.equal(range, "*");
  assert(!Object.hasOwn(declared, name), "overlapping peer and regular dependency");
  const peer = links.find(link => link.name === name);
  assert(peer, "missing peer " + name);
  declared[name] = peer.version;
}
assert.deepEqual(Object.fromEntries(links.map(link => [link.name, link.version])), declared);
const modules = path.join(out, "node_modules");
fs.mkdirSync(modules);
for (const link of links) fs.symlinkSync(link.path, path.join(modules, link.name));
