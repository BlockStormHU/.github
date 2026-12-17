#!/usr/bin/env python3
"""Organization statistics for the BlockStorm profile READMEs.

Two modes:

* Public (default): reads every repository the token can see, reduces private
  repositories to aggregate numbers, renders the SVG cards into --out (one
  dark brand style that matches the profile banner), and refuses to write anything if a private repository's name or
  description would appear in the output or in the --check files.
* Members (--members FILE): rewrites the catalogue between the markers in a
  members-only README (the organization's private profile repository). Its
  output names private repositories and must never go to a public place; it
  runs only in that private repository's workflow or locally.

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
class Fork:
    """A public fork of another project: every field is public information."""

    name: str
    upstream: str  # owner/name of the forked project, "" if GitHub no longer knows it
    archived: bool
    pushed_at: datetime | None

    @property
    def label(self) -> str:
        return self.upstream.rsplit("/", 1)[-1] if self.upstream else self.name


@dataclass(frozen=True)
class Snapshot:
    """Raw API data, before it is reduced to aggregates."""

    repos: list[Repo]
    languages: dict[str, dict[str, int]]  # own active repo -> bytes per language
    weekly_commits: dict[str, list[int]]  # own active repo -> 52 weekly counts, oldest first
    upstreams: dict[str, str] = field(default_factory=dict)  # public fork -> owner/name of its parent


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
    weekly_commits: list[int]  # 52 weeks, oldest first
    areas: list[tuple[str, int]]  # display order, empty areas dropped
    languages: list[tuple[str, float]]  # share in percent, largest first, "Other" last
    language_count: int = field(default=0)
    forks_list: list[Fork] = field(default_factory=list)  # public forks only, maintained first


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
    """Everything the cards need. Every call needs only Metadata: read."""
    repos = [Repo.from_api(raw) for raw in paginate(f"orgs/{org}/repos?type=all", api)]
    # Active own projects only: forks carry upstream history, and archived
    # repositories can hold bulk-imported history that is not our work.
    active = [repo.name for repo in repos if repo.own and not repo.archived]

    languages: dict[str, dict[str, int]] = {}
    for name in active:
        body = api(f"repos/{org}/{name}/languages").body
        languages[name] = body if isinstance(body, dict) else {}

    upstreams: dict[str, str] = {}
    for repo in repos:
        if repo.fork and not repo.private:
            upstreams[repo.name] = parent_of(org, repo.name, api) or ""
    return Snapshot(repos, languages, participation(org, active, api, sleep), upstreams)


def parent_of(org: str, name: str, api: Callable[[str], Response]) -> str | None:
    """owner/name of the project a fork was made from (Metadata: read)."""
    body = api(f"repos/{org}/{name}").body
    parent = body.get("parent") if isinstance(body, dict) else None
    return str(parent["full_name"]) if isinstance(parent, dict) and parent.get("full_name") else None


def participation(org: str, names: Sequence[str], api: Callable[[str], Response],
                  sleep: Callable[[float], None]) -> dict[str, list[int]]:
    """52 weekly commit counts on the default branch of each repository.

    GitHub answers 202 while it computes the numbers, so every repository is
    asked once, then only the pending ones are asked again, in rounds with a
    growing pause (at most about 50 seconds in total).
    """
    weekly: dict[str, list[int]] = {}
    pending = list(names)
    for attempt in range(STATS_RETRIES):
        if attempt:
            sleep(min(2 ** attempt, 20))
        still_pending = []
        for name in pending:
            response = api(f"repos/{org}/{name}/stats/participation")
            body = response.body
            if response.status == 204:  # empty repository
                weekly[name] = [0] * 52
            elif response.status == 200 and isinstance(body, dict) and isinstance(body.get("all"), list):
                counts = [int(x) for x in body["all"]]
                weekly[name] = ([0] * 52 + counts)[-52:]
            else:
                still_pending.append(name)
        pending = still_pending
        if not pending:
            return weekly
    raise StatsError("GitHub did not finish computing commit statistics; try again later")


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
        weekly_commits=weekly,
        areas=areas,
        languages=language_shares(totals),
        language_count=len(totals),
        forks_list=sorted(
            (Fork(r.name, snapshot.upstreams.get(r.name, ""), r.archived, r.pushed_at)
             for r in forks if not r.private),
            key=lambda f: (f.archived, f.label.lower()),
        ),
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
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for repo in private_repos:
        # A name counts only as a whole token, so "stats" does not match "statistics".
        patterns.append(("name", re.compile(rf"(?<![\w.-]){re.escape(repo.name)}(?![\w.-])", re.IGNORECASE)))
        if len(repo.description) >= 12:
            patterns.append(("description", re.compile(re.escape(repo.description), re.IGNORECASE)))
    findings = []
    for label, text in texts.items():
        kinds = sorted({kind for kind, pattern in patterns if pattern.search(text)})
        findings.extend(f"{label} contains a private repository {kind}" for kind in kinds)
    return findings


# ---------------------------------------------------------------------- render

FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"

# One dark brand style for every card: the profile opens with the dark banner,
# so the cards match it in both GitHub themes. Colours were checked with the
# dataviz palette validator against this surface.
THEME: dict[str, str] = {
    "surface": "#142628",  # the banner's edge colour is #132426
    "border": "#24403f",
    "ink": "#eef4f4",
    "ink2": "#a3b8ba",
    "grid": "#213a3c",
    "baseline": "#3b5a5c",
    "series": "#19b0bd",
    "accent": "#3ad0dc",
    "other": "#6f8486",
    "langs": "#338ced,#e76624,#00a888,#d28e05,#e24d8b,#0aac23,#9887ef,#eb6263",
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


def render_highlights(stats: Stats, theme: dict[str, str]) -> str:
    """The strip of headline numbers that sits under the banner."""
    cells = [
        ("Repositories", compact(stats.total_repos), f"{stats.private_repos} private · {stats.public_repos} public"),
        ("Active projects", compact(stats.active_projects), f"in {len(stats.areas)} areas"),
        ("Commits", compact(stats.commits_12m), "last 12 months"),
        ("Active lately", compact(stats.committed_4w), "projects, last 4 weeks"),
        ("Languages", compact(stats.language_count), "in active projects"),
        ("Open-source forks", compact(stats.forks), f"{stats.active_forks} maintained"),
    ]
    width, height = 840, 104
    cell_w = (width - 16) / len(cells)
    parts = []
    for index, (label, value, note) in enumerate(cells):
        cx = 8 + cell_w * index + cell_w / 2
        if index:
            x = 8 + cell_w * index
            parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="24" y2="{height - 24}" stroke="{theme["grid"]}"/>')
        parts.append(
            f'<text x="{cx:.1f}" y="46" font-size="26" font-weight="600" text-anchor="middle" '
            f'fill="{theme["ink"]}">{esc(value)}</text>'
            f'<text x="{cx:.1f}" y="68" font-size="12" text-anchor="middle" fill="{theme["ink"]}">{esc(label)}</text>'
            f'<text x="{cx:.1f}" y="84" font-size="11" text-anchor="middle" fill="{theme["ink2"]}">{esc(note)}</text>'
        )
    desc = "; ".join(f"{label}: {value} ({note})" for label, value, note in cells)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="t d">'
        f'<title id="t">BlockStorm in numbers</title><desc id="d">{esc(desc)}. {esc(updated_label(stats))}.</desc>'
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" '
        f'fill="{theme["surface"]}" stroke="{theme["border"]}"/>'
        f'<g font-family="{FONT}">{"".join(parts)}</g></svg>\n'
    )


def ago(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return "never"
    days = (now - moment).days
    if days < 1:
        return "today"
    if days < 14:
        return f"{days} day{'s' if days != 1 else ''} ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    if days < 730:
        return f"{days // 30} months ago"
    return f"{days // 365} years ago"


UPSTREAM_MAX_CHARS = 42  # fits the "forked from" column (x 300 to 620) at 13px


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render_forks(stats: Stats, theme: dict[str, str]) -> str:
    """Our public forks: project, upstream, last update and status."""
    width, top, row_h = 840, 80, 40
    rows = stats.forks_list
    height = top + max(1, len(rows)) * row_h + 12
    parts = [
        f'<text x="24" y="{top - 8}" font-size="11" fill="{theme["ink2"]}">PROJECT</text>'
        f'<text x="300" y="{top - 8}" font-size="11" fill="{theme["ink2"]}">FORKED FROM</text>'
        f'<text x="620" y="{top - 8}" font-size="11" fill="{theme["ink2"]}">UPDATED</text>'
    ]
    for index, fork in enumerate(rows):
        y = top + index * row_h
        parts.append(f'<line x1="24" x2="{width - 24}" y1="{y}" y2="{y}" stroke="{theme["grid"]}"/>')
        base = y + 25
        parts.append(f'<text x="24" y="{base}" font-size="14" font-weight="600" fill="{theme["ink"]}">'
                     f'{esc(fork.label)}</text>')
        parts.append(f'<text x="300" y="{base}" font-size="13" fill="{theme["ink2"]}">'
                     f'{esc(shorten(fork.upstream, UPSTREAM_MAX_CHARS) or "—")}</text>')
        parts.append(f'<text x="620" y="{base}" font-size="13" fill="{theme["ink2"]}">'
                     f'{esc(ago(fork.pushed_at, stats.generated))}</text>')
        status = "archived" if fork.archived else "maintained"
        pill_w = 84
        px = width - 24 - pill_w
        stroke = theme["baseline"] if fork.archived else theme["series"]
        parts.append(f'<rect x="{px}" y="{y + 10}" width="{pill_w}" height="20" rx="10" fill="none" stroke="{stroke}"/>'
                     f'<text x="{px + pill_w / 2}" y="{y + 24}" font-size="11" text-anchor="middle" '
                     f'fill="{theme["ink2"]}">{status}</text>')
    if not rows:
        parts.append(f'<text x="24" y="{top + 25}" font-size="13" fill="{theme["ink2"]}">No public forks.</text>')
    desc = "Our open-source forks: " + "; ".join(
        f"{f.label} (from {f.upstream or 'unknown'}, {'archived' if f.archived else 'maintained'}, "
        f"updated {ago(f.pushed_at, stats.generated)})" for f in rows)
    subtitle = f"{stats.active_forks} maintained · {stats.forks - stats.active_forks} archived"
    return card(width, height, theme, "Fork status", subtitle, "".join(parts), desc)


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
    return card(width, height, theme, "Projects by area", subtitle, "".join(parts), desc)


def bar_path(x: float, y: float, width: float, height: float, radius: float = 4) -> str:
    """A horizontal bar square at the baseline (left) and rounded at its end."""
    r = min(radius, height / 2, width)
    end = x + width
    return (
        f"M{x:.1f},{y:.1f}H{end - r:.1f}Q{end:.1f},{y:.1f} {end:.1f},{y + r:.1f}"
        f"V{y + height - r:.1f}Q{end:.1f},{y + height:.1f} {end - r:.1f},{y + height:.1f}H{x:.1f}Z"
    )


RENDERERS: dict[str, Callable[[Stats, dict[str, str]], str]] = {
    "highlights": render_highlights,
    "activity": render_activity,
    "languages": render_languages,
    "areas": render_areas,
    "forks": render_forks,
}


def render_all(stats: Stats) -> dict[str, str]:
    return {f"{name}.svg": render(stats, THEME) for name, render in RENDERERS.items()}


# --------------------------------------------------------------- members mode

CATALOGUE_START = "<!-- catalogue:start -->"
CATALOGUE_END = "<!-- catalogue:end -->"


# Every active project runs its tests in `tests.yml` (organization convention).
# Checking that would need Actions: read, which can read workflow logs, so the
# badge is linked by convention; a repository without the workflow shows
# "no status".
TESTS_WORKFLOW = "tests.yml"


def render_catalogue(org: str, repos: Sequence[Repo], upstream_of: Callable[[str], str | None]) -> str:
    """The members-only project tables. Deterministic: same data, same text."""
    def cell(text: str) -> str:
        return text.replace("|", "\\|").replace("\n", " ")

    def pushed(repo: Repo) -> str:
        return f"{repo.pushed_at:%Y-%m-%d}" if repo.pushed_at else "—"

    lines: list[str] = []
    own = [r for r in repos if r.own and not r.archived]
    order = [label for _, label in AREAS] + [OTHER_AREA]
    for area in order:
        members = sorted((r for r in own if area_of(r.name) == area), key=lambda r: r.name.lower())
        if not members:
            continue
        lines += [f"### {area}", "", "| Repository | What it is | Language | Last push | Tests |", "|---|---|---|---|---|"]
        for repo in members:
            workflow = f"https://github.com/{org}/{repo.name}/actions/workflows/{TESTS_WORKFLOW}"
            badge = f"[![tests]({workflow}/badge.svg)]({workflow})"
            lines.append(f"| [{repo.name}]({repo.html_url}) | {cell(repo.description) or '—'} | "
                         f"{repo.language or '—'} | {pushed(repo)} | {badge} |")
        lines.append("")

    forks = sorted((r for r in repos if r.fork), key=lambda r: (r.archived, r.name.lower()))
    if forks:
        lines += ["### Open-source forks", "", "| Repository | Upstream | Status | Last push |", "|---|---|---|---|"]
        for repo in forks:
            parent = upstream_of(repo.name)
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
        # Binary files (the banner) are checked too; undecodable bytes are dropped.
        texts[str(path)] = path.read_bytes().decode("utf-8", errors="ignore")
    texts["generator"] = Path(__file__).read_text(encoding="utf-8")
    leaks = find_leaks(texts, (r for r in snapshot.repos if r.private))
    if leaks:
        raise StatsError("refusing to publish: " + "; ".join(leaks))
    out.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (out / name).write_text(content, encoding="utf-8")
    print(f"wrote {len(files)} cards: {stats.total_repos} repositories, {stats.commits_12m} commits")


def run_members(org: str, target: Path) -> None:
    """Rewrites the catalogue; only the private profile repository runs this."""
    repos = [Repo.from_api(raw) for raw in paginate(f"orgs/{org}/repos?type=all", gh_api)]
    catalogue = render_catalogue(org, repos, lambda name: parent_of(org, name, gh_api))
    document = target.read_text(encoding="utf-8")
    updated = replace_catalogue(document, catalogue)
    if updated == document:
        print("catalogue unchanged")
        return
    target.write_text(updated, encoding="utf-8")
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
        run_members(args.org, args.members)  # private repository only: full errors are fine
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
