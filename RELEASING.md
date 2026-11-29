# Releasing

An instrumentctl release is an annotated git tag named
`instrumentctl-MAJOR.MINOR.PATCH`, for example `instrumentctl-0.4.0`. Pushing
the tag does two things:

- The package version becomes `0.4.0`. instrumentctl has no version number
  written in the source: [setuptools-scm](https://setuptools-scm.readthedocs.io/)
  reads it from the latest tag. A commit after a tag installs as a dev version
  such as `0.4.1.dev3+g1a2b3c4`.
- The **Release Announcement** GitHub Actions workflow posts the tag message to
  Slack as the release notes.

`v0.1.0`, `v0.2.0` and `v0.3.0` predate this naming. setuptools-scm still
reads them, so versions keep counting up from there, but new releases use the
`instrumentctl-` prefix.

## Cutting a release

```bash
git switch main && git pull
git log --oneline instrumentctl-0.4.0..HEAD   # what changed since the last release
git tag -a instrumentctl-0.5.0                # your editor opens; write the release notes
git push origin instrumentctl-0.5.0
```

The tag message is posted to Slack word for word, under the heading
*instrumentctl 0.5.0 released*. Slack formatting works in it: `*bold*`,
`_italic_`, `` `code` `` and `•` bullets.

Example tag message:

```text
• Add the dashboard: every deployed daemon, with start, stop and restart (#11)
• Add the tiles view to the dashboard (#17)
• Require a host role at install instead of using the hostname (#16)
```

Instruments pin a release in their `pyproject.toml`:

```toml
"instrumentctl[dashboard]@git+https://github.com/CaltechOpticalObservatories/instrumentctl.git@instrumentctl-0.5.0",
```

## Rules

- Always use an annotated tag (`git tag -a`). A lightweight tag has no
  message, so the workflow fails and nothing is posted.
- Use exactly three numbers after `instrumentctl-`. Before posting, the
  workflow checks that setuptools-scm reads the tag as the same version, and it
  fails if not.
- Never move or reuse a tag once it is pushed. If a release is wrong, tag a new
  patch version.

## Re-posting an announcement

If the Slack post failed, for example because the webhook secret was missing,
go to **Actions → Release Announcement → Run workflow** and enter the existing
tag (e.g. `instrumentctl-0.4.0`).

## One-time setup

The workflow posts through a Slack
[incoming webhook](https://api.slack.com/messaging/webhooks). The webhook URL
must be stored as the repository secret `SLACK_WEBHOOK_URL` (Settings → Secrets
and variables → Actions).
