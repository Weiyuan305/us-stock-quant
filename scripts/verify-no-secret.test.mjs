import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import test from "node:test";
import { tmpdir } from "node:os";
import path from "node:path";
import { gzipSync } from "node:zlib";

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

test("detects a configured Massive key through the default environment list", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-massive-secret-"));
  const fixture = path.join(directory, "provider.log");
  const secret = "massive-test-provider-value-123456";
  const previous = process.env.MASSIVE_API_KEY;
  process.env.MASSIVE_API_KEY = secret;
  await writeFile(fixture, `provider=${secret}\n`);
  try {
    const findings = await scanPaths([fixture]);
    assert.deepEqual(findings, [fixture]);
    assert.equal(findings.join("\n").includes(secret), false);
  } finally {
    if (previous === undefined) delete process.env.MASSIVE_API_KEY;
    else process.env.MASSIVE_API_KEY = previous;
    await rm(directory, { recursive: true, force: true });
  }
});

test("detects an Agent model key through the default environment list", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-agent-secret-"));
  const fixture = path.join(directory, "agent.log");
  const secret = "agent-model-test-provider-value-123456";
  const previous = process.env.OPENAI_COMPATIBLE_API_KEY;
  process.env.OPENAI_COMPATIBLE_API_KEY = secret;
  await writeFile(fixture, `agent=${secret}\n`);
  try {
    const findings = await scanPaths([fixture]);
    assert.deepEqual(findings, [fixture]);
    assert.equal(findings.join("\n").includes(secret), false);
  } finally {
    if (previous === undefined) delete process.env.OPENAI_COMPATIBLE_API_KEY;
    else process.env.OPENAI_COMPATIBLE_API_KEY = previous;
    await rm(directory, { recursive: true, force: true });
  }
});

test("allows the documented example environment file", async () => {
  const findings = await scanPaths([path.resolve(".env.example")]);
  assert.deepEqual(findings, []);
});

test("detects an FFIEC PWS token through the default environment list", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-ffiec-secret-"));
  const fixture = path.join(directory, "bank-provider.log");
  const secret = "ffiec-test-token-value-123456";
  const previous = process.env.FFIEC_PWS_TOKEN;
  process.env.FFIEC_PWS_TOKEN = secret;
  await writeFile(fixture, `provider=${secret}\n`);
  try {
    assert.deepEqual(await scanPaths([fixture]), [fixture]);
  } finally {
    if (previous === undefined) delete process.env.FFIEC_PWS_TOKEN;
    else process.env.FFIEC_PWS_TOKEN = previous;
    await rm(directory, { recursive: true, force: true });
  }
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

test("gunzips runtime news state before applying normal secret detection", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-gzip-secret-"));
  const fixture = path.join(directory, "news-state.jsonl.gz");
  const secret = "known-gzip-provider-value-123456";
  await writeFile(fixture, gzipSync(`credential=${secret}\n`));
  try {
    const findings = await scanPaths([fixture], {
      allowedSensitiveBasenames: ["news-state.jsonl.gz"],
      secrets: [secret],
    });
    assert.deepEqual(findings, [fixture]);
    await writeFile(fixture, gzipSync("safe-public-state\n"));
    assert.deepEqual(
      await scanPaths([fixture], {
        allowedSensitiveBasenames: ["news-state.jsonl.gz"],
        secrets: [],
      }),
      [],
    );
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("fails closed for corrupt or over-limit runtime news state", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-gzip-invalid-"));
  const corrupt = path.join(directory, "news-state.jsonl.gz");
  const oversized = path.join(directory, "oversized", "news-state.jsonl.gz");
  await writeFile(corrupt, Buffer.from([0x1f, 0x8b, 0x00, 0x01]));
  await mkdir(path.dirname(oversized), { recursive: true });
  await writeFile(oversized, gzipSync("content-exceeds-test-limit"));
  try {
    const findings = await scanPaths([corrupt, oversized], {
      allowedSensitiveBasenames: ["news-state.jsonl.gz"],
      secrets: [],
      maxDecompressedBytes: 8,
    });
    assert.deepEqual(findings, [corrupt, oversized].sort());
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("does not exempt test or fixture paths from credential heuristics", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-test-path-"));
  const fixture = path.join(directory, "test-provider-fixture.py");
  const attack = ["Author", "ization: Bearer credential-bearing-test-path-123"].join("");
  await writeFile(fixture, `${attack}\n`);
  try {
    assert.deepEqual(await scanPaths([fixture], { secrets: [] }), [fixture]);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("fails closed for stat and read errors while allowing explicit optional absence", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "northstar-io-errors-"));
  const missing = path.join(directory, "missing.log");
  const unreadable = path.join(directory, "unreadable.log");
  await writeFile(unreadable, "benign\n");
  try {
    assert.deepEqual(await scanPaths([missing], { secrets: [] }), [missing]);
    assert.deepEqual(await scanPaths([missing], { secrets: [], allowMissing: true }), []);
    assert.deepEqual(
      await scanPaths([unreadable], {
        secrets: [],
        readFile: async () => {
          throw new Error("credential-bearing-read-error");
        },
      }),
      [unreadable],
    );
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
