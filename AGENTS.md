# AGENTS.md

Stable rules for anyone (people and AI tools) changing this repository. The working log is `AGENT_NOTES.md`.

## What this repository is

The organization's public `.github` repository. GitHub uses it for:

- `profile/README.md`: the organization's public profile page. It is the **only** file shown there.
- `SECURITY.md`: the default security policy of every repository in the organization that has none of its own.
- `.github/ISSUE_TEMPLATE/`: the default issue form (`bug-report.yml`) and chooser (`config.yml`) for every
  repository without its own templates.
- `CODEOWNERS`: the owners who review changes to this repository.

`AGENTS.md`, `AGENT_NOTES.md` and `CLAUDE.md` are not community health files and do not appear on the profile, but
the repository is public: everything here is world-readable. Never put addresses, host names, internal tools or
tracker links, secrets or personal data in any file.

There is no build, test or lint step. Check Markdown and YAML by reading the rendered file on GitHub (or a preview)
in the pull request.

## Maintaining the forks table (profile/README.md)

- List only our public, non-archived forks, linked by their current repo name (`<prefix>-<name>-fork`).
- Before changing the table, check each repo with
  `gh repo view BlockStormHU/<name> --json name,isArchived,isFork,visibility` (or
  `gh repo list BlockStormHU --json name,isArchived,isFork,visibility`). Drop archived or renamed ones instead of
  relying on GitHub's rename redirects.
- Keep the description short and in English, like the existing rows.

## Rules

- English only (the profile, the policy and the forms are public).
- Changes go through a pull request with a reviewer from `CODEOWNERS`; never commit to `main` directly.
- Conventional Commits (`docs(profile): ...`, `fix(templates): ...`).
- No AI attribution anywhere: no `Co-Authored-By` trailer for an AI, no "Generated with" lines, no session links.
