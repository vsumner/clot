const fs = require("node:fs");
const zlib = require("node:zlib");

const MAX_MEMBERS = 5000;
const MAX_BYTES = 100 << 20;

function fail(message) {
  console.error("clot: " + message);
  process.exit(1);
}

function octal(header, start, length) {
  const text = header.slice(start, start + length).toString("ascii").replace(/\0.*$/, "").trim();
  if (!text) return 0;
  if (!/^[0-7]+$/.test(text)) fail("invalid tar size");
  return parseInt(text, 8);
}

function pax(data) {
  const values = {};
  let offset = 0;
  while (offset < data.length) {
    const space = data.indexOf(0x20, offset);
    if (space < 0) break;
    const length = Number(data.slice(offset, space).toString("ascii"));
    if (!Number.isInteger(length) || length <= 0) fail("invalid tar header");
    const record = data.slice(space + 1, offset + length - 1).toString("utf8");
    const split = record.indexOf("=");
    if (split > 0) values[record.slice(0, split)] = record.slice(split + 1);
    offset += length;
  }
  return values;
}

function inspect(path) {
  let raw;
  try {
    raw = zlib.gunzipSync(fs.readFileSync(path));
  } catch {
    fail("invalid archive");
  }
  let offset = 0;
  let members = 0;
  let total = 0;
  let extra = {};
  while (offset + 512 <= raw.length) {
    const header = raw.subarray(offset, offset + 512);
    offset += 512;
    if (header.every(byte => byte === 0)) break;
    const type = String.fromCharCode(header[156] || 0);
    const size = extra.size != null ? Number(extra.size) : octal(header, 124, 12);
    if (!Number.isFinite(size) || size < 0) fail("invalid tar size");
    const data = raw.subarray(offset, offset + size);
    offset += Math.ceil(size / 512) * 512;
    if (type === "x" || type === "g" || type === "L" || type === "K") {
      extra = type === "x" || type === "g" ? { ...extra, ...pax(data) } : extra;
      continue;
    }
    members += 1;
    total += size;
    if (members > MAX_MEMBERS || total > MAX_BYTES) fail("archive too large");
    const regular = type === "0" || type === "\0" || type === "7";
    if (!regular && type !== "5") fail("unsupported archive member");
    extra = {};
  }
}

inspect(process.argv[2]);
