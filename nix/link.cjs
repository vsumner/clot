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
const peers = links.filter(link => link.peer);
const regular = links.filter(link => !link.peer);
assert.deepEqual(manifest.peerDependencies ?? {}, Object.fromEntries(peers.map(link => [link.name, "*"])),
                 "peer dependencies differ from lock");
assert.deepEqual(manifest.dependencies ?? {}, Object.fromEntries(regular.map(link => [link.name, link.version])),
                 "dependencies differ from lock");
const modules = path.join(out, "node_modules");
fs.mkdirSync(modules);
for (const link of links) fs.symlinkSync(link.path, path.join(modules, link.name));
