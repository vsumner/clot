const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const vm = require("node:vm")
const {createRequire} = require("node:module")
const outputs = {}
const caches = new Map()
const engines = new Set()

function distinct(label, value) {
  if (!caches.has(label)) caches.set(label, new Set())
  const seen = caches.get(label)
  assert(!seen.has(value), "collapsed " + label)
  seen.add(value)
}

for (const shell of process.argv.slice(1)) {
  const [name, filename] = shell === "lib" ? ["restate-ts-template", "orders.ts"] : ["branch-report", "report.ts"]
  const layer = "@zone/" + shell
  const consumer = createRequire(require.resolve(layer))
  const app = createRequire(consumer.resolve(name))
  const {engine, peer} = require(layer)
  assert.equal(engine, app("esbuild"))
  assert.equal(peer, consumer("provider"))
  assert.equal(createRequire(consumer.resolve("reader")).resolve("provider"), consumer.resolve("provider"))
  distinct("reader", require.cache[consumer.resolve("reader")])
  distinct("provider", require.cache[consumer.resolve("provider")])
  distinct("engine", require.cache[app.resolve("esbuild")])
  engines.add(engine)
  const tsx = createRequire(app.resolve("tsx"))
  assert.equal(tsx.resolve("esbuild"), app.resolve("esbuild"))
  const config = tsx.resolve("get-tsconfig")
  assert.equal(config, app.resolve("get-tsconfig"))
  assert.equal(createRequire(config).resolve("resolve-pkg-maps"), app.resolve("resolve-pkg-maps"))
  const native = "@esbuild/" + process.platform + "-" + process.arch + "/bin/esbuild"
  assert.equal(createRequire(app.resolve("esbuild")).resolve(native), app.resolve(native))
  for (const link of ["typescript", "tsx", "get-tsconfig", "resolve-pkg-maps", native]) {
    distinct(link, fs.realpathSync(app.resolve(link)))
  }
  const modules = path.join(path.dirname(consumer.resolve(name)), "node_modules")
  const pkg = path.join(modules, "get-tsconfig")
  assert(config.startsWith(fs.realpathSync(pkg) + path.sep))
  const {version} = JSON.parse(fs.readFileSync(path.join(pkg, "package.json")))
  for (const bin of ["tsx", "esbuild", "tsc", "tsserver"]) {
    const target = fs.realpathSync(path.join(modules, ".bin", bin))
    const owner = bin === "tsc" || bin === "tsserver" ? "typescript" : bin
    assert(target.startsWith(fs.realpathSync(path.join(modules, owner)) + path.sep))
    fs.accessSync(target, fs.constants.X_OK)
  }
  const transformed = engine.transformSync(fs.readFileSync(filename, "utf8"),
    {loader: "ts", target: "es2020", format: "cjs"})
  assert.deepEqual(transformed.warnings, [])
  const mod = {exports: {}}
  vm.runInNewContext(transformed.code, {module: mod}, {timeout: 1000})
  outputs[shell] = [version, peer, mod.exports.result]
}
assert.equal(engines.size, 2)
assert.deepEqual(require("."), [require("@zone/lib"), require("@zone/binding")])
for (const engine of engines) engine.stop()
outputs.spare = require("@zone/spare")
console.log(JSON.stringify(outputs))
