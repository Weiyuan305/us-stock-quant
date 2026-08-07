import { execFileSync } from "node:child_process";
import { readdir, readFile, stat } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const secretNames = [
  "ALPACA_API_KEY",
  "ALPACA_SECRET_KEY",
  "TWELVE_DATA_API_KEY",
  "SEC_USER_AGENT",
];

const prefixPatterns = [
  /AKIA[A-Z0-9]{16}/g,
  /(?:APCA|ALPACA)[_-]?(?:KEY|SECRET)[=:][A-Za-z0-9_\-]{16,}/gi,
  /(?:pk|sk)_[a-zA-Z0-9]{24,}/g,
];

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
    (value) => typeof value === "string" && value.length >= 8,
  );
  const files = (await Promise.all(targets.map(filesUnder))).flat();
  const findings = [];
  for (const file of new Set(files)) {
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
    if (exact || prefixed) findings.push(path.resolve(file));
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
  const scanTargets = targets.length > 0
    ? targets
    : [...trackedFiles(), "frontend/dist", "runtime"];
  const findings = await scanPaths(scanTargets);
  if (findings.length > 0) {
    console.error("Provider secret material found in:");
    findings.forEach((file) => console.error(file));
    process.exitCode = 1;
    return;
  }
  console.log("No provider secrets found.");
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  await main();
}
