#!/usr/bin/env node
"use strict";
// Reject Cargo.lock updates that touch packages outside our own manifests.
// A release version bump must only rewrite workspace member entries, never
// re-resolve external dependencies.
//
//   node cargo-lock-guard.cjs assert --before old.lock --after new.lock --allow pkg-a,pkg-b

const fs = require("node:fs");

function parseLockfile(text) {
  const packages = [];
  let current = null;
  const flush = () => {
    if (current && current.name) packages.push(current);
    current = null;
  };
  for (const raw of String(text).split(/\r?\n/)) {
    const line = raw.trim();
    if (line === "[[package]]") {
      flush();
      current = { name: "", version: "", source: "", checksum: "" };
      continue;
    }
    if (!current) continue;
    if (/^\[/.test(line)) {
      flush();
      continue;
    }
    const m = /^([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"$/.exec(line);
    if (!m) continue;
    if (m[1] === "name") current.name = m[2];
    else if (m[1] === "version") current.version = m[2];
    else if (m[1] === "source") current.source = m[2];
    else if (m[1] === "checksum") current.checksum = m[2];
  }
  flush();
  return packages;
}

function entryKey(entry) {
  return entry.version + "\0" + entry.source + "\0" + entry.checksum;
}

function sameEntry(a, b) {
  return entryKey(a) === entryKey(b);
}

function describe(entry) {
  let text = entry.version;
  if (entry.source) text += ` (${entry.source})`;
  if (entry.checksum) text += ` [${entry.checksum}]`;
  return text;
}

function groupByName(packages) {
  const map = new Map();
  for (const pkg of packages) {
    if (!map.has(pkg.name)) map.set(pkg.name, []);
    map.get(pkg.name).push({ version: pkg.version, source: pkg.source, checksum: pkg.checksum });
  }
  for (const entries of map.values()) {
    entries.sort((a, b) => (entryKey(a) < entryKey(b) ? -1 : entryKey(a) > entryKey(b) ? 1 : 0));
  }
  return map;
}

function diffLockfiles(before, after, allow) {
  const beforeMap = groupByName(parseLockfile(before));
  const afterMap = groupByName(parseLockfile(after));
  const names = [...new Set([...beforeMap.keys(), ...afterMap.keys()])].sort();
  const errors = [];
  const allowed = [];

  for (const name of names) {
    const oldEntries = beforeMap.get(name) || [];
    const newEntries = afterMap.get(name) || [];
    const remainingOld = oldEntries.slice();
    const remainingNew = newEntries.slice();
    // Cancel unchanged entries first so allowed names are judged only by
    // what actually changed.
    for (let i = remainingOld.length - 1; i >= 0; i--) {
      const match = remainingNew.findIndex((entry) => sameEntry(entry, remainingOld[i]));
      if (match !== -1) {
        remainingNew.splice(match, 1);
        remainingOld.splice(i, 1);
      }
    }
    if (remainingOld.length === 0 && remainingNew.length === 0) continue;

    // Only source-less local packages may be excused by name in --allow.
    // Registry or git packages must always be compared strictly, even when a
    // local manifest has the same name.
    const strictOld = [];
    const strictNew = [];
    let excused = false;
    for (const entry of remainingOld) {
      if (allow.has(name) && entry.source === "") {
        excused = true;
        continue;
      }
      strictOld.push(entry);
    }
    for (const entry of remainingNew) {
      if (allow.has(name) && entry.source === "") {
        excused = true;
        continue;
      }
      strictNew.push(entry);
    }
    if (strictOld.length === 0 && strictNew.length === 0) {
      if (excused) allowed.push(name);
      continue;
    }

    const count = Math.max(strictOld.length, strictNew.length);
    for (let i = 0; i < count; i++) {
      const oldEntry = strictOld[i];
      const newEntry = strictNew[i];
      if (oldEntry && newEntry) {
        errors.push(`::error::cargo-lock-guard: ${name}: ${describe(oldEntry)} -> ${describe(newEntry)}`);
      } else if (oldEntry) {
        errors.push(`::error::cargo-lock-guard: ${name}: ${describe(oldEntry)} -> (removed)`);
      } else {
        errors.push(`::error::cargo-lock-guard: ${name}: (added) -> ${describe(newEntry)}`);
      }
    }
  }

  return { errors, allowed };
}

function parseArgs(argv) {
  const [command, ...rest] = argv;
  if (command !== "assert") throw new Error(`unknown command: ${command || "(none)"}`);
  const opts = { allow: new Set() };
  for (let i = 0; i < rest.length; i++) {
    const arg = rest[i];
    const next = () => {
      i += 1;
      if (i >= rest.length) throw new Error(`${arg} needs a value`);
      return rest[i];
    };
    switch (arg) {
      case "--before": opts.before = next(); break;
      case "--after": opts.after = next(); break;
      case "--allow":
        for (const name of next().split(",")) {
          const trimmed = name.trim();
          if (trimmed) opts.allow.add(trimmed);
        }
        break;
      default: throw new Error(`unknown option: ${arg}`);
    }
  }
  if (!opts.before || !opts.after) throw new Error("--before and --after are required");
  return opts;
}

function readLockfile(file) {
  try {
    return fs.readFileSync(file, "utf8");
  } catch (err) {
    if (err.code === "ENOENT") throw new Error(`lockfile not found: ${file}`);
    throw err;
  }
}

function main(argv) {
  const opts = parseArgs(argv);
  const before = readLockfile(opts.before);
  const after = readLockfile(opts.after);
  const { errors, allowed } = diffLockfiles(before, after, opts.allow);
  if (errors.length > 0) {
    for (const line of errors) process.stderr.write(line + "\n");
    process.stderr.write(`cargo-lock-guard: ${errors.length} unexpected package change(s) outside --allow\n`);
    return 1;
  }
  const suffix = allowed.length > 0 ? ` (allowed: ${allowed.join(", ")})` : "";
  process.stdout.write(`cargo-lock-guard: no unexpected package changes${suffix}\n`);
  return 0;
}

if (require.main === module) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (err) {
    process.stderr.write(`::error::cargo-lock-guard: ${err.message}\n`);
    process.exit(1);
  }
}

module.exports = { parseLockfile, diffLockfiles };
