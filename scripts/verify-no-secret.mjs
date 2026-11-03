import { execFileSync } from "node:child_process";
import { readdir, readFile, stat } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { gunzipSync } from "node:zlib";

const DEFAULT_MAX_SCANNED_BYTES = 100 * 1024 * 1024;
const DEFAULT_MAX_COMPRESSED_BYTES = 100 * 1024 * 1024;

const secretNames = [
  "ALPACA_API_KEY",
  "ALPACA_SECRET_KEY",
  "TWELVE_DATA_API_KEY",
  "MASSIVE_API_KEY",
  "SEC_USER_AGENT",
  "FINNHUB_API_KEY",
  "FFIEC_PWS_TOKEN",
  "MARKETAUX_API_TOKEN",
  "ALPHA_VANTAGE_API_KEY",
  "NEWS_AI_API_KEY",
  "AGENT_MODEL_API_KEY",
  "OPENAI_API_KEY",
  "OPENAI_COMPATIBLE_API_KEY",
  "GITHUB_TOKEN",
];

const prefixPatterns = [
  /AKIA[A-Z0-9]{16}/g,
  /(?:APCA|ALPACA)[_-]?(?:KEY|SECRET)[=:][A-Za-z0-9_\-]{16,}/gi,
  /(?:pk|sk)_[a-zA-Z0-9]{24,}/g,
];

const credentialPatterns = [
  /\bauthorization\s*:\s*(?:(?:bearer|basic|token|apikey)\s+)?([^\s"'`]+)/gi,
  /(?:[?&])(?:api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password)=([^&#\s"'`]+)/gi,
];

const environmentDumpPattern =
  /^\s*(?:-\s*)?(?:run:\s*)?(?:sudo\s+)?(?:env|printenv|export\s+-p|declare\s+-x|set)(?:\s*(?:$|[#|;&>]))/m;

const sensitiveBasenames = new Set([
  "news-state.jsonl.gz",
  "news-report.json",
  "quant.sqlite3",
]);

function isSensitivePath(file, allowedBasenames) {
  const basename = path.basename(file);
  if (allowedBasenames.has(basename)) return false;
  if (sensitiveBasenames.has(basename)) return true;
  if (basename === ".env.example" || basename.endsWith(".env.example")) return false;
  return basename === ".env" || basename.startsWith(".env.");
}

function isPlaceholder(value) {
  const normalized = value.trim();
  return normalized.length === 0
    || /@example\.(?:com|test)\b/i.test(normalized)
    || /^\$\{[^}]+\}$/.test(normalized)
    || /^\$\{\{[^}]+\}\}$/.test(normalized)
    || /^\{[A-Z][A-Z0-9_]*\}$/.test(normalized)
    || /^<[^>]+>$/.test(normalized)
    || /^\.{3}$/.test(normalized)
    || /^(?:key|secret|private|hidden|credential)(?:[-_ ](?:value|id|token|key|secret|detail|upstream))*$/i.test(
      normalized,
    )
    || /^(?:discarded|must-not-persist)$/i.test(normalized)
    || /^(?:TEST_PLACEHOLDER(?:_[A-Z0-9]+)*|YOUR_[A-Z0-9_]+|EXAMPLE(?:_[A-Z0-9_]+)?|REDACTED|PLACEHOLDER)$/i.test(
      normalized,
    );
}

function containsCredentialContent(content) {
  for (const pattern of credentialPatterns) {
    pattern.lastIndex = 0;
    for (const match of content.matchAll(pattern)) {
      if (!isPlaceholder(match[1] ?? "")) return true;
    }
  }
  return environmentDumpPattern.test(content);
}

async function filesUnder(target, options = {}) {
  try {
    const info = await (options.stat ?? stat)(target);
    if (info.isFile()) return { files: [target], failures: [] };
    if (!info.isDirectory()) return { files: [], failures: [path.resolve(target)] };
    const entries = await (options.readdir ?? readdir)(target, { withFileTypes: true });
    const nested = await Promise.all(
      entries
        .filter((entry) => !["node_modules", ".git", ".venv"].includes(entry.name))
        .map((entry) => filesUnder(path.join(target, entry.name), {
          ...options,
          allowMissing: false,
        })),
    );
    return {
      files: nested.flatMap((result) => result.files),
      failures: nested.flatMap((result) => result.failures),
    };
  } catch (error) {
    if (options.allowMissing === true && error?.code === "ENOENT") {
      return { files: [], failures: [] };
    }
    return { files: [], failures: [path.resolve(target)] };
  }
}

export async function scanPaths(targets, options = {}) {
  const configured = options.secrets ?? secretNames.map((name) => process.env[name]).filter(
    (value) => typeof value === "string" && value.length >= 8 && !isPlaceholder(value),
  );
  const boundaries = {
    allowMissing: options.allowMissing === true,
    readdir: options.readdir,
    stat: options.stat,
  };
  const discovered = await Promise.all(targets.map((target) => filesUnder(target, boundaries)));
  const files = discovered.flatMap((result) => result.files);
  const findings = discovered.flatMap((result) => result.failures);
  const fileReader = options.readFile ?? readFile;
  const maxDecompressedBytes = options.maxDecompressedBytes ?? DEFAULT_MAX_SCANNED_BYTES;
  const maxCompressedBytes = options.maxCompressedBytes ?? DEFAULT_MAX_COMPRESSED_BYTES;
  const allowedSensitiveBasenames = new Set(options.allowedSensitiveBasenames ?? []);
  for (const file of new Set(files)) {
    if (
      options.rejectSensitivePaths !== false
      && isSensitivePath(file, allowedSensitiveBasenames)
    ) {
      findings.push(path.resolve(file));
      continue;
    }
    let content;
    try {
      const info = await (options.stat ?? stat)(file);
      if (!info.isFile() || info.size > maxCompressedBytes) {
        findings.push(path.resolve(file));
        continue;
      }
      const raw = await fileReader(file);
      const bytes = Buffer.isBuffer(raw) ? raw : Buffer.from(raw);
      if (bytes.length > maxCompressedBytes) {
        findings.push(path.resolve(file));
        continue;
      }
      content = path.basename(file) === "news-state.jsonl.gz"
        ? gunzipSync(bytes, { maxOutputLength: maxDecompressedBytes }).toString("utf8")
        : bytes.toString("utf8");
    } catch {
      findings.push(path.resolve(file));
      continue;
    }
    const exact = configured.some((secret) => content.includes(secret));
    const prefixed = prefixPatterns.some((pattern) => {
      pattern.lastIndex = 0;
      return pattern.test(content);
    });
    if (exact || prefixed || containsCredentialContent(content)) {
      findings.push(path.resolve(file));
    }
  }
  return findings.sort();
}

function trackedFiles() {
  return execFileSync("git", ["ls-files"], { encoding: "utf8" })
    .split("\n")
    .filter(Boolean);
}

async function main() {
  let findings;
  try {
    const targets = process.argv.slice(2);
    findings = targets.length > 0
      ? await scanPaths(targets)
      : [
        ...await scanPaths(trackedFiles()),
        ...await scanPaths(["frontend/dist", "runtime"], {
          allowedSensitiveBasenames: [
            "news-state.jsonl.gz",
            "news-report.json",
            "quant.sqlite3",
          ],
          allowMissing: true,
        }),
        ...await scanPaths([
          "build/desktop/core/northstar-core/northstar-core",
          "build/desktop/agent/northstar-agent/northstar-agent",
          "build/desktop/build-info.json",
          "dist/Northstar-0.2.0-manifest.json",
        ], { allowMissing: true }),
      ];
  } catch {
    console.error("Secret scan could not complete.");
    process.exitCode = 1;
    return;
  }
  const uniqueFindings = [...new Set(findings)].sort();
  if (uniqueFindings.length > 0) {
    console.error("Provider secret material found in:");
    uniqueFindings.forEach((file) => console.error(file));
    process.exitCode = 1;
    return;
  }
  console.log("No provider secrets found.");
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  await main();
}
