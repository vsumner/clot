// Load all qualified live and frozen outputs through one Node ESM cache.
import assert from "node:assert/strict";
import { readFileSync, realpathSync as real } from "node:fs";
import { registerHooks } from "node:module";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { format } from "node:util";

const rows = JSON.parse(readFileSync(0, "utf8"));
const seen = new Map();
const hooks = registerHooks({
  resolve(name, context, next) {
    const result = next(name, context);
    if (name === "package-a") {
      const caller = real(fileURLToPath(context.parentURL));
      seen.set(caller, real(fileURLToPath(result.url)));
    }
    return result;
  }
});
const producers = new Map(), consumers = new Map();
async function load(path, cache) {
  const file = real(path);
  const result = await import(pathToFileURL(path));
  if (cache.has(file)) assert.strictEqual(cache.get(file), result);
  cache.set(file, result);
  return result;
}

const log = console.log;
try {
  for (const { root, probe } of [...rows, ...rows.toReversed()]) {
    const a = join(root, "packages/package-a/dist/index.js");
    const b = join(root, "packages/package-b/dist");
    const consumer = await load(join(b, "index.js"), consumers);
    const producer = await load(a, producers);
    assert.equal(seen.get(real(join(b, "lib/bar.js"))), real(a));
    const logs = [];
    console.log = (...args) => logs.push(format(...args));
    assert.equal(consumer.bar(), probe.forwarded);
    assert.deepEqual(logs, probe.logs);
    assert.equal(producer.foo() ?? null, probe.returned);
    assert.deepEqual(logs.slice(2), probe.logs.slice(1));
  }
} finally {
  console.log = log;
  hooks.deregister();
}
assert.equal(new Set(producers.values()).size, producers.size);
assert.equal(new Set(consumers.values()).size, consumers.size);
console.log(JSON.stringify({ loads: rows.length * 2, producers: producers.size, consumers: consumers.size }));
