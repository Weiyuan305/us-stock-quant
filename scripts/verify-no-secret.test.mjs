import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import test from "node:test";
import { tmpdir } from "node:os";
import path from "node:path";

import { scanPaths } from "./verify-no-secret.mjs";

test("detects configured values without returning the secret text", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-secret-scan-"));
  const fixture = path.join(directory, "runtime.log");
  const secret = "known-test-provider-value-123456";
  await writeFile(fixture, `credential=${secret}\n`);
  try {
    const findings = await scanPaths([fixture], { secrets: [secret] });
    assert.deepEqual(findings, [fixture]);
    assert.equal(findings.join("\n").includes(secret), false);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("allows the documented example environment file", async () => {
  const findings = await scanPaths([path.resolve(".env.example")]);
  assert.deepEqual(findings, []);
});
