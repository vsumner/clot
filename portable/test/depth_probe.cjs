'use strict';

const assert = require('node:assert/strict');
const {readFileSync, realpathSync} = require('node:fs');
const {createRequire} = require('node:module');
const {isAbsolute, join} = require('node:path');

const entries = ['dom', 'core', 'utils', 'utils/dom'];

function entry(paths, name, types = false) {
  const [pkg, sub = 'index'] = name.split('/');
  const stem = paths.raw ? 'floating-ui.' + name.replace('/', '.') : sub;
  const ext = types ? '.d.ts' : paths.raw ? '.umd.js' : '.js';
  return join(paths[pkg], 'dist', stem + ext);
}

function runtime(paths) {
  const edges = [
    [join(paths.dom, 'dist/index.js'), 'core'],
    [join(paths.dom, 'dist/index.js'), 'utils/dom'],
    [join(paths.core, 'dist/middleware/offset.js'), 'utils'],
  ];
  for (const [from, name] of edges) {
    const resolved = createRequire(from).resolve('@floating-ui/' + name);
    assert.equal(resolved, entry(paths, name));
  }
  for (const pkg of ['dom', 'core']) assert.equal(require.resolve(paths[pkg]), entry(paths, pkg));
  const dom = require(paths.dom);
  if (paths.raw) {
    for (const name of entries) {
      const wrapper = require.cache[entry(paths, name)];
      assert.deepEqual(wrapper?.children.map(m => m.filename), [entry({...paths, raw: false}, name)]);
    }
  }
  for (const [from, name] of edges) {
    assert(require.cache[from]?.children.some(m => m.filename === entry(paths, name)),
      'Missing runtime edge from ' + from + ' to ' + name);
  }
  return {dom, core: require(paths.core)};
}

async function coordinates(api, middleware) {
  const platform = {
    isRTL: () => false,
    getElementRects: () => ({
      reference: {x: 11, y: 17, width: 40, height: 20},
      floating: {x: 0, y: 0, width: 10, height: 6},
    }),
  };
  const result = await api.computePosition({}, {}, {placement: 'bottom-start', middleware, platform});
  assert.equal(result.placement, 'bottom-start');
  assert.equal(result.strategy, 'absolute');
  return [result.x, result.y];
}

// Separate programs prevent TS from redirecting equal-version packages across worktrees.
const libraries = new Map();

function checkTypes(paths, compiler, strategy, consumer = 'dom') {
  const ts = require(compiler);
  assert.equal(ts.version, '5.6.3');
  const options = {
    module: ts.ModuleKind.Node16, moduleResolution: ts.ModuleResolutionKind.Node16,
    target: ts.ScriptTarget.ES2020, lib: ['lib.dom.d.ts', 'lib.es2021.d.ts'], types: [],
    strict: true, exactOptionalPropertyTypes: true, noEmit: true, skipDefaultLibCheck: true,
  };
  const file = join(paths[consumer], 'depth-consumer.cts');
  const expected = ['absolute', 'fixed'];
  if (strategy) expected.push(strategy);
  const source = [
    consumer === 'dom' ? 'import {computePosition} from "@floating-ui/dom";'
      : 'import {place as computePosition} from "@depth/' + consumer + '";',
    'type Seen = Awaited<ReturnType<typeof computePosition>>["strategy"];',
    'type Expected = ' + expected.map(s => JSON.stringify(s)).join(' | ') + ';',
    'declare const visible: Seen, requested: Expected;',
    'const positive: Seen = requested;',
    'const exact: Expected = visible;',
    'const negative: Seen = ' + JSON.stringify(strategy + '-invalid') + ';',
  ].join('\n');
  const host = ts.createCompilerHost(options);
  const {readFile, getSourceFile} = host;
  host.readFile = path => path === file ? source : readFile(path);
  const lib = host.getDefaultLibLocation() + '/lib.';
  host.getSourceFile = (path, ...args) => {
    if (!path.startsWith(lib)) return getSourceFile(path, ...args);
    if (!libraries.has(path)) libraries.set(path, getSourceFile(path, ...args));
    return libraries.get(path);
  };
  const needed = new Map([
    [consumer === 'dom' ? file : join(paths[consumer], 'dist/index.d.ts'), 'dom'],
    [join(paths.dom, 'dist/index.d.ts'), 'core'],
    [join(paths.core, 'dist/types.d.ts'), 'utils'],
  ]);
  host.resolveModuleNameLiterals = (names, from, ref, opts, unit) => names.map(name => {
    const mode = ts.getModeForUsageLocation(unit, name, opts);
    const result = ts.resolveModuleName(name.text, from, opts, host, undefined, ref, mode);
    if (name.text.startsWith('@depth/')) {
      assert.equal(result.resolvedModule?.resolvedFileName, join(paths[consumer], 'dist/index.d.ts'));
    }
    if (name.text.startsWith('@floating-ui/')) {
      const pkg = name.text.slice('@floating-ui/'.length);
      const resolved = result.resolvedModule?.resolvedFileName;
      assert.equal(resolved, entry(paths, pkg, true));
      assert.equal(realpathSync(resolved), resolved);
      if (needed.get(from) === pkg) needed.delete(from);
    }
    return result;
  });
  const program = ts.createProgram([file], options, host);
  const errors = ts.getPreEmitDiagnostics(program);
  const diagnostics = errors.map(e => {
    const location = ['positive', 'exact', 'negative'].find(k =>
      e.file?.fileName === file && e.start === source.indexOf('const ' + k + ':') + 'const '.length);
    return location ? location + '=TS' + e.code : 'unexpected';
  }).join(',');
  if (diagnostics !== 'negative=TS2322') {
    throw new Error('Assignment diagnostics [' + diagnostics + ']\n' + ts.formatDiagnostics(errors, host));
  }
  for (const name of entries) {
    const target = entry({...paths, raw: false}, name, true);
    assert(program.getSourceFile(target), 'Missing declaration ' + target);
    assert.equal(realpathSync(target), target);
  }
  assert.equal(needed.size, 0, 'Missing declaration edges: ' + [...needed.keys()].join(', '));
}

async function probe({root, compiler, leaf = 0, middle = 0, outer = 0, strategy = '', types, raw = false, uneven = false}) {
  assert(isAbsolute(root) && isAbsolute(compiler));
  assert([leaf, middle, outer].every(Number.isSafeInteger));
  assert.equal(typeof types, 'boolean');
  assert.equal(typeof strategy, 'string');
  assert.equal(typeof raw, 'boolean');
  assert(!['absolute', 'fixed'].includes(strategy), 'Strategy must be an additional literal');
  const paths = {raw};
  for (const name of ['utils', 'core', 'dom']) paths[name] = realpathSync(join(root, 'packages', name));
  const {core, dom} = runtime(paths);
  const run = async (api, delta) => {
    const plain = await coordinates(api, []);
    const offset = await coordinates(api, [api.offset(5)]);
    assert.deepEqual(plain, [11, 37 + delta]);
    assert.deepEqual(offset, [11 + middle, 42 + leaf + delta]);
    return {plain, offset};
  };
  await run(core, 0);
  const observed = await run(dom, outer);
  if (types) checkTypes(paths, compiler, strategy);
  if (uneven) {
    for (const name of ['light', 'heavy']) {
      paths[name] = realpathSync(join(root, 'packages', name));
      const from = createRequire(join(paths[name], 'dist/index.js'));
      assert.equal(from.resolve('@floating-ui/dom'), entry(paths, 'dom'));
      for (const hidden of ['core', 'utils']) {
        assert.throws(() => from.resolve('@floating-ui/' + hidden), {code: 'MODULE_NOT_FOUND'});
      }
      const {place, select} = require(paths[name]);
      await run({computePosition: place, offset: dom.offset}, outer);
      const fn = select({key: 'bottom-start/absolute/0/0', placement: 'bottom-start',
                         strategy: 'absolute', mainAxis: 0, crossAxis: 0});
      assert.deepEqual(await coordinates({computePosition: fn}, []), [11 + middle, 37 + outer]);
      if (types) checkTypes(paths, compiler, strategy, name);
    }
  }
  return {...observed, strategy, typed: types, terminals: uneven ? 2 : 0};
}

async function main() {
  const cases = JSON.parse(readFileSync(0, 'utf8'));
  assert(Array.isArray(cases));
  const results = [];
  for (const input of cases) results.push(await probe(input));
  console.log(JSON.stringify(results));
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
