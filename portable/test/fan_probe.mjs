import assert from "node:assert/strict";
import { existsSync, readFileSync, realpathSync as real } from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { isAbsolute, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { format } from "node:util";

const rows = JSON.parse(readFileSync(0, "utf8"));
assert(Array.isArray(rows) && rows.length);
const types = process.argv[2] === "--types";
assert.equal(process.argv.length, types ? 3 : 2);
const request = dir => createRequire(join(dir, "package.json"));
const manifest = dir => JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
const ts = types && request(real(rows[0].root))("typescript");
if (types) assert.equal(ts.version, "5.8.3");

function declarations(a, readers, probe) {
  const options = {
    module: ts.ModuleKind.NodeNext, moduleResolution: ts.ModuleResolutionKind.NodeNext,
    target: ts.ScriptTarget.ES2022, lib: ["lib.es2022.d.ts"], types: [],
    strict: true, noEmit: true, disableSourceOfProjectReferenceRedirect: true
  };
  const inputs = new Map();
  for (const {dir, forward} of readers) {
    const file = join(dir, "__fan.mts");
    const source = `import { foo } from "package-a";
import { bar } from "./dist/index.js";
type Foo = ReturnType<typeof foo>;
type Bar = ReturnType<typeof bar>;
${forward ? "const fromA: Bar = foo(); const fromB: Foo = bar();" : ""}
const badFoo: number = foo();
const badBar: number = bar();`;
    inputs.set(file, ts.createSourceFile(file, source, options.target, true));
  }
  const host = ts.createCompilerHost(options);
  const read = host.getSourceFile;
  host.getSourceFile = (file, ...args) => inputs.get(file) ?? read(file, ...args);
  const program = ts.createProgram([...inputs.keys()], options, host);
  const expected = new Set([...inputs.values()]);
  for (const file of program.getSourceFiles()) assert(expected.has(file) || file.isDeclarationFile, file.fileName);
  const helper = join(a, "dist/lib/generated-message.d.ts");
  const nested = probe.declarations.includes("package-a/dist/lib/generated-message.d.ts");
  assert.equal(existsSync(helper), nested);
  if (nested) assert(program.getSourceFiles().some(f => f.isDeclarationFile && real(f.fileName) === helper));
  const failures = ts.getPreEmitDiagnostics(program);
  assert.equal(failures.length, 2 * readers.length, "unexpected declaration diagnostics");
  const checker = program.getTypeChecker();
  function inspect(dir, entry, alias, file, wanted) {
    const mod = checker.getSymbolAtLocation(entry.moduleSpecifier);
    const name = entry.importClause.namedBindings.elements[0].name;
    const symbol = checker.getAliasedSymbol(checker.getSymbolAtLocation(name));
    assert.equal(real(mod.valueDeclaration.getSourceFile().fileName), join(dir, "dist/index.d.ts"));
    assert.equal(real(symbol.valueDeclaration.getSourceFile().fileName), join(dir, "dist/lib", file));
    const type = checker.typeToString(checker.getTypeFromTypeNode(alias.type));
    assert.notEqual(type, "any");
    assert.equal(type, wanted, dir);
    return mod;
  }
  for (const {dir, first} of readers) {
    const file = inputs.get(join(dir, "__fan.mts"));
    const errors = failures.filter(d => d.file === file);
    assert.deepEqual(errors.map(d => [d.code, d.start]),
      ["badFoo", "badBar"].map(id => [2322, file.text.indexOf(id)]), dir);
    const [foo, bar, fooAlias, barAlias] = file.statements;
    const mod = inspect(a, foo, fooAlias, "hello-world.d.ts", probe.fooType);
    inspect(dir, bar, barAlias, "bar.d.ts", first ? probe.barType : probe.fooType);
    const branch = checker.getExportsOfModule(mod).find(s => s.name === "Branch");
    assert.equal(Boolean(branch), "branchType" in probe);
    if (branch) {
      const symbol = checker.getAliasedSymbol(branch);
      assert.equal(real(symbol.declarations[0].getSourceFile().fileName), join(a, "dist/lib/hello-world.d.ts"));
      const type = checker.getDeclaredTypeOfSymbol(symbol);
      assert(type.isStringLiteral());
      assert.equal(type.value, probe.branchType);
    }
  }
}

const seen = new Map(), producers = new Map(), consumers = new Map();
const hooks = registerHooks({
  resolve(name, context, next) {
    const result = next(name, context);
    if (name === "package-a") {
      assert(context.conditions.includes("import"));
      const caller = real(fileURLToPath(context.parentURL));
      if (seen.has(caller)) assert.equal(seen.get(caller), result.url);
      seen.set(caller, result.url);
    }
    return result;
  }
});

async function load(dir, cache) {
  const entry = join(dir, "dist/index.js");
  const key = real(entry);
  const mod = await import(pathToFileURL(entry));
  if (cache.has(key)) assert.strictEqual(cache.get(key), mod);
  cache.set(key, mod);
  return mod;
}

function check(fn, value, expected) {
  const log = console.log, logs = [];
  console.log = (...args) => logs.push(format(...args));
  try { assert.equal(fn(), value); }
  finally { console.log = log; }
  assert.deepEqual(logs, expected);
}

let loads = 0, typed = 0;
try {
  for (const reverse of [false, true]) {
    for (const {root, width, probe} of reverse ? rows.toReversed() : rows) {
      assert(isAbsolute(root) && Number.isInteger(width) && width >= 1 && width <= 7);
      const a = real(join(root, "packages/package-a"));
      const readers = Array.from("bcdefgh".slice(0, width), letter => {
        const name = "package-" + letter;
        return { name, dir: real(join(root, "packages", name)), first: letter === "b",
          forward: letter !== "b" || "forwarded" in probe };
      });
      if (!reverse) {
        assert.equal(manifest(a).name, "package-a");
        assert.equal(manifest(a).version, "1.0.0");
        const compiler = real(join(root, "node_modules/typescript"));
        assert.equal(manifest(compiler).version, "5.8.3");
        for (const dir of [real(root), a]) {
          assert.equal(real(request(dir).resolve("typescript")), join(compiler, "lib/typescript.js"));
        }
        for (const {name, dir} of readers) {
          const pkg = manifest(dir);
          assert.equal(pkg.name, name);
          assert.equal(pkg.version, "1.0.0");
          assert.equal(pkg.main, "index.js");
          assert(!existsSync(join(dir, pkg.main)));
          assert.throws(() => request(dir).resolve("./"), {code: "MODULE_NOT_FOUND"});
        }
        if (types) {
          declarations(a, readers, probe);
          typed += width;
        }
      }
      const returned = probe.returned === null ? undefined : probe.returned;
      const producer = await load(a, producers);
      check(producer.foo, returned, probe.logs.slice(1));
      for (const {dir, name, first} of reverse ? readers.toReversed() : readers) {
        const reader = await load(dir, consumers);
        assert.equal(seen.get(real(join(dir, "dist/lib/bar.js"))), pathToFileURL(join(a, "dist/index.js")).href,
          "wrong producer binding");
        check(reader.bar, first ? probe.forwarded : returned,
          first ? probe.logs : [`This is bar from ${name}!`, probe.logs[1]]);
        loads++;
      }
    }
  }
} finally {
  hooks.deregister();
}
for (const cache of [producers, consumers]) assert.equal(new Set(cache.values()).size, cache.size);
console.log(JSON.stringify({loads, producers: producers.size, consumers: consumers.size, typed}));
