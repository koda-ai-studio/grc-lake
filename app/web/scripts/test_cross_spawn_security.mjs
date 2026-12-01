import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const eslintRequire = createRequire(require.resolve("eslint"));
const spawnRequire = createRequire(eslintRequire.resolve("cross-spawn"));
const resolverPath = spawnRequire.resolve("./lib/util/resolveCommand");
require(resolverPath);
require.cache[resolverPath].exports = () => "C:\\synthetic\\tool.cmd";
const platform = Object.getOwnPropertyDescriptor(process, "platform");
Object.defineProperty(process, "platform", { value: "win32" });
const parse = spawnRequire("./lib/parse");
Object.defineProperty(process, "platform", platform);

test("Windows batch arguments reject line breaks before spawning", () => {
  for (const input of ["first\nsecond", "first\rsecond"]) {
    assert.throws(() => parse("tool.cmd", [input]), TypeError);
  }
});

test("Windows batch commands disable delayed variable expansion", () => {
  const parsed = parse("tool.cmd", ["ordinary argument"]);
  assert.ok(parsed.args.includes("/v:off"));
});
