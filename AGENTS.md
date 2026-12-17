# AGENTS.md

The `blockstormhu/.github` repository: the public organization profile, the organization-wide security policy and
issue templates, and the generator for the profile's statistic cards. **This repository is public.**

## Layout

- `profile/README.md`: the public organization profile shown on https://github.com/blockstormhu.
- `SECURITY.md`, `.github/ISSUE_TEMPLATE/`: defaults for every repository in the organization.
- `scripts/org_stats.py`: statistic cards (public mode) and the members-only catalogue (members mode).
- `tests/`: unit tests for the generator, synthetic data only.
- `.github/workflows/stats.yml`: daily job that renders the cards and pushes them to the `stats` branch.
- `.github/workflows/ci.yml`: unit tests on pull requests.

## Commands

- Tests: `python3 -m unittest discover -s tests -v`
- Cards, locally (uses your `gh` login, writes nothing to git):
  `python3 -I scripts/org_stats.py --org blockstormhu --out /tmp/stats --check profile/README.md`
- Members catalogue (local only, then open a PR on the private members-only profile repository):
  `python3 -I scripts/org_stats.py --org blockstormhu --members ../org-github-private/profile/README.md`

No dependencies beyond Python 3.11+ and the GitHub CLI.

## Rules

- **Never name a private repository in this repository**: not in the README, the scripts, the tests, workflow files
  or commit messages. Tests use made-up names. The generator refuses to publish if a card or a `--check` file contains
  a private repository's name or description.
- Public-mode output and errors go to public Actions logs: never print repository names, descriptions or API paths.
- Private repositories appear on the public profile only as totals (counts, language shares, commit and merged-PR
  totals). Anything per repository belongs in the members-only profile README (private repository).
- `main` takes changes only through pull requests (ruleset "Protect default branch"). The `stats` branch is written
  only by `stats.yml`; do not edit it by hand.
- `stats.yml` must never get a `pull_request` trigger: it holds the App key.
- Actions are pinned to full commit SHAs (organization policy), with the version in a comment.

## Stats App

`stats.yml` reads private repositories through an organization-owned GitHub App with **Metadata: read** and
**Pull requests: read** only, installed on all repositories of the organization. Configure in this repository:

- variable `STATS_APP_CLIENT_ID`: the App's client ID;
- secret `STATS_APP_PRIVATE_KEY`: a private key generated for the App.

Releases are not counted: listing them needs Contents: read, which would let the App read source code.

## Definitions used on the cards

- Own repository: not a fork and not a profile repository (name starting with `.github`). Active: own and not
  archived.
- Commits: last 52 weeks on the default branches of active projects (`stats/participation`).
- Merged pull requests: merged in the last 365 days, in every repository of the organization.
- Areas come from the name prefix (`mc-`, `web-`, `calagopus-`, `dc-`, `infra-`); anything else counts as Other.
