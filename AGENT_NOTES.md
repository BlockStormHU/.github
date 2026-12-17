# Agent notes

Shared, dynamic log for every AI tool and session working in this repo. Stable rules live in `AGENTS.md`.
Append or update your own entries only; never write secrets, personal data or private repository names here
(this repository is public).

## Active Work

- None.

## Key Decisions & Pitfalls

- 2026-12-17 (user): images on the profile are not clickable, except the link buttons. GitHub links every
  image outside a link to its file; a `<picture>` wrapper stops that (a bare `<a>` does not).
- 2026-12-17 (user): the README text is generic (no panel, no "which tool for what"); technologies appear only on
  the daily `tech.svg` card, detected from languages and repository topics. Everything that changes stays a card on
  the `stats` branch (no bot commits to main); badges on the card cannot link to project sites. Area labels
  "Panel extensions" and "Discord bots" became "Extensions" and "Bots".
- 2026-12-17 (user): "What we work with" uses the StormSolutions logo badges, with the WCAG AA colours of that
  profile's tech-colours change; same categories and list as before; no emoji in profile headers.
- 2026-12-17 (user): stats come from a daily workflow into a `stats` branch, read through an org-owned GitHub App with
  Metadata: read only. No release or pull-request counts: those permissions can read code or diffs.
- 2026-12-17 (user): Claude merges this PR, the SECURITY.md PR and the members-only profile PR at the user's explicit
  request, an exception to the rule that agents and authors never merge their own changes.
- 2026-12-17: the App "BlockStorm Profile Stats" (Metadata: read only, no webhook, installed on all repositories)
  exists; `STATS_APP_CLIENT_ID` is a repository variable and `STATS_APP_PRIVATE_KEY` lives only in the `stats`
  environment (deployment branches: main). Rotate the key in the App's settings if it may have leaked.
- 2026-12-17 (user): no members-only profile; the public profile is the only one. The private profile repository
  was deleted and its App key revoked. Header and buttons are animated SVGs with link wrappers; subtle motion only.
- 2026-12-17 (user): redesign around the banner; cards always in the dark brand style; the README text stays static
  (no bot commits to main), everything that changes is a card. The members catalogue is committed daily by the
  private profile repository's own workflow, with the `tests.yml` badge assumed by convention. (Members part superseded the same day: no members profile.)
- 2026-12-17 (user): private repositories are public only as totals. (The members-only catalogue was removed the
  same day.)
- Commits are counted for active projects only: forks carry upstream history and archived repositories can hold
  imported history.

## Recent Handoffs

- **2026-12-17, Claude Code: auto-updating tech card, status: merged by Claude at the user's request** (the user
  asked for every change of that session to be committed and merged). Branch `feat/profile-auto-tech`. Topics were
  set on the active repositories with the user's approval. Verified: unit tests, a local run against the real
  organization (all technologies detected) with the leak check over every tracked file, a rendered card.
- **2026-12-17, Claude Code: tech badges, status: merged by Claude at the user's request (PR #14).** Branch `docs/profile-tech-badges`.
  Verified: unit tests, leak check against the real organization, a local render (all 35 badges load). Not verified:
  the live profile, which loads the badges from `main` only after the merge.
- **2026-12-17, Claude Code: animated public-only profile, status: merged by Claude at the user's request.** Branch
  `feat/profile-public-animated`: hero, buttons, card animations, members mode removed. Verified: unit tests, leak
  check over every tracked file, preview frames at start and end, reduced-motion rule on a card opened directly.
- **2026-12-17, Claude Code: profile redesign, status: merged by Claude at the user's request.** Branch
  `feat/profile-redesign`: banner header, numbers strip, forks card, one dark card style. Verified: unit tests, a local
  run with the leak check over every tracked file, a rendered preview. After merge: check the live page.
- **2026-12-17, Claude Code: profile README with statistics, status: merged (PR #8).** Branch `docs/org-profile-stats`.
  Unit tests pass and a local run against the real organization passes the leak check. Not yet verified: the
  `stats.yml` run on GitHub (needs the Stats App and the `stats` environment; see AGENTS.md) and the live cards on the
  profile. The dark variants did not switch in an emulated dark preview; check them on GitHub.
