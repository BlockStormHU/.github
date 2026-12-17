# Agent notes

Shared, dynamic log for every AI tool and session working in this repo. Stable rules live in `AGENTS.md`.
Append or update your own entries only; never write secrets, personal data or private repository names here
(this repository is public).

## Active Work

- None.

## Key Decisions & Pitfalls

- 2026-12-17 (user): stats come from a daily workflow into a `stats` branch, read through an org-owned GitHub App with
  Metadata: read only. No release or pull-request counts: those permissions can read code or diffs.
- 2026-12-17 (user): private repositories are public only as totals; per-repository detail lives in the members-only
  profile README in the organization's private profile repository.
- Commits are counted for active projects only: forks carry upstream history and archived repositories can hold
  imported history.

## Recent Handoffs

- **2026-12-17, Claude Code: profile README with statistics, status: PR open.** Branch `docs/org-profile-stats`.
  Unit tests pass and a local run against the real organization passes the leak check. Not yet verified: the
  `stats.yml` run on GitHub (needs the Stats App and the `stats` environment; see AGENTS.md) and the live cards on the
  profile. The dark variants did not switch in an emulated dark preview; check them on GitHub.
