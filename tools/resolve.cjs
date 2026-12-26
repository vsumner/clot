const fs = require("node:fs");
const path = require("node:path");
const { createRequire } = require("node:module");

const entries = Object.create(null);

function observe(parent) {
  const resolve = createRequire(path.join(parent, "package.json")).resolve;
  const modules = path.join(parent, "node_modules");
  for (const name of fs.readdirSync(modules)) {
    const target = fs.readlinkSync(path.join(modules, name));
    const file = resolve(name);
    if (!path.isAbsolute(file) || !file.startsWith(target + path.sep)) throw Error();
    const relative = path.relative(target, file);
    if (relative.split(path.sep).includes("node_modules") || !fs.statSync(file).isFile()) throw Error();
    const key = path.basename(target);
    if (Object.hasOwn(entries, key)) {
      if (entries[key] !== relative) throw Error();
    } else {
      entries[key] = relative;
      observe(target);
    }
  }
}

try {
  observe(process.argv[2]);
  process.stdout.write(JSON.stringify(entries));
} catch {
  process.stderr.write("clot: unresolvable package entry\n");
  process.exitCode = 2;
}
