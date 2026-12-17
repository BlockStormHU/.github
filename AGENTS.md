# AGENTS.md

The `blockstormhu/.github` repository: the public organization profile, the organization-wide security policy and
issue templates, and the generator for the profile's statistic cards. **This repository is public.**

## Layout

- `profile/README.md`: the public organization profile shown on https://github.com/blockstormhu. It never changes on
  its own: everything that changes is a card on the `stats` branch.
- `profile/assets/banner.jpg`: the header banner (compressed from the BlockStorm banner artwork, 1680×336).
- `SECURITY.md`, `.github/ISSUE_TEMPLATE/`: defaults for every repository in the organization.
- `scripts/org_stats.py`: the cards (public mode) and the members-only catalogue (members mode). Cards:
  `highlights.svg` (numbers strip under the banner), `activity.svg`, `areas.svg`, `languages.svg`, `forks.svg`, all in
  one dark brand style that matches the banner.
- `tests/`: unit tests for the generator, synthetic data only.
- `.github/workflows/stats.yml`: daily job that renders the cards and pushes them to the `stats` branch.
- `.github/workflows/ci.yml`: unit tests on pull requests.

## Commands

- Tests: `python3 -m unittest discover -s tests -v`
- Cards, locally (uses your `gh` login, writes nothing to git):
  `python3 -I scripts/org_stats.py --org blockstormhu --out /tmp/stats --check profile/README.md`
- Members catalogue: refreshed every day by the members-only profile repository's own workflow, which runs this
  generator at a pinned commit of this repository. Locally:
  `python3 -I scripts/org_stats.py --org blockstormhu --members ../org-github-private/profile/README.md`
  (the private repository cloned into `org-github-private` next to this clone). When you change members mode, bump the
  pinned commit in that workflow.

No dependencies beyond Python 3.11+ and the GitHub CLI.

## Rules

- **Never name a private repository in this repository**: not in the README, the scripts, the tests, workflow files
  or commit messages. Tests use made-up names. The generator refuses to publish if a card or a `--check` file contains
  a private repository's name or description.
- Public-mode output and errors go to public Actions logs: never print repository names, descriptions or API paths.
- Private repositories appear on the public profile only as totals (counts, language shares, commit totals). Anything per repository belongs in the members-only profile README (private repository).
- `main` takes changes only through pull requests (ruleset "Protect default branch"). The `stats` branch is written
  only by `stats.yml`; do not edit it by hand.
- `stats.yml` must never get a `pull_request` trigger, and its job keeps `environment: stats` (the App key).
- Actions are pinned to full commit SHAs (organization policy), with the version in a comment.

## Stats App

`stats.yml` reads private repositories through an organization-owned GitHub App with **Metadata: read** only,
installed on **all** repositories of the organization (a repository the App cannot see is also invisible to the leak
check). Configure in this repository:

- variable `STATS_APP_CLIENT_ID`: the App's client ID;
- environment `stats` with deployment branches limited to `main`, holding the secret `STATS_APP_PRIVATE_KEY` (a
  private key generated for the App).

Not counted on purpose: releases (need Contents: read, which reads source code) and pull requests (Pull requests: read
also returns every pull request's diff).

## Definitions used on the cards

- Own repository: not a fork and not a profile repository (name starting with `.github`). Active: own and not
  archived.
- Commits: last 52 weeks on the default branches of active projects (`stats/participation`).
- Projects with commits: active projects with at least one commit in the last 4 weeks.
- Forks card: public forks only, maintained first, with the project they were forked from.
- Areas come from the name prefix (`mc-`, `web-`, `calagopus-`, `dc-`, `infra-`); anything else counts as Other.
