import { execFileSync } from "node:child_process";
import { readdir, readFile, stat } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const secretNames = [
  "ALPACA_API_KEY",
  "ALPACA_SECRET_KEY",
  "TWELVE_DATA_API_KEY",
  "SEC_USER_AGENT",
  "FINNHUB_API_KEY",
  "MARKETAUX_API_TOKEN",
  "ALPHA_VANTAGE_API_KEY",
  "NEWS_AI_API_KEY",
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

function isSensitivePath(file) {
  const basename = path.basename(file);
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
    || /^<[^>]+>$/.test(normalized)
    || /^\.{3}$/.test(normalized)
    || /^(?:key|secret|private|hidden|credential)(?:[-_ ](?:value|id|token|key|secret|detail|upstream))*$/i.test(
      normalized,
    )
    || /^(?:TEST_PLACEHOLDER(?:_[A-Z0-9]+)*|YOUR_[A-Z0-9_]+|EXAMPLE(?:_[A-Z0-9_]+)?|REDACTED|PLACEHOLDER)$/i.test(
      normalized,
    );
}

function isFixtureSource(file) {
  const normalized = file.split(path.sep).join("/");
  return normalized.startsWith("tests/")
    || normalized.includes("/tests/")
    || normalized.startsWith("backend/tests/")
    || /(?:^|\/)test[^/]*\.[^/]+$/i.test(normalized)
    || /\.test\.[^/]+$/i.test(normalized);
}

function containsCredentialContent(content, file) {
  if (isFixtureSource(file)) return false;
  for (const pattern of credentialPatterns) {
    pattern.lastIndex = 0;
    for (const match of content.matchAll(pattern)) {
      if (!isPlaceholder(match[1] ?? "")) return true;
    }
  }
  return environmentDumpPattern.test(content);
}

async function filesUnder(target) {
  try {
    const info = await stat(target);
    if (info.isFile()) return [target];
    if (!info.isDirectory()) return [];
    const entries = await readdir(target, { withFileTypes: true });
    const nested = await Promise.all(
      entries
        .filter((entry) => !["node_modules", ".git", ".venv"].includes(entry.name))
        .map((entry) => filesUnder(path.join(target, entry.name))),
    );
    return nested.flat();
  } catch {
    return [];
  }
}

export async function scanPaths(targets, options = {}) {
  const configured = options.secrets ?? secretNames.map((name) => process.env[name]).filter(
    (value) => typeof value === "string" && value.length >= 8 && !isPlaceholder(value),
  );
  const files = (await Promise.all(targets.map(filesUnder))).flat();
  const findings = [];
  for (const file of new Set(files)) {
    if (options.rejectSensitivePaths !== false && isSensitivePath(file)) {
      findings.push(path.resolve(file));
      continue;
    }
    let content;
    try {
      content = (await readFile(file)).toString("utf8");
    } catch {
      continue;
    }
    const exact = configured.some((secret) => content.includes(secret));
    const prefixed = prefixPatterns.some((pattern) => {
      pattern.lastIndex = 0;
      return pattern.test(content);
    });
    if (exact || prefixed || containsCredentialContent(content, file)) {
      findings.push(path.resolve(file));
    }
  }
  return findings.sort();
}

function trackedFiles() {
  try {
    return execFileSync("git", ["ls-files"], { encoding: "utf8" })
      .split("\n")
      .filter(Boolean);
  } catch {
    return [];
  }
}

async function main() {
  const targets = process.argv.slice(2);
  const findings = targets.length > 0
    ? await scanPaths(targets)
    : [
      ...await scanPaths(trackedFiles()),
      ...await scanPaths(["frontend/dist", "runtime"], { rejectSensitivePaths: false }),
    ];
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
