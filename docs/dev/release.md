# Release

The release workflow (`.github/workflows/_release.yml`) builds, publishes and
releases a version. It runs the release preview script for the tag and
changelog body, then commits `CHANGELOG.md`, tags, and pushes the `release`
and `main` branches. The preview script is documented in
`docs/dev/commit-changelog.md`.

## ZuBot Jr app token

A protected `main` ruleset rejects pushes from the workflow token. Release
workflows create a GitHub App token instead when the repository has both
secrets:

- `APP_ID` - the App ID. ZuBot Jr is `6260445`.
- `APP_PRIVATE_KEY` - the app private key.

```sh
gh secret set APP_ID --body 6260445
gh secret set APP_PRIVATE_KEY < zubot-jr.private-key.pem
```

The app must be installed on the repository, and its installation must
bypass the ruleset: `actor_id` `6260445`, `actor_type` `Integration`,
`bypass_mode` `always`. Add it through the rulesets API.

Without both secrets the workflow falls back to the workflow token. Pushes
to a protected `main` then fail.
