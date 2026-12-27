'use strict';

const assert = require('node:assert/strict');
const {join} = require('node:path');

const roots = process.argv.slice(2);
assert.equal(roots.length, 2);
const ts = require(join(roots[0], 'node_modules/typescript'));
assert.equal(ts.version, '5.6.3');

const options = {
  module: ts.ModuleKind.Node16, moduleResolution: ts.ModuleResolutionKind.Node16,
  target: ts.ScriptTarget.ES2020, strict: true, types: [], noEmit: true, skipLibCheck: true,
};
const source = 'import {computePosition} from "@floating-ui/dom";\n' +
  'declare const active: Awaited<ReturnType<typeof computePosition>>["strategy"];\n';

function strategies(files) {
  const host = ts.createCompilerHost(options);
  const read = host.readFile;
  host.readFile = path => files.includes(path) ? source : read(path);
  const program = ts.createProgram(files, options, host);
  const errors = ts.getPreEmitDiagnostics(program);
  assert.equal(errors.length, 0, ts.formatDiagnostics(errors, host));
  const checker = program.getTypeChecker();
  return files.map(file => {
    const declaration = program.getSourceFile(file).statements[1].declarationList.declarations[0];
    return checker.getTypeAtLocation(declaration).types.map(t => t.value).sort();
  });
}

const files = roots.map(root => join(root, 'packages/dom/use-site.cts'));
const [west, east] = files.flatMap(file => strategies([file]));
assert.deepEqual(west, ['absolute', 'branch-004', 'fixed']);
assert.deepEqual(east, ['absolute', 'branch-008', 'fixed']);
assert.deepEqual(strategies(files), [west, west]);
assert.deepEqual(strategies([...files].reverse()), [east, east]);
