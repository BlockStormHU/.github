#!/usr/bin/env python3
"""Organization statistics for the BlockStorm profile READMEs.

Two modes:

* Public (default): reads every repository the token can see, reduces private
  repositories to aggregate numbers, renders light and dark SVG cards into
  --out, and refuses to write anything if a private repository's name or
  description would appear in the output or in the --check files.
* Members (--members FILE): rewrites the catalogue between the markers in a
  members-only README (the organization's private profile repository). Run locally;
  its output names private repositories and must never go to a public place.

Only the Python standard library and the GitHub CLI (`gh`) are used. `gh`
reads its token from GH_TOKEN (CI) or from its own login (local runs), so this
script never handles a token itself.

Public-mode logs are public (Actions logs of a public repository): no message
printed in that mode may contain a repository name, description or API path.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

API_TIMEOUT_SECONDS = 60
PAGE_SIZE = 100
MAX_PAGES = 50  # bounds every paginated listing (5,000 items)
STATS_RETRIES = 6  # GitHub answers 202 while it computes repository statistics
# GitHub's special profile repositories (public and members-only) are not projects.
PROFILE_REPO_PREFIX = ".github"

# Repository name prefix -> area label. Order is the display order.
AREAS: tuple[tuple[str, str], ...] = (
    ("mc-", "Minecraft plugins"),
    ("web-", "Web apps"),
    ("calagopus-", "Panel extensions"),
    ("dc-", "Discord bots"),
    ("infra-", "Infrastructure"),
)
OTHER_AREA = "Other"

# A language keeps its slot whatever its rank, so its colour never changes
# between runs (the slot order is the validated categorical order).
LANGUAGE_SLOTS: dict[str, int] = {
    "Java": 0,
    "TypeScript": 1,
    "Python": 2,
    "CSS": 3,
    "Shell": 4,
    "Rust": 5,
    "JavaScript": 6,
    "Kotlin": 7,
}
MAX_LANGUAGE_SEGMENTS = 5  # the rest folds into "Other"


class StatsError(Exception):
    """A failure whose message is safe to print in a public log."""


# --------------------------------------------------------------------------- API


@dataclass(frozen=True)
class Response:
    status: int
    body: object


def gh_api(path: str) -> Response:
    """GET one API path through `gh api`; raises StatsError on any failure.

    The error message names only the HTTP status, never the path, because the
    path can contain a private repository's name.
    """
    try:
        proc = subprocess.run(
            ["gh", "api", "--include", "--method", "GET", path],
            capture_output=True,
            text=True,
            timeout=API_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise StatsError("GitHub API request timed out") from exc
    except FileNotFoundError as exc:
        raise StatsError("the GitHub CLI (gh) is not installed") from exc

    head, _, body_text = proc.stdout.replace("\r\n", "\n").partition("\n\n")
    match = re.match(r"HTTP/\S+ (\d{3})", head)
    if match is None:
        raise StatsError("GitHub API request failed before a response arrived")
    status = int(match.group(1))
    if status >= 400:
        raise StatsError(f"GitHub API request failed with HTTP {status}")
    body: object = None
    if body_text.strip():
        try:
            body = json.loads(body_text)
        except json.JSONDecodeError as exc:
            raise StatsError("GitHub API returned a body that is not JSON") from exc
    return Response(status, body)


def paginate(path: str, api: Callable[[str], Response]) -> list[dict]:
    """Every item of a list endpoint, page by page, bounded by MAX_PAGES."""
    items: list[dict] = []
    separator = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 1):
        body = api(f"{path}{separator}per_page={PAGE_SIZE}&page={page}").body
        if not isinstance(body, list):
            raise StatsError("GitHub API returned an unexpected list response")
        items.extend(body)
        if len(body) < PAGE_SIZE:
            return items
    raise StatsError(f"a listing has more than {MAX_PAGES} pages")


# ------------------------------------------------------------------------- model


@dataclass(frozen=True)
class Repo:
    name: str
    description: str
    private: bool
    fork: bool
    archived: bool
    language: str
    pushed_at: datetime | None
    html_url: str

    @property
    def own(self) -> bool:
        """Our own code: not a fork and not a profile repository."""
        return not self.fork and not self.name.startswith(PROFILE_REPO_PREFIX)

    @classmethod
    def from_api(cls, raw: dict) -> Repo:
        pushed = raw.get("pushed_at")
        return cls(
            name=str(raw["name"]),
            description=str(raw.get("description") or ""),
            private=bool(raw["private"]),
            fork=bool(raw["fork"]),
            archived=bool(raw["archived"]),
            language=str(raw.get("language") or ""),
            pushed_at=parse_time(pushed) if pushed else None,
            html_url=str(raw["html_url"]),
        )


@dataclass(frozen=True)
class Snapshot:
    """Raw API data, before it is reduced to aggregates."""

    repos: list[Repo]
    languages: dict[str, dict[str, int]]  # own active repo -> bytes per language
    weekly_commits: dict[str, list[int]]  # own active repo -> 52 weekly counts, oldest first
    merged_prs_12m: int


@dataclass(frozen=True)
class Stats:
    """Aggregates only: safe to publish."""

    generated: datetime
    total_repos: int
    private_repos: int
    public_repos: int
    active_projects: int
    archived_repos: int
    forks: int
    active_forks: int
    committed_4w: int  # active projects with a commit in the last 4 weeks
    commits_12m: int
    merged_prs_12m: int
    weekly_commits: list[int]  # 52 weeks, oldest first
    areas: list[tuple[str, int]]  # display order, empty areas dropped
    languages: list[tuple[str, float]]  # share in percent, largest first, "Other" last
    language_count: int = field(default=0)


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def area_of(name: str) -> str:
    for prefix, label in AREAS:
        if name.startswith(prefix):
            return label
    return OTHER_AREA


# ------------------------------------------------------------------- collection


def collect(org: str, now: datetime, api: Callable[[str], Response] = gh_api,
            sleep: Callable[[float], None] = time.sleep) -> Snapshot:
    repos = [Repo.from_api(raw) for raw in paginate(f"orgs/{org}/repos?type=all", api)]
    since = now - timedelta(days=365)

    languages: dict[str, dict[str, int]] = {}
    weekly: dict[str, list[int]] = {}
    for repo in repos:
        # Active own projects only: forks carry upstream history, and archived
        # repositories can hold bulk-imported history that is not our work.
        if repo.own and not repo.archived:
            body = api(f"repos/{org}/{repo.name}/languages").body
            languages[repo.name] = body if isinstance(body, dict) else {}
            weekly[repo.name] = participation(org, repo.name, api, sleep)

    merged = sum(merged_pull_requests(org, repo.name, since, api) for repo in repos)
    return Snapshot(repos, languages, weekly, merged)


def participation(org: str, name: str, api: Callable[[str], Response],
                  sleep: Callable[[float], None]) -> list[int]:
    """52 weekly commit counts on the default branch (Metadata: read)."""
    for attempt in range(STATS_RETRIES):
        response = api(f"repos/{org}/{name}/stats/participation")
        if response.status == 204:  # empty repository
            return [0] * 52
        body = response.body
        if response.status == 200 and isinstance(body, dict) and isinstance(body.get("all"), list):
            counts = [int(x) for x in body["all"]]
            return ([0] * 52 + counts)[-52:]
        sleep(min(2 ** attempt, 20))
    raise StatsError("GitHub did not finish computing commit statistics; try again later")


def merged_pull_requests(org: str, name: str, since: datetime,
                         api: Callable[[str], Response]) -> int:
    """PRs merged since `since` (Pull requests: read).

    Pages are sorted by last update, newest first; merged_at <= updated_at, so
    once a page ends before `since` no later page can hold a newer merge.
    """
    count = 0
    path = f"repos/{org}/{name}/pulls?state=closed&sort=updated&direction=desc"
    for page in range(1, MAX_PAGES + 1):
        body = api(f"{path}&per_page={PAGE_SIZE}&page={page}").body
        if not isinstance(body, list):
            raise StatsError("GitHub API returned an unexpected list response")
        for pull in body:
            merged_at = pull.get("merged_at")
            if merged_at and parse_time(merged_at) >= since:
                count += 1
        if len(body) < PAGE_SIZE or parse_time(body[-1]["updated_at"]) < since:
            return count
    raise StatsError(f"a pull request listing has more than {MAX_PAGES} pages")


# ---------------------------------------------------------------- aggregation


def compute(snapshot: Snapshot, now: datetime) -> Stats:
    repos = snapshot.repos
    active_own = [r for r in repos if r.own and not r.archived]
    forks = [r for r in repos if r.fork]

    weekly = [0] * 52
    for counts in snapshot.weekly_commits.values():
        weekly = [a + b for a, b in zip(weekly, counts, strict=True)]

    area_counts: dict[str, int] = {}
    for repo in active_own:
        area = area_of(repo.name)
        area_counts[area] = area_counts.get(area, 0) + 1
    order = [label for _, label in AREAS] + [OTHER_AREA]
    areas = [(label, area_counts[label]) for label in order if area_counts.get(label)]

    totals: dict[str, int] = {}
    for per_repo in snapshot.languages.values():
        for language, size in per_repo.items():
            totals[language] = totals.get(language, 0) + int(size)

    return Stats(
        generated=now,
        total_repos=len(repos),
        private_repos=sum(r.private for r in repos),
        public_repos=sum(not r.private for r in repos),
        active_projects=len(active_own),
        archived_repos=sum(r.archived for r in repos),
        forks=len(forks),
        active_forks=sum(not r.archived for r in forks),
        committed_4w=sum(1 for counts in snapshot.weekly_commits.values() if any(counts[-4:])),
        commits_12m=sum(weekly),
        merged_prs_12m=snapshot.merged_prs_12m,
        weekly_commits=weekly,
        areas=areas,
        languages=language_shares(totals),
        language_count=len(totals),
    )


def language_shares(totals: dict[str, int]) -> list[tuple[str, float]]:
    """Top languages that own a colour slot, then everything else as Other."""
    grand = sum(totals.values())
    if grand == 0:
        return []
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    shown = [(name, size) for name, size in ranked if name in LANGUAGE_SLOTS][:MAX_LANGUAGE_SEGMENTS]
    other = grand - sum(size for _, size in shown)
    shares = [(name, 100 * size / grand) for name, size in shown]
    if other > 0:
        shares.append((OTHER_AREA, 100 * other / grand))
    return shares


# ------------------------------------------------------------------ leak guard


def find_leaks(texts: dict[str, str], private_repos: Iterable[Repo]) -> list[str]:
    """Files that contain a private repository's name or description.

    Findings name the file and what kind of value leaked, never the value,
    because they are printed to a public log.
    """
    needles: list[tuple[str, str]] = []
    for repo in private_repos:
        needles.append(("name", repo.name.lower()))
        if len(repo.description) >= 12:
            needles.append(("description", repo.description.lower()))
    findings = []
    for label, text in texts.items():
        lowered = text.lower()
        kinds = sorted({kind for kind, needle in needles if needle and needle in lowered})
        findings.extend(f"{label} contains a private repository {kind}" for kind in kinds)
    return findings


# ---------------------------------------------------------------------- render

FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "surface": "#ffffff",
        "border": "#d8dee4",
        "ink": "#191919",
        "ink2": "#5f6b6d",
        "grid": "#e7e7e7",
        "baseline": "#c2c2c2",
        "series": "#008c99",
        "accent": "#3ad0dc",
        "other": "#a3a3a3",
        "langs": "#257de0,#f47230,#00b894,#f2a600,#ee7fac,#008a17,#6a4ce2,#ec4647",
    },
    "dark": {
        "surface": "#142628",
        "border": "#24403f",
        "ink": "#eef4f4",
        "ink2": "#a3b8ba",
        "grid": "#213a3c",
        "baseline": "#3b5a5c",
        "series": "#19b0bd",
        "accent": "#3ad0dc",
        "other": "#6f8486",
        "langs": "#338ced,#e76624,#00a888,#d28e05,#e24d8b,#0aac23,#9887ef,#eb6263",
    },
}


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def compact(value: int) -> str:
    if value >= 10_000:
        return f"{value / 1000:.1f}K".replace(".0K", "K")
    return f"{value:,}"


def card(width: int, height: int, theme: dict[str, str], title: str, subtitle: str,
         body: str, desc: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="t d">'
        f'<title id="t">{esc(title)}</title><desc id="d">{esc(desc)}</desc>'
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" '
        f'fill="{theme["surface"]}" stroke="{theme["border"]}"/>'
        f'<rect x="24" y="0.5" width="40" height="3" rx="1.5" fill="{theme["accent"]}"/>'
        f'<g font-family="{FONT}">'
        f'<text x="24" y="34" font-size="16" font-weight="600" fill="{theme["ink"]}">{esc(title)}</text>'
        f'<text x="{width - 24}" y="34" font-size="12" text-anchor="end" fill="{theme["ink2"]}">{esc(subtitle)}</text>'
        f"{body}</g></svg>\n"
    )


def updated_label(stats: Stats) -> str:
    return f"Updated {stats.generated:%Y-%m-%d}"


def render_overview(stats: Stats, theme: dict[str, str]) -> str:
    areas = len(stats.areas)
    tiles = [
        ("Repositories", compact(stats.total_repos),
         f"{stats.private_repos} private · {stats.public_repos} public"),
        ("Active projects", compact(stats.active_projects),
         f"across {areas} area{'s' if areas != 1 else ''}"),
        ("Commits", compact(stats.commits_12m), "last 12 months"),
        ("Merged pull requests", compact(stats.merged_prs_12m), "last 12 months"),
        ("Projects with commits", compact(stats.committed_4w), "last 4 weeks"),
        ("Open-source forks", compact(stats.forks),
         f"{stats.active_forks} maintained · {stats.forks - stats.active_forks} archived"),
    ]
    width, cols, gap, tile_h, top = 840, 3, 12, 76, 56
    tile_w = (width - 48 - gap * (cols - 1)) // cols
    parts = []
    for index, (label, value, note) in enumerate(tiles):
        x = 24 + (index % cols) * (tile_w + gap)
        y = top + (index // cols) * (tile_h + gap)
        parts.append(
            f'<rect x="{x}" y="{y}" width="{tile_w}" height="{tile_h}" rx="8" fill="none" stroke="{theme["grid"]}"/>'
            f'<text x="{x + 14}" y="{y + 22}" font-size="12" fill="{theme["ink2"]}">{esc(label)}</text>'
            f'<text x="{x + 14}" y="{y + 52}" font-size="28" font-weight="600" fill="{theme["ink"]}">{esc(value)}</text>'
            f'<text x="{x + tile_w - 14}" y="{y + 52}" font-size="11" text-anchor="end" fill="{theme["ink2"]}">{esc(note)}</text>'
        )
    height = top + 2 * tile_h + gap + 24
    desc = "; ".join(f"{label}: {value} ({note})" for label, value, note in tiles)
    return card(width, height, theme, "BlockStorm at a glance", updated_label(stats), "".join(parts), desc)


def nice_step(maximum: int) -> int:
    """A clean tick step that gives at most four ticks above zero."""
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000):
        if maximum <= step * 4:
            return step
    return 10 ** len(str(maximum))


def column_path(x: float, base: float, width: float, height: float, radius: float = 4) -> str:
    """A column rounded at its data end and square at the baseline."""
    r = min(radius, width / 2, height)
    top = base - height
    return (
        f"M{x:.1f},{base:.1f}V{top + r:.1f}Q{x:.1f},{top:.1f} {x + r:.1f},{top:.1f}"
        f"H{x + width - r:.1f}Q{x + width:.1f},{top:.1f} {x + width:.1f},{top + r:.1f}V{base:.1f}Z"
    )


def render_activity(stats: Stats, theme: dict[str, str]) -> str:
    width, height = 840, 250
    left, right, top, base = 64, 816, 64, 206
    weeks = stats.weekly_commits
    peak = max(weeks) if weeks else 0
    step = nice_step(max(peak, 1))
    scale_max = step * max(1, -(-peak // step))
    plot_h = base - top
    slot = (right - left) / len(weeks)
    bar_w = min(24.0, slot - 4)

    parts = []
    for tick in range(0, scale_max + 1, step):
        y = base - plot_h * tick / scale_max
        colour = theme["baseline"] if tick == 0 else theme["grid"]
        parts.append(f'<line x1="{left}" x2="{right}" y1="{y:.1f}" y2="{y:.1f}" stroke="{colour}" stroke-width="1"/>')
        parts.append(f'<text x="{left - 8}" y="{y + 4:.1f}" font-size="11" text-anchor="end" '
                     f'fill="{theme["ink2"]}" style="font-variant-numeric:tabular-nums">{compact(tick)}</text>')

    first_week = stats.generated - timedelta(weeks=len(weeks) - 1)
    last_month = None
    peak_index = weeks.index(peak) if peak else -1
    for index, count in enumerate(weeks):
        x = left + index * slot + (slot - bar_w) / 2
        if count:
            h = plot_h * count / scale_max
            parts.append(f'<path d="{column_path(x, base, bar_w, h)}" fill="{theme["series"]}"/>')
        week_start = first_week + timedelta(weeks=index)
        if week_start.month != last_month and index < len(weeks) - 2:
            if last_month is not None or week_start.day <= 7:
                parts.append(f'<text x="{x:.1f}" y="{base + 18}" font-size="11" fill="{theme["ink2"]}">'
                             f'{week_start:%b}</text>')
            last_month = week_start.month
    if peak_index >= 0:
        x = left + peak_index * slot + slot / 2
        y = base - plot_h * peak / scale_max - 6
        parts.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="11" text-anchor="middle" '
                     f'fill="{theme["ink"]}">{compact(peak)}</text>')

    subtitle = f"{compact(stats.commits_12m)} commits · {updated_label(stats)}"
    desc = (f"Weekly commits on the default branches of our active projects over the last 52 weeks: "
            f"{stats.commits_12m} in total, at most {peak} in one week.")
    return card(width, height, theme, "Commits per week", subtitle, "".join(parts), desc)


def render_languages(stats: Stats, theme: dict[str, str]) -> str:
    width, height = 412, 230
    left, right, bar_y, bar_h, gap = 24, 388, 58, 28, 2
    slots = theme["langs"].split(",")
    usable = right - left - gap * max(0, len(stats.languages) - 1)

    parts = []
    x = float(left)
    for name, share in stats.languages:
        w = usable * share / 100
        colour = theme["other"] if name == OTHER_AREA else slots[LANGUAGE_SLOTS[name]]
        if w >= 0.5:
            parts.append(f'<rect x="{x:.1f}" y="{bar_y}" width="{w:.1f}" height="{bar_h}" rx="4" fill="{colour}"/>')
        x += w + gap

    legend_top = bar_y + bar_h + 26
    for index, (name, share) in enumerate(stats.languages):
        colour = theme["other"] if name == OTHER_AREA else slots[LANGUAGE_SLOTS[name]]
        col, row = index % 2, index // 2
        lx = left + col * 186
        ly = legend_top + row * 26
        parts.append(f'<rect x="{lx}" y="{ly - 10}" width="12" height="12" rx="3" fill="{colour}"/>')
        parts.append(f'<text x="{lx + 20}" y="{ly}" font-size="13" fill="{theme["ink"]}">{esc(name)}</text>')
        parts.append(f'<text x="{lx + 170}" y="{ly}" font-size="13" text-anchor="end" fill="{theme["ink2"]}" '
                     f'style="font-variant-numeric:tabular-nums">{share:.1f}%</text>')

    subtitle = f"{stats.language_count} languages"
    desc = "Share of code by language in our active projects: " + ", ".join(
        f"{name} {share:.1f}%" for name, share in stats.languages)
    return card(width, height, theme, "Languages", subtitle, "".join(parts), desc)


def render_areas(stats: Stats, theme: dict[str, str]) -> str:
    width, height = 412, 230
    left, right, top, row_h, bar_h = 156, 360, 62, 28, 14
    peak = max((count for _, count in stats.areas), default=1)

    parts = []
    for index, (label, count) in enumerate(stats.areas):
        y = top + index * row_h
        w = (right - left) * count / peak
        parts.append(f'<text x="{left - 12}" y="{y + 11}" font-size="13" text-anchor="end" fill="{theme["ink"]}">'
                     f'{esc(label)}</text>')
        parts.append(f'<path d="{bar_path(left, y, w, bar_h)}" fill="{theme["series"]}"/>')
        parts.append(f'<text x="{left + w + 8:.1f}" y="{y + 11}" font-size="13" fill="{theme["ink2"]}">{count}</text>')

    subtitle = f"{stats.active_projects} active projects"
    desc = "Active projects per area: " + ", ".join(f"{label} {count}" for label, count in stats.areas)
    return card(width, height, theme, "What we build", subtitle, "".join(parts), desc)


def bar_path(x: float, y: float, width: float, height: float, radius: float = 4) -> str:
    """A horizontal bar square at the baseline (left) and rounded at its end."""
    r = min(radius, height / 2, width)
    end = x + width
    return (
        f"M{x:.1f},{y:.1f}H{end - r:.1f}Q{end:.1f},{y:.1f} {end:.1f},{y + r:.1f}"
        f"V{y + height - r:.1f}Q{end:.1f},{y + height:.1f} {end - r:.1f},{y + height:.1f}H{x:.1f}Z"
    )


RENDERERS: dict[str, Callable[[Stats, dict[str, str]], str]] = {
    "overview": render_overview,
    "activity": render_activity,
    "languages": render_languages,
    "areas": render_areas,
}


def render_all(stats: Stats) -> dict[str, str]:
    return {
        f"{name}-{mode}.svg": render(stats, THEMES[mode])
        for name, render in RENDERERS.items()
        for mode in THEMES
    }


# --------------------------------------------------------------- members mode

CATALOGUE_START = "<!-- catalogue:start -->"
CATALOGUE_END = "<!-- catalogue:end -->"


def tests_workflow(org: str, name: str, api: Callable[[str], Response]) -> str | None:
    body = api(f"repos/{org}/{name}/actions/workflows").body
    workflows = body.get("workflows", []) if isinstance(body, dict) else []
    paths = [w["path"] for w in workflows if w.get("state") == "active"]
    for path in paths:
        if path.endswith("/tests.yml"):
            return path.rsplit("/", 1)[1]
    return None


def render_catalogue(org: str, repos: Sequence[Repo], now: datetime,
                     workflow_of: Callable[[str], str | None],
                     parent_of: Callable[[str], str | None]) -> str:
    def cell(text: str) -> str:
        return text.replace("|", "\\|").replace("\n", " ")

    def pushed(repo: Repo) -> str:
        return f"{repo.pushed_at:%Y-%m-%d}" if repo.pushed_at else "—"

    lines = [f"_Generated {now:%Y-%m-%d} by `scripts/org_stats.py --members` in the public `.github` repository._", ""]
    own = [r for r in repos if r.own and not r.archived]
    order = [label for _, label in AREAS] + [OTHER_AREA]
    for area in order:
        members = sorted((r for r in own if area_of(r.name) == area), key=lambda r: r.name.lower())
        if not members:
            continue
        lines += [f"### {area}", "", "| Repository | What it is | Language | Last push | Tests |", "|---|---|---|---|---|"]
        for repo in members:
            workflow = workflow_of(repo.name)
            badge = (f"[![tests](https://github.com/{org}/{repo.name}/actions/workflows/{workflow}/badge.svg)]"
                     f"(https://github.com/{org}/{repo.name}/actions/workflows/{workflow})") if workflow else "—"
            lines.append(f"| [{repo.name}]({repo.html_url}) | {cell(repo.description) or '—'} | "
                         f"{repo.language or '—'} | {pushed(repo)} | {badge} |")
        lines.append("")

    forks = sorted((r for r in repos if r.fork), key=lambda r: (r.archived, r.name.lower()))
    if forks:
        lines += ["### Open-source forks", "", "| Repository | Upstream | Status | Last push |", "|---|---|---|---|"]
        for repo in forks:
            parent = parent_of(repo.name)
            upstream = f"[{parent}](https://github.com/{parent})" if parent else "—"
            status = "archived" if repo.archived else "maintained"
            lines.append(f"| [{repo.name}]({repo.html_url}) | {upstream} | {status} | {pushed(repo)} |")
        lines.append("")

    archived = sorted((r for r in repos if r.archived and not r.fork), key=lambda r: r.name.lower())
    if archived:
        lines += ["<details><summary>Archived projects</summary>", "", "| Repository | What it was |", "|---|---|"]
        lines += [f"| [{r.name}]({r.html_url}) | {cell(r.description) or '—'} |" for r in archived]
        lines += ["", "</details>", ""]
    return "\n".join(lines)


def replace_catalogue(document: str, catalogue: str) -> str:
    start = document.find(CATALOGUE_START)
    end = document.find(CATALOGUE_END)
    if start < 0 or end < start:
        raise StatsError("the members README has no catalogue markers")
    return document[: start + len(CATALOGUE_START)] + "\n" + catalogue + "\n" + document[end:]


# ------------------------------------------------------------------------ main


def run_public(org: str, out: Path, checks: Sequence[Path], now: datetime) -> None:
    snapshot = collect(org, now)
    stats = compute(snapshot, now)
    files = render_all(stats)
    texts = dict(files)
    for path in checks:
        texts[str(path)] = path.read_text(encoding="utf-8")
    texts["generator"] = Path(__file__).read_text(encoding="utf-8")
    leaks = find_leaks(texts, (r for r in snapshot.repos if r.private))
    if leaks:
        raise StatsError("refusing to publish: " + "; ".join(leaks))
    out.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (out / name).write_text(content, encoding="utf-8")
    print(f"wrote {len(files)} cards: {stats.total_repos} repositories, {stats.commits_12m} commits, "
          f"{stats.merged_prs_12m} merged pull requests")


def run_members(org: str, target: Path, now: datetime) -> None:
    repos = [Repo.from_api(raw) for raw in paginate(f"orgs/{org}/repos?type=all", gh_api)]

    def parent_of(name: str) -> str | None:
        body = gh_api(f"repos/{org}/{name}").body
        parent = body.get("parent") if isinstance(body, dict) else None
        return str(parent["full_name"]) if isinstance(parent, dict) else None

    catalogue = render_catalogue(org, repos, now, lambda name: tests_workflow(org, name, gh_api), parent_of)
    target.write_text(replace_catalogue(target.read_text(encoding="utf-8"), catalogue), encoding="utf-8")
    print(f"updated the catalogue in {target}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--org", required=True)
    parser.add_argument("--out", type=Path, help="public mode: directory for the SVG cards")
    parser.add_argument("--check", type=Path, action="append", default=[],
                        help="public mode: extra file that must not name a private repository")
    parser.add_argument("--members", type=Path, help="members mode: README whose catalogue to rewrite")
    args = parser.parse_args(argv)
    now = datetime.now(UTC).replace(microsecond=0)

    if args.members:
        run_members(args.org, args.members, now)  # local only: full errors are fine
        return 0
    if args.out is None:
        parser.error("--out is required in public mode")
    try:
        run_public(args.org, args.out, args.check, now)
    except StatsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - public log: print the type, never the value
        print(f"error: unexpected {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
