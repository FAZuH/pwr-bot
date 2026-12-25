# Commit & Changelog Conventions

The changelog is generated from your commits automatically. Generation uses
the stock `conventional-changelog-conventionalcommits` preset. The only
custom behavior in `.config.cjs` is the version bump logic.

## Commit message format

Write commits in [Conventional Commits](https://www.conventionalcommits.org/)
format:

```
<type>(<scope>): <subject>
```

- `type` — the type of change (see below)
- `scope` — optional; the part of the codebase you changed
- `subject` — a short description of the change

The type decides the changelog section. The scope shows in the entry. The
subject becomes the entry text.

Example:

```
feat(api): add user search endpoint
fix(parser): handle empty input
```

## Which commits appear

These types create changelog entries:

| Type | Section heading | Meaning |
|------|-----------------|---------|
| `feat` | Features | A new user-facing feature |
| `fix` | Bug Fixes | A bug fix |
| `perf` | Performance Improvements | A performance improvement |
| `revert` | Reverts | A reverted change |

These types do NOT create entries:

```
docs, style, chore, refactor, test, build, ci
```

The exclusion is intentional. These commits appear often, and including
them hides the user-facing entries.

## Bump control

A manual release dispatch picks the bump (`patch`, `minor` or `major`), and
the release uses that input. A local preview without `--bump` derives the
bump from the commit subject:

| Subject | Bump |
|---------|------|
| `chore!(major): ...` | major |
| `chore!(minor): ...` | minor |
| anything else | patch |

Example: `chore!(major): drop the legacy config format` previews the next
major version but creates no entry.

A visible commit can also declare a breaking change. Add `!` after the type,
or add a `BREAKING CHANGE:` footer to the body. The changelog then shows the
entry under a "Breaking Changes" section.

In Rust projects, workspace members (crates) are bumped independently. The
Rust release workflow detects changed members by file path under
`crates/<member>/`, not by commit scope. Commit scope is a human-readable
convention. It has no effect on the bump logic.

## Per-repo changelog mode

Each project chooses how its CHANGELOG.md is maintained. Create a
`.github/changelog-mode` file in the project repo. The file holds one word:
`auto` or `manual`. A missing file means `auto`.

**auto** (default) — the release workflow regenerates CHANGELOG.md from the
commits and includes it in the release commit it brings back to main by PR.

**manual** — the release workflow does NOT generate CHANGELOG.md. On
release, it renames the topmost `## [Unreleased]` section to
`## <version> (<date>)` and includes the change in the release commit. The
GitHub release body and the Discord embed read the renamed section. The bump
is the one chosen at dispatch and the tag is created in the same run. The
preview script materializes the same section, so you can check the release
body before releasing.

If the topmost section is not `## [Unreleased]` (or the file has none), the
tooling inserts one before materializing it. The inserted section is then
renamed in the same release, so the release body is just the version heading;
it never shows a previous release's notes. Add and populate a
`## [Unreleased]` section during development so the preview and release body
carry the real entries.

The file is project-local. `sync.sh` never ships it, and never pulls it.

## Previewing the next release

The release tooling posts no preview comment on pull requests. Run the
preview script instead:

```sh
npm ci --prefix .github   # once: installs the pinned dependencies
node .github/scripts/release-preview.cjs
```

The script prints the next version and the changelog body the release will
publish. The Rust, Python, TypeScript and release module release workflows
all run the same script, so their previews and releases cannot drift apart.

By default the range is the latest `v*` tag up to `HEAD`. Useful flags:

```sh
node .github/scripts/release-preview.cjs --from origin/main    # only what this branch adds
node .github/scripts/release-preview.cjs --bump minor          # force the bump type
node .github/scripts/release-preview.cjs --tag v2.0.0          # force the version
node .github/scripts/release-preview.cjs --body-file notes.md  # replace the body
node .github/scripts/release-preview.cjs --json                # machine-readable output
```

`--bump` replaces the old `## Bump` PR comment override and `--body-file`
replaces `## Override Changelog`. The flags apply in both modes. In `manual`
mode the body is the `[Unreleased]` section renamed to
`## <version> (<date>)`.

## Generated vs manual

| Aspect | auto | manual |
|--------|------|--------|
| CHANGELOG.md | generated and committed by the release | hand-written; `[Unreleased]` header renamed to version + date by the release |
| GitHub release body | generated changelog | renamed `[Unreleased]` section (version + date) |
| Discord embed | generated changelog | renamed `[Unreleased]` section (version + date) |
| Preview | `release-preview.cjs` output | `release-preview.cjs` materialized body |
| Version bump and tag | dispatch bump input, automatic tag | dispatch bump input, automatic tag |
