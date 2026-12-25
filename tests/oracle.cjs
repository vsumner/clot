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
const expected = expectations[scenario];
const actual = Object.fromEntries(Object.keys(expected).map(name => [name, load(name)]));
assert.deepStrictEqual(actual, expected);
console.log(JSON.stringify(actual));
