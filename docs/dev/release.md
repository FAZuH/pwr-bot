# Release

Releases are manual: FAZuH runs the Release workflow by hand (Actions ->
Release -> Run workflow) from `main` and chooses the bump (`patch`, `minor`
or `major`). A dispatch from any other ref does nothing, and no push releases
anything.

The repository needs `.github/workflows/ci.yml` declaring `on: workflow_call`;
the release runs it first, with a read-only token and no secrets. In Rust,
Python and TypeScript projects the shipped `ci.yml` calls `pull-request.yml`,
so that file declares `workflow_call` too. There is no GitHub cron in any
repository: the shipped `ci-scheduled.yml` is `workflow_dispatch` only, and a
server-side checker dispatches it on new commits. A dispatch always runs full
CI; pushes and pull requests do not run CI. When that dispatch fails on the
default branch, the failure notice posts to Discord. Where the module's
`dev.sh` defines `cmd_ci` (Rust, Python, TypeScript and rust-site), run
`./dev.sh ci` locally to match CI.

## Order

1. CI on the commit being released.
2. Prepare: check the actor and that the previous release is on `main`,
   compute the next `vX.Y.Z` tag and changelog from the commits since the last
   `v*` tag, and check the version files.
3. Patch the manifest version (`patch-version.yml`).
4. Build (`build.yml`) with the patched version.
5. Publish to the registry when the caller enables it: crates.io (environment
   `crates-io-production`), PyPI (environment `pypi`) or npm (environment
   `npm`).
6. Publish: commit `CHANGELOG.md`, the manifests and the version files as
   `chore(release): vX.Y.Z`, tag it locally, run the pre-publish hook, push only
   the tag, create the GitHub Release with the build artifacts, open a
   `chore/release-vX.Y.Z` PR to `main`, and post to Discord when
   `DISCORD_RELEASE_WEBHOOK_URL` is set. The PR and Discord steps are
   best-effort: a failure there fails the step but not the release, so the
   jobs after it still run. The PR step also prints a warning with the manual
   recovery.

Jobs that `release.yml` runs after the release (a Docker image push) start once
the tag exists.

## Failures and re-runs

| Fails in | State | Recovery |
|----------|-------|----------|
| CI, prepare | Nothing published | Fix on `main`, dispatch again |
| Patch, build | Nothing published | "Re-run all jobs", or fix and dispatch again. "Re-run failed jobs" loses the patched Cargo manifests |
| Registry publish | No tag, no GitHub Release; part of a crate workspace may be published | "Re-run failed jobs"; published versions are skipped |
| Publish, before the tag push (including the hook) | No tag, no GitHub Release; the registry has the version | "Re-run failed jobs" |
| GitHub Release, after the tag push | Tag pushed, `main` unchanged | Delete the tag, then "Re-run failed jobs" |
| Opening the PR, Discord post | Release is public; the step shows failed and the run continues | Open the PR from `chore/release-vX.Y.Z` by hand; if that branch was not pushed, create it from the tag. The PR step prints a warning with the same recovery |
| Image push after the release | Release is public | "Re-run failed jobs" |

Prefer a re-run to a new dispatch once a registry has the version: a new
dispatch computes the same version again, from whatever `main` holds by then.
npm then keeps the older package under the new tag, and crates.io or PyPI
reject changed content, in which case choose a higher bump.

## Running a release

Only a login in `RELEASE_ACTORS` (`.github/actions/release-actor/action.yml`,
currently `FAZuH`) may dispatch or re-run the workflow. Agents never dispatch
it from their own accounts: they use FAZuH's `gh` login, so the actor check
cannot stop an agent acting as FAZuH.

After the run, open the release PR. It is opened by `github-actions[bot]`.
If a repository still runs CI on `pull_request`, GitHub holds that run in
`action_required` (runs for PRs created with `GITHUB_TOKEN` wait for a
write-access user to approve). Find the run and approve it:

```sh
gh run list --repo <owner>/<repo> --branch chore/release-vX.Y.Z --event pull_request --status action_required --json databaseId
gh api --method POST repos/<owner>/<repo>/actions/runs/<run-id>/approve
```

`gh run approve` does not exist; pressing **Approve workflows to run** on the
PR is the UI equivalent. Wait for the checks, then approve the PR and merge
it with a merge commit. A squash or rebase leaves the tagged commit out of
`main`, and the next release refuses to start while the latest tag is not
reachable from `main`.

Agent Board creates one review task per PR commit; if the release PR (opened
by `github-actions[bot]`) has no `review` task, create one by hand in channel
`review` before merging with a merge commit.

`release-preview.cjs` without `--bump` uses `.github/.config.cjs` `whatBump`
instead: a `chore!(minor)` commit makes a minor release, `chore!(major)` a
major one, and everything else is a patch. The preview script is documented in
`docs/dev/commit-changelog.md`.

## Repository settings

- Settings -> Actions -> General -> **Allow GitHub Actions to create and
  approve pull requests** on (`can_approve_pull_request_reviews: true`).
  Without it the release is published but the PR is not opened. This lets the
  workflow open the PR; it does not start its CI. If a repository still runs
  CI on `pull_request`, approve the `action_required` run as above.

  ```sh
  printf '%s' '{"default_workflow_permissions":"read","can_approve_pull_request_reviews":true}' \
    | gh api --method PUT repos/<owner>/<repo>/actions/permissions/workflow --input -
  ```

- The default branch is `main`, so the workflow can be dispatched.

## Caller permissions

`release.yml` belongs to the repository (the rust-site module ships it). It
grants `contents: write` and `pull-requests: write`, plus:

- `packages: write` when one of its own jobs pushes an image to GHCR;
- `id-token: write` in TypeScript projects, even with npm publishing off:
  GitHub checks the permissions of every job before the run starts.

The publish job inside `_release.yml` requests only `contents: write` and
`pull-requests: write`. A caller grant alone does not give the pre-publish hook
`packages: write`; that needs an override of `_release.yml` that requests it
too.

## Repository build

The `rust` module ships its CI helpers, `typescript` and `rust-site` ship
`build.yml`, and `rust-site` ships `pull-request.yml` and `release.yml`;
`release` ships `release.yml`. Elsewhere `build.yml` and `pull-request.yml`
belong to the repository.

A `build.yml` called by the Rust release must declare the `binary-name` input.
When `build-binaries` is on, the release attaches the run's artifacts matching
`artifact-pattern`, or `<binary-name>-*` by default. A binary build uploads
its artifacts only on a release build (`upload-binary: true`, passed as
`upload-binary: ${{ inputs.build-binaries }}`; `pull-request.yml` passes
false).

CI runs in the same workflow run as the release, and artifact names are unique
per run: a CI job must not upload an artifact named like the release build's.
The shipped TypeScript `build.yml` uploads `dist`, so a `pull-request.yml`
must not call it (none does today). Python and TypeScript releases attach no
build artifacts.

## Pre-publish hook

When `.github/actions/pre-publish/action.yml` or `action.yaml` exists, the
publish job runs it before pushing the tag, with the `tag` input and the
optional `PRE_PUBLISH_TOKEN` secret. It is not isolated from the workflow
token: the checkout saved the `contents: write` credential in the git config.
Review it as trusted release code. Artifacts it pushed elsewhere before a
failure have to be cleaned up by hand.

## Version files

Some files outside the package manifests also carry a version string. A
repository opts in by listing them in `.github/version-files`, one
repo-relative path per line. Blank lines and lines starting with `#` are
ignored, duplicates collapse, and absolute paths or paths outside the
repository are rejected. A listed file that does not exist is an error. A
repository without the list is unaffected, so migration is gradual.

```sh
# .github/version-files
compose.yaml
README.md
fixtures/version.sh
src/version.ts
```

A line containing `x-release-version` has one semver token replaced with the
release version, normalized without a leading `v`. The last semver token
before the marker wins; if there is none before it, the first one after it is
used. A marked line with no semver token is an error. Examples:

```yaml
image: registry.example/app:1.0.0 # x-release-version
```

```markdown
Current release: 1.0.0 <!-- x-release-version -->
```

```sh
VERSION="1.0.0" # x-release-version
```

```ts
export const VERSION = "1.0.0"; // x-release-version
```

The release workflow runs `--write` with `--paths-output` pointing at a
temporary paths file, then stages every path it lists with the patched
manifests:

```sh
node .github/scripts/version-files.cjs --write --version 1.2.3 --paths-output "$RUNNER_TEMP/version-files.txt"
if [ -s "$RUNNER_TEMP/version-files.txt" ]; then
  while IFS= read -r f; do git add -- "$f"; done < "$RUNNER_TEMP/version-files.txt"
fi
```

`--check` never writes and lists each stale `file:line` as `old -> new`
with exit 1, for CI:

```sh
node .github/scripts/version-files.cjs --check --version 1.2.3
```

Both modes default to the current directory as root and
`.github/version-files` as the list; `--root <dir>` and `--list <path>`
override them. `--paths-output <file>` writes the resolved repo-relative
paths, one per line in list order (empty when the list is missing). A
missing list prints a notice and exits 0.
