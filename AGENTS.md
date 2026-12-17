# AGENTS.md

The `blockstormhu/.github` repository: the public organization profile, the organization-wide security policy and
issue templates, and the generator for the profile's statistic cards. **This repository is public.**

## Layout

- `profile/README.md`: the organization profile shown on https://github.com/blockstormhu, to everyone (there is no
  members-only profile). It never changes on its own: everything that changes is a card on the `stats` branch.
- `profile/assets/banner.jpg`: the banner artwork, compressed (1680×336).
- `profile/assets/hero.svg`, `profile/assets/buttons/*.svg`: the animated header (banner, light sweep, glow, drifting
  blocks) and the link buttons. Built by `scripts/profile_assets.py`; rebuild and commit after changing the banner or a
  button (a unit test fails when they are out of date).
- `scripts/tech_badges.py`: every technology the `tech.svg` card may show (category, colour, logo, topic), and the
  badge builder. `profile/assets/badges/*.svg` are its committed badges and `profile/logos/` the projects' own logo
  files they embed. Same badges, colours and logos as the StormSolutions profile.
- `SECURITY.md`, `.github/ISSUE_TEMPLATE/`: defaults for every repository in the organization.
- `scripts/org_stats.py`: the cards: `highlights.svg` (numbers strip under the header), `activity.svg`, `areas.svg`,
  `languages.svg`, `forks.svg`, `tech.svg`, all in one dark brand style that matches the banner, with entrance animations.
- `tests/`: unit tests for the generator, synthetic data only.
- `.github/workflows/stats.yml`: daily job that renders the cards and pushes them to the `stats` branch.
- `.github/workflows/ci.yml`: unit tests on pull requests.

## Commands

- Tests: `python3 -m unittest discover -s tests -v`
- Cards, locally (uses your `gh` login, writes nothing to git):
  `python3 -I scripts/org_stats.py --org blockstormhu --out /tmp/stats --check profile/README.md`
- Header and buttons: `python3 -I scripts/profile_assets.py`
- Technology badges, after adding a technology to `TECH` (fetches from shields.io; run by hand, never in CI):
  `python3 -I scripts/tech_badges.py`

No dependencies beyond Python 3.11+ and the GitHub CLI.

## Rules

- **Never name a private repository in this repository**: not in the README, the scripts, the tests, workflow files
  or commit messages. Tests use made-up names. The generator refuses to publish if a card or a `--check` file contains
  a private repository's name or description.
- Public-mode output and errors go to public Actions logs: never print repository names, descriptions or API paths.
- Private repositories appear on the profile only as totals (counts, language shares, commit totals); nothing per
  repository.
- Animations are CSS inside the SVGs, never scripts, and every one stops under `prefers-reduced-motion: reduce`.
  Nothing may be hidden outside the keyframes, so a still card always shows its final state.
- Profile headers are plain text, no emoji. Links to a section use its plain anchor (`#what-we-build`).
- The README text stays generic: no panel, no product names and nothing about which tool serves which purpose.
  Technologies are named only on the `tech.svg` card, and area labels stay generic.
- New repositories get their technology topics (see "Definitions"), or the card will miss them.
- Badge text must pass WCAG AA on its colour; colours come from the project itself, never a stand-in of ours.
- Only the buttons are links (an `<a>` around the button image). The banner and every card sit in a `<picture>`
  element, which stops GitHub from linking an image to its own file; never rely on a link inside an SVG.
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
- Tech card: a language shows when an active project has code in it (and the language is in `TECH`); anything
  else shows when an active project carries its topic (`Tech.topics`: the slug of the name, e.g. `paper`,
  `github-actions`, `discord-js`, or `nodejs` and `letsencrypt`). Topics not in `TECH` are ignored. Topics need
  only Metadata: read.
