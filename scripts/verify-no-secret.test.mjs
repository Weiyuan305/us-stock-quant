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

test("rejects portable artifacts, database files, and private environment files by path", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-sensitive-paths-"));
  const blockedNames = [
    "news-state.jsonl.gz",
    "news-report.json",
    "quant.sqlite3",
    ".env",
    ".env.local",
  ];
  try {
    for (const name of blockedNames) {
      const fixture = path.join(directory, name);
      await writeFile(fixture, "benign-looking-content\n");
      assert.deepEqual(await scanPaths([fixture], { secrets: [] }), [fixture]);
    }
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("rejects authorization headers and credential query parameters without echoing them", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-credential-content-"));
  const headerFile = path.join(directory, "header.log");
  const queryFile = path.join(directory, "query.log");
  const header = ["Author", "ization: Bearer credential-bearing-value-123"].join("");
  const query = ["https://example.test/feed?", "api_key=credential-bearing-value-456"].join("");
  await writeFile(headerFile, `${header}\n`);
  await writeFile(queryFile, `${query}\n`);
  try {
    const findings = await scanPaths([headerFile, queryFile], { secrets: [] });
    assert.deepEqual(findings, [headerFile, queryFile].sort());
    assert.equal(findings.join("\n").includes("credential-bearing-value"), false);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("rejects shell commands that dump the process environment", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-env-dump-"));
  const fixture = path.join(directory, "workflow.yml");
  const dumpCommand = ["run: ", "print", "env"].join("");
  await writeFile(fixture, `${dumpCommand}\n`);
  try {
    assert.deepEqual(await scanPaths([fixture], { secrets: [] }), [fixture]);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("allows example environment names and explicit fixture placeholders", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-placeholders-"));
  const example = path.join(directory, ".env.example");
  const fixture = path.join(directory, "provider-fixture.json");
  const placeholderHeader = ["Author", "ization: Bearer TEST_PLACEHOLDER_TOKEN"].join("");
  const placeholderQuery = ["https://example.test/feed?", "token=YOUR_TOKEN_HERE"].join("");
  await writeFile(example, "ALPACA_API_KEY=\nNEWS_AI_API_KEY=\n");
  await writeFile(fixture, `${placeholderHeader}\n${placeholderQuery}\n`);
  try {
    assert.deepEqual(await scanPaths([example, fixture], { secrets: [] }), []);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
