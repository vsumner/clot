// Minimal linker stand-in so archive extraction can be tested without a Nix build.
const fs = require("node:fs");
const path = require("node:path");
const out = process.env.out;
if (!fs.existsSync(path.join(out, "package.json"))) {
  throw new Error("missing extracted package.json");
}
