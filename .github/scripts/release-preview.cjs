#!/usr/bin/env node
"use strict";
// Preview the next release: the next tag plus its changelog body, computed
// from conventional commits. One implementation for the developer and for
// the release workflow.
//
//   node .github/scripts/release-preview.cjs                  # since the last tag
//   node .github/scripts/release-preview.cjs --from origin/main  # what this branch adds
//   node .github/scripts/release-preview.cjs --json
//
// Requires the dependencies in .github/package.json: npm ci --prefix .github

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const parser = require("conventional-commits-parser");
const writer = require("conventional-changelog-writer");
const { materialize } = require("./materialize-unreleased.cjs");

function git(repo, args) {
  return execFileSync("git", args, { cwd: repo, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
}

function listTags(repo) {
  return git(repo, ["tag", "-l", "v*", "--sort=-version:refname"]).split("\n").filter(Boolean);
}

function repoSlug(repo) {
  let url = "";
  try { url = git(repo, ["config", "--get", "remote.origin.url"]).trim(); } catch { /* no remote */ }
  const m = /github\.com[:/]([^/]+)\/([^/]+?)(?:\.git)?$/.exec(url);
  return m ? { owner: m[1], repository: m[2] } : { owner: "", repository: path.basename(repo) };
}

function readCommits(repo, from) {
  const range = from ? `${from}..HEAD` : "HEAD";
  const raw = git(repo, ["log", "--no-merges", "--format=%H%x00%cI%x00%s%x00%b%x1e", range, "--"]);
  return raw
    .split("\x1e")
    .map((chunk) => chunk.trim())
    .filter(Boolean)
    .map((chunk) => {
      const [hash, committerDate, subject, body] = chunk.split("\x00");
      return { hash: hash.trim(), committerDate: committerDate.trim(), message: `${subject}\n\n${body || ""}`.trim() };
    });
}

function bumpVersion(tag, releaseType) {
  const m = /^v?(\d+)\.(\d+)\.(\d+)$/.exec(tag || "");
  let major = m ? Number(m[1]) : 0;
  let minor = m ? Number(m[2]) : 0;
  let patch = m ? Number(m[3]) : 0;
  if (releaseType === "major") { major += 1; minor = 0; patch = 0; }
  else if (releaseType === "minor") { minor += 1; patch = 0; }
  else patch += 1;
  return `v${major}.${minor}.${patch}`;
}

function readMode(repo) {
  try {
    return fs.readFileSync(path.join(repo, ".github/changelog-mode"), "utf8").trim() || "auto";
  } catch {
    return "auto";
  }
}

// Pure-ish core: everything comes in through opts, git is only read.
async function preview(opts = {}) {
  const repo = path.resolve(opts.repo || process.cwd());
  const options = await require(path.join(repo, ".github/.config.cjs"));
  const tags = listTags(repo);
  const lastTag = tags[0] || "";
  // A forced tag that is already the latest tag is a retry of a published
  // release: regenerate its notes from the previous tag, not an empty range.
  const forcedExistingTag = Boolean(opts.tag && opts.tag === lastTag);
  const rangeFrom = opts.from || (forcedExistingTag ? (tags[1] || "") : lastTag);
  const commits = readCommits(repo, rangeFrom);
  const parsed = commits.map((c) => {
    const commit = parser.sync(c.message, options.parserOpts || {});
    commit.hash = c.hash;
    commit.committerDate = c.committerDate;
    return commit;
  });

  const releaseType = opts.bump || options.whatBump(parsed).releaseType;
  const nextTag = opts.tag || bumpVersion(lastTag, releaseType);
  // A forced tag is an explicit release request, even with no new commits.
  const skipped = parsed.length === 0 && !opts.tag;
  const mode = opts.mode || readMode(repo);
  const date = opts.date || new Date().toISOString().slice(0, 10);
  const { owner, repository } = repoSlug(repo);

  const context = {
    version: nextTag.replace(/^v/, ""),
    currentTag: nextTag,
    previousTag: rangeFrom || "",
    host: "https://github.com",
    owner,
    repository,
    linkCompare: Boolean(rangeFrom),
    linkReferences: true,
    date,
  };

  let changelog = "";
  if (!skipped) {
    changelog = (await writer.parseArray(parsed, context, options.writerOpts || {})).trim();
  }

  const changelogPath = path.resolve(repo, opts.changelog || "CHANGELOG.md");
  const readChangelog = () => {
    try {
      return fs.readFileSync(changelogPath, "utf8");
    } catch (err) {
      if (err.code === "ENOENT") return "";
      throw err;
    }
  };

  let body = changelog;
  if (!skipped && mode === "manual") {
    const materialized = materialize(readChangelog(), { version: nextTag, date });
    body = materialized.body;
    if (opts.writeChangelog) fs.writeFileSync(changelogPath, materialized.changelog);
  } else if (!skipped && opts.writeChangelog) {
    const existing = readChangelog().replace(/^\n+/, "");
    fs.writeFileSync(changelogPath, existing ? `${changelog}\n\n${existing}` : `${changelog}\n`);
  }
  if (opts.bodyFile) body = fs.readFileSync(path.resolve(repo, opts.bodyFile), "utf8").trim();

  return { tag: nextTag, skipped, mode, changelog: body, commits: parsed.length, from: rangeFrom };
}

function writeGithubOutput(file, result) {
  // A changelog line equal to the delimiter would end the heredoc early and
  // let the rest of the notes be parsed as outputs. Keep the delimiter unique
  // per write and absent from the body.
  let delimiter = `EOF_${process.pid}_${Date.now()}`;
  while (result.changelog.includes(delimiter)) delimiter += "_";
  const lines = [
    `tag=${result.tag}`,
    `skipped=${result.skipped}`,
    `mode=${result.mode}`,
    `changelog<<${delimiter}`,
    result.changelog,
    delimiter,
    "",
  ];
  fs.appendFileSync(file, lines.join("\n"));
}

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    const next = () => {
      i += 1;
      if (i >= argv.length) throw new Error(`${arg} needs a value`);
      return argv[i];
    };
    switch (arg) {
      case "--from": opts.from = next(); break;
      case "--tag": opts.tag = next(); break;
      case "--bump": opts.bump = next(); break;
      case "--mode": opts.mode = next(); break;
      case "--body-file": opts.bodyFile = next(); break;
      case "--changelog": opts.changelog = next(); break;
      case "--write-changelog": opts.writeChangelog = true; break;
      case "--repo": opts.repo = next(); break;
      case "--json": opts.json = true; break;
      case "--github-output": opts.githubOutput = next(); break;
      case "-h": case "--help": opts.help = true; break;
      default: throw new Error(`unknown option: ${arg}`);
    }
  }
  return opts;
}

const HELP = `usage: release-preview.cjs [options]

  --from <ref>      start of the commit range (default: latest v* tag)
  --tag <vX.Y.Z>    force the next version
  --bump <type>     major | minor | patch (default: whatBump from .config.cjs)
  --mode <mode>     auto | manual (default: .github/changelog-mode, else auto)
  --body-file <f>   use this body instead of the generated one
  --changelog <f>   CHANGELOG.md path (default: CHANGELOG.md)
  --write-changelog update CHANGELOG.md in place instead of only printing
  --repo <dir>      repository to inspect (default: cwd)
  --json            print {tag, skipped, mode, changelog} as JSON
  --github-output <f>  append tag/skipped/mode/changelog to a GITHUB_OUTPUT file
  -h, --help        show this help`;

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help) { process.stdout.write(HELP + "\n"); return; }
  const result = await preview(opts);
  if (opts.githubOutput) writeGithubOutput(opts.githubOutput, result);
  if (opts.json) {
    process.stdout.write(JSON.stringify({ tag: result.tag, skipped: result.skipped, mode: result.mode, changelog: result.changelog }, null, 2) + "\n");
    return;
  }
  process.stdout.write(`next version: ${result.tag}${result.skipped ? " (nothing to release)" : ""}\nrange: ${result.from || "HEAD"}..HEAD (${result.commits} commits, mode: ${result.mode})\n\n`);
  if (result.changelog) process.stdout.write(result.changelog + "\n");
}

if (require.main === module) {
  main().catch((err) => {
    process.stderr.write(`release-preview: ${err.message}\n`);
    process.exit(1);
  });
}

module.exports = { preview, bumpVersion };
