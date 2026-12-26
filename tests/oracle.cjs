const { createRequire } = require("node:module");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");

const [directory, scenario] = process.argv.slice(2);
const load = createRequire(resolve(directory, "package.json"));
const expectations = {
  base:    { "clot-a": "1.0.0/1.0.0", "clot-b": "1.0.0/2.0.0" },
  change:  { "clot-a": "1.0.0/1.0.0", "clot-b": "1.1.0/2.0.0" },
  peers:   { "clot-red": "1.0.0/1.0.0", "clot-blue": "1.0.0/2.0.0" },
};
if (["layers", "layers-change", "layers-limit"].includes(scenario)) {
  const odd = scenario === "layers-change" ? "2.0.0-changed" : "2.0.0";
  const count = scenario === "layers-limit" ? 123 : 12;
  expectations[scenario] = {};
  for (let i = 0; i < count; i++) {
    const name = "clot-entry-" + String(i).padStart(2, "0");
    expectations[scenario][name] = "1.0.0/1.0.0+1.0.0/" + (i % 2 ? odd : "1.0.0");
  }
}
if (scenario === "wide") {
  const names = Object.keys(load("./package.json").dependencies);
  expectations.wide = Object.fromEntries(names.map(name => [name, name]));
}
if (scenario === "twins") {
  const viaA = createRequire(load.resolve("clot-a"));
  assert.equal(load("clot-leaf"), "1.0.0");
  assert.equal(viaA("clot-leaf"), "1.0.0");
  assert.notEqual(load.resolve("clot-leaf"), viaA.resolve("clot-leaf"), "locations collapsed");
}
const expected = expectations[scenario === "twins" ? "base" : scenario];
const actual = Object.fromEntries(Object.keys(expected).map(name => [name, load(name)]));
assert.deepStrictEqual(actual, expected);
console.log(JSON.stringify(actual));
