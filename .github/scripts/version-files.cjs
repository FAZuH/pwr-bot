#!/usr/bin/env node
"use strict";
// Rewrite version markers in non-manifest files listed in .github/version-files.
// Marked lines carry the `x-release-version` comment: the script replaces one
// semver token on that line with the target version.
//
//   node .github/scripts/version-files.cjs --write --version 1.2.3
//   node .github/scripts/version-files.cjs --check --version 1.2.3

const fs = require("node:fs");
const path = require("node:path");

const MARKER = "x-release-version";
const MARKER_RE = /(?<![A-Za-z0-9_-])x-release-version(?![A-Za-z0-9_-])/;
const SEMVER_ID = "[0-9A-Za-z-]+";
const SEMVER_SOURCE = `v?\\d+\\.\\d+\\.\\d+(?:-${SEMVER_ID}(?:\\.${SEMVER_ID})*)?(?:\\+${SEMVER_ID}(?:\\.${SEMVER_ID})*)?`;
const SEMVER_BOUNDED = `(?<![0-9A-Za-z._])${SEMVER_SOURCE}(?![0-9A-Za-z_+-]|\\.[0-9A-Za-z._-])`;
const SEMVER_ALL = new RegExp(SEMVER_BOUNDED, "g");
const SEMVER_ONE = new RegExp(SEMVER_BOUNDED);
const DEFAULT_LIST = ".github/version-files";

const USAGE = `usage: version-files.cjs (--write|--check) --version <v> [--list <path>] [--root <dir>] [--paths-output <file>]

  --write           rewrite the listed files in place
  --check           exit 1 when a listed file is stale, without writing
  --version <v>     version to write (a leading v is stripped)
  --list <path>     list of repo-relative files (default: <root>/.github/version-files)
  --root <dir>      repository root (default: cwd)
  --paths-output <file>  write resolved repo-relative paths, one per line
  -h, --help        show this help`;

class UsageError extends Error {}

function normalizeVersion(raw) {
  const m = /^v?(\d+\.\d+\.\d+)$/.exec(String(raw).trim());
  if (!m) throw new UsageError(`invalid version: ${raw}`);
  return m[1];
}

function parseList(content) {
  const seen = new Set();
  const entries = [];
  for (const raw of String(content).split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    if (seen.has(line)) continue;
    seen.add(line);
    entries.push(line);
  }
  return entries;
}

function resolveEntry(root, realRoot, entry) {
  if (path.isAbsolute(entry)) throw new Error(`absolute path not allowed: ${entry}`);
  const resolved = path.resolve(root, entry);
  const rel = path.relative(root, resolved);
  if (rel === "" || rel === ".." || rel.startsWith(".." + path.sep) || path.isAbsolute(rel)) {
    throw new Error(`path escapes root: ${entry}`);
  }
  let real;
  try {
    real = fs.realpathSync(resolved);
  } catch (err) {
    if (err.code !== "ENOENT" && err.code !== "ENOTDIR") throw err;
    return { resolved, rel };
  }
  const realRel = path.relative(realRoot, real);
  if (realRel === "" || realRel === ".." || realRel.startsWith(".." + path.sep) || path.isAbsolute(realRel)) {
    throw new Error(`path escapes root: ${entry}`);
  }
  return { resolved: real, rel };
}

// One marked line gets exactly one semver token replaced: the last token
// before the marker, else the first token after it.
function rewriteLine(line, version) {
  const markerMatch = MARKER_RE.exec(line);
  if (!markerMatch) return { line, changed: false };
  const markerIndex = markerMatch.index;
  const before = line.slice(0, markerIndex);
  const after = line.slice(markerIndex + MARKER.length);
  let match = null;
  for (const m of before.matchAll(SEMVER_ALL)) match = m;
  let offset = match ? match.index : 0;
  if (!match) {
    match = SEMVER_ONE.exec(after);
    if (!match) throw new Error(`${MARKER} line has no semver token`);
    offset = markerIndex + MARKER.length + match.index;
  }
  const oldToken = match[0];
  const next = line.slice(0, offset) + version + line.slice(offset + oldToken.length);
  return { line: next, changed: oldToken !== version, old: oldToken, new: version };
}

function collectFiles(root, listContent) {
  const realRoot = fs.realpathSync(root);
  const files = [];
  const seen = new Set();
  for (const entry of parseList(listContent)) {
    const { resolved, rel } = resolveEntry(root, realRoot, entry);
    if (seen.has(resolved)) continue;
    seen.add(resolved);
    files.push({ resolved, rel });
  }
  return files;
}

function readFile(file, rel) {
  let stat = null;
  try {
    stat = fs.statSync(file);
  } catch (err) {
    if (err.code !== "ENOENT") throw err;
  }
  if (!stat) throw new Error(`listed file not found: ${rel}`);
  if (!stat.isFile()) throw new Error(`listed path is not a file: ${rel}`);
  return fs.readFileSync(file, "utf8");
}

function processFiles(files, version) {
  const results = [];
  for (const { resolved, rel } of files) {
    const original = readFile(resolved, rel);
    const stale = [];
    const lines = original.split("\n").map((line, index) => {
      let result;
      try {
        result = rewriteLine(line, version);
      } catch (err) {
        throw new Error(`${rel}:${index + 1}: ${err.message}`);
      }
      if (result.changed) stale.push({ line: index + 1, old: result.old, new: result.new });
      return result.line;
    });
    const updated = lines.join("\n");
    results.push({ resolved, rel, updated, stale, changed: updated !== original });
  }
  return results;
}

function parseArgs(argv) {
  const opts = { mode: null, version: null, list: null, root: null, pathsOutput: null, help: false };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    const value = () => {
      i += 1;
      if (i >= argv.length) throw new UsageError(`${arg} needs a value`);
      return argv[i];
    };
    switch (arg) {
      case "--write":
      case "--check": {
        const mode = arg.slice(2);
        if (opts.mode && opts.mode !== mode) throw new UsageError("choose either --write or --check, not both");
        opts.mode = mode;
        break;
      }
      case "--version": opts.version = value(); break;
      case "--list": opts.list = value(); break;
      case "--root": opts.root = value(); break;
      case "--paths-output": opts.pathsOutput = value(); break;
      case "-h":
      case "--help": opts.help = true; break;
      default: throw new UsageError(`unknown option: ${arg}`);
    }
  }
  return opts;
}

function writePathsOutput(file, paths) {
  if (!file) return;
  const out = path.resolve(file);
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, paths.length ? paths.join("\n") + "\n" : "");
}

function main() {
  let opts;
  try {
    opts = parseArgs(process.argv.slice(2));
    if (opts.help) {
      process.stdout.write(USAGE + "\n");
      return 0;
    }
    if (!opts.mode) throw new UsageError("missing --write or --check");
    if (opts.version === null) throw new UsageError("missing --version");
    opts.version = normalizeVersion(opts.version);
  } catch (err) {
    if (err instanceof UsageError) {
      process.stderr.write(`version-files: ${err.message}\n${USAGE}\n`);
      return 2;
    }
    throw err;
  }

  const root = path.resolve(opts.root || ".");
  const listPath = path.resolve(root, opts.list || DEFAULT_LIST);
  let listContent;
  try {
    listContent = fs.readFileSync(listPath, "utf8");
  } catch (err) {
    if (err.code === "ENOENT") {
      writePathsOutput(opts.pathsOutput, []);
      process.stdout.write(`version-files: no list at ${listPath}; skipping\n`);
      return 0;
    }
    throw err;
  }

  try {
    const files = collectFiles(root, listContent);
    writePathsOutput(opts.pathsOutput, files.map((file) => file.rel));
    const results = processFiles(files, opts.version);
    if (opts.mode === "check") {
      const stale = [];
      for (const r of results) {
        for (const s of r.stale) stale.push(`${r.rel}:${s.line}: ${s.old} -> ${s.new}`);
      }
      if (stale.length) {
        process.stdout.write(stale.join("\n") + "\n");
        process.stderr.write(`version-files: ${stale.length} stale line(s) at ${opts.version}\n`);
        return 1;
      }
      process.stdout.write(`version-files: all ${results.length} file(s) match ${opts.version}\n`);
      return 0;
    }
    let changedFiles = 0;
    let changedLines = 0;
    for (const r of results) {
      if (!r.changed) continue;
      fs.writeFileSync(r.resolved, r.updated);
      changedFiles += 1;
      changedLines += r.stale.length;
      process.stdout.write(`updated ${r.rel}\n`);
    }
    process.stdout.write(`version-files: ${changedFiles} file(s), ${changedLines} line(s) updated to ${opts.version}\n`);
    return 0;
  } catch (err) {
    process.stderr.write(`version-files: ${err.message}\n`);
    return 1;
  }
}

if (require.main === module) {
  process.exitCode = main();
}

module.exports = { normalizeVersion, parseList, rewriteLine };
