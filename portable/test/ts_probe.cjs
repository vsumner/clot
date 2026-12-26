// Independent oracle for the inspected HaasStefan workspace. The harness verifies the
// compiler archive and project files before running any exports, with networking denied.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { createRequire, registerHooks } = require("node:module");
const { join } = require("node:path");
const { fileURLToPath, pathToFileURL } = require("node:url");
const { format } = require("node:util");

const real = fs.realpathSync;
const root = real(process.argv[2]);
const a = real(join(root, "packages/package-a"));
const b = real(join(root, "packages/package-b"));
const manifest = dir => JSON.parse(fs.readFileSync(join(dir, "package.json"), "utf8"));
const request = dir => createRequire(join(dir, "package.json"));
const versions = {};
for (const [dir, name] of [[a, "package-a"], [b, "package-b"]]) {
  const pkg = manifest(dir);
  assert.equal(pkg.name, name);
  assert.equal(pkg.version, "1.0.0");
  versions[name] = pkg.version;
}
assert.equal(real(join(b, "node_modules/package-a")), a);
for (const dir of [root, a]) {
  const compiler = join(dir, "node_modules/typescript");
  assert.equal(real(request(dir).resolve("typescript")), real(join(compiler, "lib/typescript.js")));
  assert.equal(manifest(compiler).version, "5.8.3");
}
const ts = request(root)("typescript");
assert.equal(ts.version, "5.8.3");
versions.typescript = ts.version;

// B has no usable package entry. Exercise its emitted module without fixing its manifest.
const { main } = manifest(b);
assert.equal(main, "index.js");
const mainResolved = fs.existsSync(join(b, main));
assert.equal(mainResolved, false);
assert.throws(() => request(b).resolve("./"), { code: "MODULE_NOT_FOUND" });

function capture(fn) {
  const logs = [];
  const save = console.log;
  console.log = (...args) => logs.push(format(...args));
  try { return { logs, value: fn() }; }
  finally { console.log = save; }
}

async function runtimeProbe() {
  // Observe the ESM import from the actual compiled bar, including its parent.
  let url;
  const hooks = registerHooks({
    resolve(specifier, context, nextResolve) {
      const result = nextResolve(specifier, context);
      if (specifier === "package-a") {
        assert(context.conditions.includes("import"));
        assert.equal(real(fileURLToPath(context.parentURL)), real(join(b, "dist/lib/bar.js")));
        assert.equal(real(fileURLToPath(result.url)), real(join(a, "dist/index.js")));
        url = result.url;
      }
      return result;
    }
  });
  let entry;
  try { entry = await import(pathToFileURL(join(b, "dist/index.js"))); }
  finally { hooks.deregister(); }
  assert(url, "bar did not import package-a");
  const { logs, value } = capture(entry.bar);
  const foo = capture((await import(url)).foo);
  assert(foo.value === undefined || typeof foo.value === "string", "unexpected foo() result");
  assert.equal(logs.length, 2);
  assert.deepEqual(foo.logs, logs.slice(1));
  const observation = { logs, returned: foo.value === undefined ? null : foo.value, runtime: "package-a/dist/index.js" };
  if (value !== undefined) {
    assert.equal(value, foo.value);
    observation.forwarded = value;
  }
  return observation;
}

function declarationProbe(forwarded) {
  // No project references, paths, ambient @types or source redirects from the solution build.
  const options = {
    module: ts.ModuleKind.NodeNext, moduleResolution: ts.ModuleResolutionKind.NodeNext,
    target: ts.ScriptTarget.ES2022, lib: ["lib.es2022.d.ts"], types: [],
    strict: true, noEmit: true, disableSourceOfProjectReferenceRedirect: true
  };
  const file = join(b, "__consumer.mts");
  const source = `import { foo } from "package-a";
import { bar } from "./dist/index.js";
type Foo = ReturnType<typeof foo>;
type Bar = ReturnType<typeof bar>;
bar();
foo();
${forwarded ? "const fromB: Foo = bar(); const fromA: Bar = foo();" : ""}
const wrong: number = foo();`;
  const host = ts.createCompilerHost(options);
  const read = host.getSourceFile;
  host.getSourceFile = (name, target, ...args) => name === file
    ? ts.createSourceFile(name, source, target, true) : read(name, target, ...args);
  const program = ts.createProgram([file], options, host);
  const consumer = program.getSourceFile(file);
  assert(program.getSourceFiles().every(f => f === consumer || f.isDeclarationFile), "unexpected source redirect");
  const diagnostics = ts.getPreEmitDiagnostics(program);
  const [error] = diagnostics;
  assert(diagnostics.length === 1 && error.code === 2322 && error.file === consumer &&
    error.start === source.indexOf("wrong"), "expected TS2322 only on 'wrong', received " +
    (diagnostics.map(d => "TS" + d.code + " " + ts.flattenDiagnosticMessageText(d.messageText, " ")).join("\n") || "none"));

  const checker = program.getTypeChecker();
  const declarations = [];
  function inspect(dir, nested, statement, alias) {
    const mod = checker.getSymbolAtLocation(statement.moduleSpecifier);
    const symbol = checker.getSymbolAtLocation(statement.importClause.namedBindings.elements[0].name);
    const definition = checker.getAliasedSymbol(symbol).valueDeclaration;
    for (const [node, path] of [[mod.valueDeclaration, "dist/index.d.ts"], [definition, nested]]) {
      const resolved = node.getSourceFile();
      assert(resolved.isDeclarationFile);
      assert.equal(real(resolved.fileName), real(join(dir, path)));
      declarations.push(manifest(dir).name + "/" + path);
    }
    const type = checker.typeToString(checker.getTypeFromTypeNode(alias.type));
    assert.notEqual(type, "any");
    return type;
  }
  const [foo, bar, fooAlias, barAlias] = consumer.statements;
  const fooType = inspect(a, "dist/lib/hello-world.d.ts", foo, fooAlias);
  const barType = inspect(b, "dist/lib/bar.d.ts", bar, barAlias);
  assert.equal(barType, forwarded ? fooType : "void");
  const output = { fooType, barType, declarations, negative: error.code };
  const pkg = checker.getSymbolAtLocation(foo.moduleSpecifier);
  const branch = checker.getExportsOfModule(pkg).find(s => s.name === "Branch");
  if (branch) {
    const symbol = checker.getAliasedSymbol(branch);
    const type = checker.getDeclaredTypeOfSymbol(symbol);
    assert(type.isStringLiteral());
    assert.equal(real(symbol.declarations[0].getSourceFile().fileName), real(join(a, "dist/lib/hello-world.d.ts")));
    output.branchType = type.value;
  }
  const helper = join(a, "dist/lib/generated-message.d.ts");
  if (fs.existsSync(helper)) {
    assert(program.getSourceFiles().some(f => real(f.fileName) === real(helper)));
    declarations.push("package-a/dist/lib/generated-message.d.ts");
  }
  return output;
}

async function mainProbe() {
  const runtime = await runtimeProbe();
  const types = declarationProbe("forwarded" in runtime);
  const { returned } = runtime;
  if (returned === null) assert.equal(types.fooType, "void");
  else {
    assert.equal(typeof returned, "string");
    const union = runtime.forwarded === returned && types.fooType.startsWith(JSON.stringify(returned) + " | ");
    assert(union || ["string", JSON.stringify(returned)].includes(types.fooType),
      "foo returned " + JSON.stringify(returned) + " but declares " + types.fooType);
  }
  console.log(JSON.stringify({ ...runtime, ...types, versions, main, mainResolved }));
}

mainProbe().catch(error => { console.error(error); process.exitCode = 1; });
