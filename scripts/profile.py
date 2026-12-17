#!/usr/bin/env python3
"""Generator and leak check for the BlockStorm public organization profile.

    python3 -I scripts/profile.py --org blockstormhu               # regenerate profile/
    python3 -I scripts/profile.py --org blockstormhu --check-only  # check profile/ and every tracked file

Regenerating reads every repository the token can see, reduces private repositories to aggregate numbers, and
writes the whole profile/README.md plus the images it needs under profile/assets/ (activity.svg, areas.svg,
languages.svg, swatch-*.svg, spacer.svg) and profile/assets/stats.json, the snapshot they are drawn from. The texts
come from profile/content.json, the technologies from TECH in scripts/tech_badges.py; the header and the buttons
(scripts/profile_assets.py) and the badges are committed and never rewritten here.

The output is deterministic: everything is drawn from stats.json, content.json and TECH, and the snapshot date
changes only when the numbers change, so a run without a real change rewrites every file byte for byte.

The leak check refuses any file under profile/ the profile does not have, any over 1 MiB, and any file there or
tracked in git whose name or content holds a private repository's name or description. The generator runs it on
its own output before writing anything.

Only the Python standard library and the GitHub CLI (`gh`) are used. `gh` reads its token from GH_TOKEN (CI) or
from its own login (local runs), so this script never handles a token itself.

Logs are public (Actions logs of a public repository): no message printed by this script may contain a repository
name, description or API path.
"""

from __future__ import annotations

import argparse
import html
import importlib.util
import json
import re
import subprocess
import sys
import time
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "profile"

API_TIMEOUT_SECONDS = 60
PAGE_SIZE = 100
MAX_PAGES = 50  # bounds every paginated listing (5,000 items)
STATS_RETRIES = 6  # GitHub answers 202 while it computes repository statistics
# GitHub's special profile repositories (public and members-only) are not projects.
PROFILE_REPO_PREFIX = ".github"

# Repository name prefix -> area label. Order is the display order. Labels stay generic: the
# technologies themselves are named only in "What we work with".
AREAS: tuple[tuple[str, str], ...] = (
    ("mc-", "Minecraft plugins"),
    ("web-", "Web apps"),
    ("calagopus-", "Extensions"),
    ("dc-", "Bots"),
    ("infra-", "Infrastructure"),
)
OTHER_AREA = "Other"
AREA_LABELS: tuple[str, ...] = tuple(label for _, label in AREAS) + (OTHER_AREA,)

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

# Every file the profile may contain, relative to the repository root. Anything else under profile/ is refused.
ALLOWED_FILES: tuple[re.Pattern[str], ...] = tuple(re.compile(p) for p in (
    r"profile/README\.md",
    r"profile/content\.json",
    r"profile/assets/stats\.json",
    r"profile/assets/(hero|activity|areas|languages|spacer)\.svg",
    r"profile/assets/swatch-[0-9]+\.svg",
    r"profile/assets/banner\.jpg",
    r"profile/assets/buttons/[a-z0-9-]+\.svg",
    r"profile/assets/badges/[a-z0-9-]+\.svg",
    r"profile/logos/[a-z0-9-]+\.(svg|png)",
))
MAX_FILE_BYTES = 1024 * 1024
# Generated files that a later run may no longer write (fewer languages): removed before writing.
STALE_GENERATED = "assets/swatch-*.svg"


def _load_tech_module():
    """scripts/tech_badges.py, loaded by path: `python3 -I` leaves the script folder off sys.path."""
    spec = importlib.util.spec_from_file_location("tech_badges", Path(__file__).with_name("tech_badges.py"))
    if spec is None or spec.loader is None:
        raise ImportError("scripts/tech_badges.py is missing")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("tech_badges", module)
    spec.loader.exec_module(module)
    return module


tech_badges = _load_tech_module()
TECH_BY_NAME = {tech.name: tech for tech in tech_badges.all_tech()}


class StatsError(Exception):
    """A failure whose message is safe to print in a public log."""


class ContentError(StatsError):
    """profile/content.json is not what the generator expects. Its text is public, so messages may quote keys."""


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
    topics: tuple[str, ...] = ()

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
            topics=tuple(str(topic) for topic in raw.get("topics") or ()),
        )


@dataclass(frozen=True)
class Fork:
    """A public fork of another project: every field is public information."""

    name: str
    upstream: str  # owner/name of the forked project, "" if GitHub no longer knows it
    archived: bool
    updated: str  # YYYY-MM-DD of the last push, "" if never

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
class Language:
    name: str
    percent: float  # one decimal, as shown
    includes: tuple[str, ...] = ()  # for "Other": the languages folded into it, largest first


@dataclass(frozen=True)
class Stats:
    """Aggregates only, exactly what the profile shows: safe to publish. Stored as profile/assets/stats.json."""

    date: str  # YYYY-MM-DD of the snapshot; "" until resolve_date sets it
    org: str
    total_repos: int
    private_repos: int
    public_repos: int
    active_projects: int
    committed_4w: int  # active projects with a commit in the last 4 weeks
    commits_12m: int
    weekly_commits: tuple[int, ...]  # 52 weeks, oldest first
    areas: tuple[tuple[str, int], ...]  # display order, empty areas dropped
    languages: tuple[Language, ...]  # largest first, "Other" last
    language_count: int
    forks: tuple[Fork, ...]  # public forks only, maintained first
    # Technologies our active projects use, by category; only names from tech_badges.TECH, never repository text.
    tech: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def maintained_forks(self) -> int:
        return sum(not fork.archived for fork in self.forks)


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def area_of(name: str) -> str:
    for prefix, label in AREAS:
        if name.startswith(prefix):
            return label
    return OTHER_AREA


# ------------------------------------------------------------------- collection


def collect(org: str, api: Callable[[str], Response] = gh_api,
            sleep: Callable[[float], None] = time.sleep) -> Snapshot:
    """Everything the profile needs. Every call needs only Metadata: read."""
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


def compute(snapshot: Snapshot, org: str) -> Stats:
    """The aggregates, without a date (see resolve_date)."""
    repos = snapshot.repos
    active_own = [r for r in repos if r.own and not r.archived]

    weekly = [0] * 52
    for counts in snapshot.weekly_commits.values():
        weekly = [a + b for a, b in zip(weekly, counts, strict=True)]

    area_counts: dict[str, int] = {}
    for repo in active_own:
        area = area_of(repo.name)
        area_counts[area] = area_counts.get(area, 0) + 1

    totals: dict[str, int] = {}
    for per_repo in snapshot.languages.values():
        for language, size in per_repo.items():
            if int(size) > 0:
                totals[language] = totals.get(language, 0) + int(size)

    used_topics = {topic for repo in active_own for topic in repo.topics}
    forks = sorted(
        (Fork(r.name, snapshot.upstreams.get(r.name, ""), r.archived,
              f"{r.pushed_at:%Y-%m-%d}" if r.pushed_at else "")
         for r in repos if r.fork and not r.private),
        key=lambda f: (f.archived, f.label.lower(), f.name),
    )
    return Stats(
        date="",
        org=org,
        total_repos=len(repos),
        private_repos=sum(r.private for r in repos),
        public_repos=sum(not r.private for r in repos),
        active_projects=len(active_own),
        committed_4w=sum(1 for counts in snapshot.weekly_commits.values() if any(counts[-4:])),
        commits_12m=sum(weekly),
        weekly_commits=tuple(weekly),
        areas=tuple((label, area_counts[label]) for label in AREA_LABELS if area_counts.get(label)),
        languages=language_shares(totals),
        language_count=len(totals),
        forks=tuple(forks),
        tech=tuple((category, tuple(t.name for t in techs))
                   for category, techs in tech_badges.detect(set(totals), used_topics)),
    )


def language_shares(totals: dict[str, int]) -> tuple[Language, ...]:
    """Top languages that own a colour slot, then everything else as Other, in percent to one decimal."""
    grand = sum(totals.values())
    if grand == 0:
        return ()
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    shown = [(name, size) for name, size in ranked if name in LANGUAGE_SLOTS][:MAX_LANGUAGE_SEGMENTS]
    shown_names = {name for name, _ in shown}
    rest = [(name, size) for name, size in ranked if name not in shown_names]
    shares = [Language(name, round(100 * size / grand, 1)) for name, size in shown]
    if rest:
        shares.append(Language(OTHER_AREA, round(100 * sum(size for _, size in rest) / grand, 1),
                               tuple(name for name, _ in rest)))
    return tuple(shares)


# ---------------------------------------------------------------- snapshot file


def stats_to_json(stats: Stats) -> str:
    data = {
        "date": stats.date,
        "org": stats.org,
        "repositories": {"total": stats.total_repos, "private": stats.private_repos, "public": stats.public_repos},
        "active_projects": stats.active_projects,
        "committed_4w": stats.committed_4w,
        "commits_12m": stats.commits_12m,
        "weekly_commits": list(stats.weekly_commits),
        "areas": [{"name": name, "projects": count} for name, count in stats.areas],
        "languages": [{"name": lang.name, "percent": lang.percent, "includes": list(lang.includes)}
                      for lang in stats.languages],
        "language_count": stats.language_count,
        "forks": [{"name": f.name, "upstream": f.upstream, "archived": f.archived, "updated": f.updated}
                  for f in stats.forks],
        "tech": [{"category": category, "items": list(names)} for category, names in stats.tech],
    }
    text = json.dumps(data, indent=2, ensure_ascii=False)
    # Lists of numbers on one line each, so a change shows as one line in a diff.
    text = re.sub(r"\[\s*(-?\d+(?:,\s*-?\d+)*)\s*\]",
                  lambda m: "[" + ", ".join(x.strip() for x in m.group(1).split(",")) + "]", text)
    return text + "\n"


def stats_from_json(text: str) -> Stats:
    data = json.loads(text)
    return Stats(
        date=str(data["date"]),
        org=str(data["org"]),
        total_repos=int(data["repositories"]["total"]),
        private_repos=int(data["repositories"]["private"]),
        public_repos=int(data["repositories"]["public"]),
        active_projects=int(data["active_projects"]),
        committed_4w=int(data["committed_4w"]),
        commits_12m=int(data["commits_12m"]),
        weekly_commits=tuple(int(x) for x in data["weekly_commits"]),
        areas=tuple((str(a["name"]), int(a["projects"])) for a in data["areas"]),
        languages=tuple(Language(str(lang["name"]), float(lang["percent"]), tuple(lang["includes"]))
                        for lang in data["languages"]),
        language_count=int(data["language_count"]),
        forks=tuple(Fork(str(f["name"]), str(f["upstream"]), bool(f["archived"]), str(f["updated"]))
                    for f in data["forks"]),
        tech=tuple((str(t["category"]), tuple(str(n) for n in t["items"])) for t in data["tech"]),
    )


def resolve_date(stats: Stats, previous: str | None, today: str) -> Stats:
    """The snapshot keeps the previous date while the numbers stay the same, so an unchanged run writes the same bytes."""
    if previous is not None:
        try:
            old = stats_from_json(previous)
        except (ValueError, KeyError, TypeError):
            old = None  # unreadable: this run's numbers count as new
        if old is not None and replace(old, date="") == replace(stats, date=""):
            return replace(stats, date=old.date)
    return replace(stats, date=today)


# ---------------------------------------------------------------------- content

CONTENT_KEYS = ("tagline", "intro", "numbers", "activity", "build", "forks", "tech", "how_we_work", "security",
                "footer")


def _text(value: object, where: str, problems: list[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where} must be a non-empty string")
        return ""
    return " ".join(value.split())


def _keys(value: object, where: str, expected: Sequence[str], problems: list[str]) -> dict:
    if not isinstance(value, dict):
        problems.append(f"{where} must be an object")
        return {}
    missing = [key for key in expected if key not in value]
    unknown = sorted(key for key in value if key not in expected)
    if missing:
        problems.append(f"{where} is missing {', '.join(missing)}")
    if unknown:
        problems.append(f"{where} has unknown keys {', '.join(unknown)}")
    return value


def load_content(text: str) -> dict:
    """profile/content.json, validated and with whitespace collapsed. Raises ContentError listing every problem."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContentError(f"content.json is not valid JSON (line {exc.lineno})") from exc
    problems: list[str] = []
    top = _keys(raw, "content.json", CONTENT_KEYS, problems)
    content: dict = {}
    for key in ("tagline", "intro", "numbers", "activity", "tech", "security", "footer"):
        content[key] = _text(top.get(key), key, problems)
    build = _keys(top.get("build", {}), "build", ("intro", "areas"), problems)
    areas = _keys(build.get("areas", {}), "build.areas", AREA_LABELS, problems)
    content["build"] = {
        "intro": _text(build.get("intro"), "build.intro", problems),
        "areas": {label: _text(areas.get(label), f"build.areas.{label}", problems) for label in AREA_LABELS},
    }
    forks = _keys(top.get("forks", {}), "forks", ("intro", "note"), problems)
    content["forks"] = {key: _text(forks.get(key), f"forks.{key}", problems) for key in ("intro", "note")}
    items = top.get("how_we_work")
    if not isinstance(items, list) or not items:
        problems.append("how_we_work must be a non-empty list")
        items = []
    content["how_we_work"] = []
    for index, item in enumerate(items):
        where = f"how_we_work[{index}]"
        item = _keys(item, where, ("title", "text"), problems)
        content["how_we_work"].append({key: _text(item.get(key), f"{where}.{key}", problems)
                                       for key in ("title", "text")})
    if problems:
        raise ContentError("profile/content.json: " + "; ".join(problems))
    return content


# ------------------------------------------------------------------ leak guard


def normalize(text: str) -> str:
    """Character references decoded, Unicode in NFC, whitespace collapsed: how a reader sees the text."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", html.unescape(text)))


def find_leaks(texts: dict[str, str], private_repos: Iterable[Repo]) -> list[str]:
    """Labels of the texts that contain a private repository's name or description.

    A name counts only as a whole token: letters, digits, "_" and "-" around it make it part of another word, so
    "stats" does not match "statistics" or "web-stats"; anything else ends it, a "." too, so "stats.git" matches.
    A description counts from 12 characters. Findings name the label and the kind of value, never the value,
    because they are printed to a public log.
    """
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for repo in private_repos:
        name = normalize(repo.name)
        patterns.append(("name", re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])", re.IGNORECASE)))
        description = normalize(repo.description).strip()
        if len(description) >= 12:
            patterns.append(("description", re.compile(re.escape(description), re.IGNORECASE)))
    findings = []
    for label, text in texts.items():
        plain = normalize(text)
        kinds = sorted({kind for kind, pattern in patterns if pattern.search(plain)})
        findings.extend(f"{label} contains a private repository {kind}" for kind in kinds)
    return findings


def check_files(files: dict[str, bytes | None], private_repos: Sequence[Repo], *, profile_only: bool) -> list[str]:
    """Problems with files to be published, keyed by their path relative to the repository root.

    With profile_only, every file must be a regular file the profile has, of at most MAX_FILE_BYTES. A path whose
    name leaks is reported without its name.
    """
    leaking_names = sorted(path for path in files if find_leaks({"name": path}, private_repos))
    problems = ["a file name contains a private repository name" for _ in leaking_names]

    def label(path: str) -> str:
        return "a file whose name is withheld" if path in leaking_names else path

    texts: dict[str, str] = {}
    for path, data in sorted(files.items()):
        if data is None:
            problems.append(f"{label(path)}: not a regular file")
            continue
        if profile_only:
            if not any(pattern.fullmatch(path) for pattern in ALLOWED_FILES):
                problems.append(f"{label(path)}: a file the profile does not have")
                continue
            if len(data) > MAX_FILE_BYTES:
                problems.append(f"{label(path)}: larger than {MAX_FILE_BYTES} bytes")
        # Images byte for byte, so their text chunks are checked too; everything else as UTF-8.
        binary = path.endswith((".jpg", ".png"))
        texts[label(path)] = data.decode("latin-1") if binary else data.decode("utf-8", errors="replace")
    return problems + find_leaks(texts, private_repos)


def profile_files(root: Path) -> dict[str, bytes | None]:
    """Every entry under profile/ but directories, by its path relative to root; None for a link or special file."""
    files: dict[str, bytes | None] = {}
    for path in sorted((root / "profile").rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            files[rel] = None
        elif path.is_file():
            files[rel] = path.read_bytes()
    return files


def tracked_files(root: Path) -> dict[str, bytes]:
    """Every file git tracks, by its path."""
    try:
        proc = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, timeout=60,
                              check=True)
    except (subprocess.SubprocessError, FileNotFoundError) as exc:
        raise StatsError("could not list the tracked files") from exc
    files = {}
    for name in proc.stdout.decode("utf-8").split("\0"):
        if name and (root / name).is_file():
            files[name] = (root / name).read_bytes()
    return files


def private_repos_of(org: str, api: Callable[[str], Response] = gh_api) -> list[Repo]:
    repos = [Repo.from_api(raw) for raw in paginate(f"orgs/{org}/repos?type=all", api)]
    private = [repo for repo in repos if repo.private]
    # No private repository at all means the token lost access, and the check would pass without checking.
    if not private:
        raise StatsError("no private repository is visible: check the App's installation")
    return private


def check_repository(root: Path, private: Sequence[Repo]) -> list[str]:
    """Everything under profile/ (allowlist, size, names, contents) and every tracked file (names, contents)."""
    in_profile = profile_files(root)
    others = {path: data for path, data in tracked_files(root).items() if path not in in_profile}
    return check_files(in_profile, private, profile_only=True) + check_files(others, private, profile_only=False)


# ---------------------------------------------------------------------- render

FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
WIDTH = 840

# One dark brand style for every chart: the profile opens with the dark banner,
# so the charts match it in both GitHub themes. Colours were checked with the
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


# Entrance animations, played once when the image loads. Elements keep their
# final look when animations are off (reduced motion, or a viewer without
# CSS animation support), because nothing is hidden outside the keyframes.
ANIMATION_STYLE = (
    "<style>"
    ".rise{animation:rise .6s cubic-bezier(.2,.7,.2,1) both}"
    ".grow-y{transform-box:fill-box;transform-origin:50% 100%;animation:grow-y .7s cubic-bezier(.2,.7,.2,1) both}"
    ".grow-x{transform-box:fill-box;transform-origin:0 50%;animation:grow-x .8s cubic-bezier(.2,.7,.2,1) both}"
    "@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}"
    "@keyframes grow-y{from{transform:scaleY(0)}to{transform:none}}"
    "@keyframes grow-x{from{transform:scaleX(0)}to{transform:none}}"
    "@media (prefers-reduced-motion: reduce){*{animation:none!important}}"
    "</style>"
)


def delay(seconds: float) -> str:
    return f' style="animation-delay:{seconds:.2f}s"'


def esc(value: object) -> str:
    """For attributes and markup alike."""
    return html.escape(str(value), quote=True)


def txt(value: object) -> str:
    """For text outside attributes: quotes stay readable in the README source."""
    return html.escape(str(value), quote=False)


def compact(value: int) -> str:
    if value >= 10_000:
        return f"{value / 1000:.1f}K".replace(".0K", "K")
    return f"{value:,}"


def card(width: int, height: int, theme: dict[str, str], title: str, subtitle: str,
         body: str, desc: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="t d">'
        f'<title id="t">{esc(title)}</title><desc id="d">{esc(desc)}</desc>{ANIMATION_STYLE}'
        f'<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" '
        f'fill="{theme["surface"]}" stroke="{theme["border"]}"/>'
        f'<rect class="grow-x" x="24" y="0.5" width="40" height="3" rx="1.5" fill="{theme["accent"]}"/>'
        f'<g font-family="{FONT}">'
        f'<g class="rise"><text x="24" y="34" font-size="16" font-weight="600" fill="{theme["ink"]}">{esc(title)}</text>'
        f'<text x="{width - 24}" y="34" font-size="12" text-anchor="end" fill="{theme["ink2"]}">{esc(subtitle)}</text></g>'
        f"{body}</g></svg>\n"
    )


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


def bar_path(x: float, y: float, width: float, height: float, radius: float = 4) -> str:
    """A horizontal bar square at the baseline (left) and rounded at its end."""
    r = min(radius, height / 2, width)
    end = x + width
    return (
        f"M{x:.1f},{y:.1f}H{end - r:.1f}Q{end:.1f},{y:.1f} {end:.1f},{y + r:.1f}"
        f"V{y + height - r:.1f}Q{end:.1f},{y + height:.1f} {end - r:.1f},{y + height:.1f}H{x:.1f}Z"
    )


def render_activity(stats: Stats, theme: dict[str, str] = THEME) -> str:
    """Commits per week over the last 52 weeks, the newest week ending at the snapshot date."""
    width, height = WIDTH, 250
    left, right, top, base = 64, 816, 64, 206
    weeks = list(stats.weekly_commits)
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

    first_week = date.fromisoformat(stats.date) - timedelta(weeks=len(weeks) - 1)
    last_month = None
    peak_index = weeks.index(peak) if peak else -1
    for index, count in enumerate(weeks):
        x = left + index * slot + (slot - bar_w) / 2
        if count:
            h = plot_h * count / scale_max
            parts.append(f'<path class="grow-y"{delay(0.2 + index * 0.012)} '
                         f'd="{column_path(x, base, bar_w, h)}" fill="{theme["series"]}"/>')
        week_start = first_week + timedelta(weeks=index)
        if week_start.month != last_month and index < len(weeks) - 2:
            if last_month is not None or week_start.day <= 7:
                parts.append(f'<text x="{x:.1f}" y="{base + 18}" font-size="11" fill="{theme["ink2"]}">'
                             f'{week_start:%b}</text>')
            last_month = week_start.month
    if peak_index >= 0:
        x = left + peak_index * slot + slot / 2
        y = base - plot_h * peak / scale_max - 6
        parts.append(f'<text class="rise"{delay(1.0)} x="{x:.1f}" y="{y:.1f}" font-size="11" text-anchor="middle" '
                     f'fill="{theme["ink"]}">{compact(peak)}</text>')

    subtitle = f"{compact(stats.commits_12m)} commits · {stats.date}"
    return card(width, height, theme, "Commits per week", subtitle, "".join(parts), activity_alt(stats))


def activity_alt(stats: Stats) -> str:
    peak = max(stats.weekly_commits, default=0)
    return (f"Weekly commits on the default branches of our active projects over the last 52 weeks: "
            f"{stats.commits_12m:,} in total, at most {peak:,} in one week.")


def render_areas(stats: Stats, theme: dict[str, str] = THEME) -> str:
    """Active projects per area, one bar each."""
    left, right, top, row_h, bar_h = 200, 760, 62, 28, 14
    height = top + max(1, len(stats.areas)) * row_h + 12
    peak = max((count for _, count in stats.areas), default=1)

    parts = []
    for index, (label, count) in enumerate(stats.areas):
        y = top + index * row_h
        w = (right - left) * count / peak
        parts.append(f'<text x="{left - 12}" y="{y + 11}" font-size="13" text-anchor="end" fill="{theme["ink"]}">'
                     f'{esc(label)}</text>')
        parts.append(f'<path class="grow-x"{delay(0.2 + index * 0.08)} d="{bar_path(left, y, w, bar_h)}" '
                     f'fill="{theme["series"]}"/>')
        parts.append(f'<text class="rise"{delay(0.6 + index * 0.08)} x="{left + w + 8:.1f}" y="{y + 11}" '
                     f'font-size="13" fill="{theme["ink2"]}">{count}</text>')
    if not stats.areas:
        parts.append(f'<text x="24" y="{top + 11}" font-size="13" fill="{theme["ink2"]}">No active projects.</text>')

    subtitle = f"{stats.active_projects} active projects"
    return card(WIDTH, height, theme, "Projects by area", subtitle, "".join(parts), areas_alt(stats))


def areas_alt(stats: Stats) -> str:
    return "Active projects per area: " + (", ".join(f"{label} {count}" for label, count in stats.areas) or "none")


def language_colour(name: str, theme: dict[str, str] = THEME) -> str:
    return theme["other"] if name == OTHER_AREA else theme["langs"].split(",")[LANGUAGE_SLOTS[name]]


def render_languages(stats: Stats, theme: dict[str, str] = THEME) -> str:
    """The language share as one stacked bar; the legend is text in the README."""
    height = 14
    total = sum(lang.percent for lang in stats.languages) or 1.0
    segments = []
    x = 0.0
    for index, lang in enumerate(stats.languages):
        w = WIDTH * lang.percent / total
        segments.append(f'<rect class="grow-x"{delay(0.2 + index * 0.12)} x="{x:.1f}" y="1" '
                        f'width="{max(w - 2, 1):.1f}" height="12" fill="{language_colour(lang.name, theme)}"/>')
        x += w
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" viewBox="0 0 {WIDTH} {height}" '
        f'role="img" aria-labelledby="t"><title id="t">{esc(languages_alt(stats))}</title>{ANIMATION_STYLE}'
        f'<clipPath id="bar"><rect x="0" y="1" width="{WIDTH}" height="12" rx="4"/></clipPath>'
        f'<g clip-path="url(#bar)">{"".join(segments)}</g></svg>\n'
    )


def languages_alt(stats: Stats) -> str:
    return "Share of code by language in our active projects: " + (
        ", ".join(f"{lang.name} {lang.percent:.1f}%" for lang in stats.languages) or "none yet")


def render_swatch(colour: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">'
            f'<rect width="12" height="12" rx="2.5" fill="{colour}"/></svg>\n')


# An empty, invisible image as wide as the charts. GitHub sizes README tables to their content; one of these sized
# in % in each cell makes the numbers table fill the page and still shrink on narrow screens. Floated, it takes no
# line of its own; at 90%, because GitHub pads a floated image and at 100% the table would overflow.
SPACER = f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="1" viewBox="0 0 {WIDTH} 1" aria-hidden="true"/>\n'


# ---------------------------------------------------------------------- README

GITHUB = "https://github.com"
REPO_NAME = re.compile(r"[A-Za-z0-9._-]+")
UPSTREAM = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?/[A-Za-z0-9._-]+")

BUTTONS: dict[str, tuple[str, str]] = {  # button file -> (label, link suffix after github.com/)
    "forks": ("Open-source forks", "orgs/{org}/repositories?type=fork"),
    "repositories": ("Public repositories", "orgs/{org}/repositories?type=public"),
    "security": ("Security policy", "{org}/.github/blob/main/SECURITY.md"),
    "report": ("Report a vulnerability", "{org}/.github/security/advisories/new"),
}


def still(img: str) -> str:
    """An image GitHub does not link to its own file."""
    return f"<picture>{img}</picture>"


def button(name: str, org: str) -> str:
    label, link = BUTTONS[name]
    return (f'<a href="{GITHUB}/{esc(link.format(org=org))}"><img src="assets/buttons/{name}.svg" height="40" '
            f'alt="{esc(label)}"></a>')


def numbers_table(stats: Stats) -> list[str]:
    cells = [
        ("Repositories", stats.total_repos, f"{stats.private_repos} private · {stats.public_repos} public"),
        ("Active projects", stats.active_projects, f"in {len(stats.areas)} areas"),
        ("Commits", stats.commits_12m, "last 12 months"),
        ("Active lately", stats.committed_4w, "projects, last 4 weeks"),
        ("Languages", stats.language_count, "in active projects"),
        ("Open-source forks", len(stats.forks), f"{stats.maintained_forks} maintained"),
    ]
    spacer = still('<img src="assets/spacer.svg" width="90%" height="1" alt="" align="left">')
    return ["<table>", "<tr>"] + [
        f'<td align="center" valign="top" width="{100 // len(cells)}%">{spacer}<b>{value:,}</b><br><sub>{esc(label.upper())}'
        f"</sub><br><sub>{esc(note)}</sub></td>"
        for label, value, note in cells
    ] + ["</tr>", "</table>"]


def languages_legend(stats: Stats) -> str:
    entries = []
    for index, lang in enumerate(stats.languages):
        name = f"{lang.name} ({', '.join(lang.includes)})" if lang.includes else lang.name
        swatch = still(f'<img src="assets/swatch-{index}.svg" width="12" height="12" alt="">')
        entries.append(f"{swatch} {esc(name)} <b>{lang.percent:.1f}%</b>")
    return " &nbsp; ".join(entries) or "No code yet."


def areas_table(stats: Stats, content: dict) -> list[str]:
    rows = [f'<tr><td><b>{esc(label)}</b></td><td align="right">{count}</td>'
            f'<td>{txt(content["build"]["areas"][label])}</td></tr>' for label, count in stats.areas]
    return ["<table>", '<tr><th align="left">Area</th><th align="right">Active projects</th>'
            '<th align="left">What we build there</th></tr>', *rows, "</table>"]


def forks_table(stats: Stats) -> list[str]:
    if not stats.forks:
        return ["We have no public forks at the moment."]
    rows = []
    for fork in stats.forks:
        if not REPO_NAME.fullmatch(fork.name):
            raise StatsError("a fork has a name GitHub does not allow")
        project = f'<a href="{GITHUB}/{esc(stats.org)}/{esc(fork.name)}"><b>{esc(fork.label)}</b></a>'
        if UPSTREAM.fullmatch(fork.upstream):
            upstream = f'<a href="{GITHUB}/{esc(fork.upstream)}">{esc(fork.upstream)}</a>'
        else:
            upstream = "unknown"
        status = "archived" if fork.archived else "maintained"
        rows.append(f"<tr><td>{project}</td><td>{upstream}</td><td>{esc(fork.updated or 'never')}</td>"
                    f"<td>{status}</td></tr>")
    return ["<table>", '<tr><th align="left">Project</th><th align="left">Forked from</th>'
            '<th align="left">Last updated</th><th align="left">Status</th></tr>', *rows, "</table>"]


def tech_table(stats: Stats) -> list[str]:
    if not stats.tech:
        return ["Nothing detected yet."]
    rows = []
    for category, names in stats.tech:
        badges = " ".join(
            f'<a href="{esc(TECH_BY_NAME[name].url)}"><img src="assets/badges/{tech_badges.badge_file(name)}" '
            f'height="24" alt="{esc(name)}"></a>' for name in names)
        rows.append(f'<tr><td width="200"><sub><b>{esc(category)}</b></sub></td><td>{badges}</td></tr>')
    return ["<table>", *rows, "</table>"]


def render_readme(stats: Stats, content: dict) -> str:
    org = stats.org
    lines = [
        "<!-- Generated by scripts/profile.py from profile/content.json and GitHub: edit those, not this file. -->",
        "",
        '<p align="center">',
        "  " + still('<img src="assets/hero.svg" width="100%" alt="BlockStorm">'),
        "</p>",
        "",
        f'<h3 align="center">{txt(content["tagline"])}</h3>',
        "",
        '<p align="center">',
        f'  {txt(content["intro"])}',
        "</p>",
        "",
        '<p align="center">',
        *(f"  {button(name, org)}" for name in ("forks", "repositories", "security", "report")),
        "</p>",
        "",
        "## By the numbers",
        "",
        f'{txt(content["numbers"])}, {stats.date}.',
        "",
        *numbers_table(stats),
        "",
        "## Activity",
        "",
        txt(content["activity"]),
        "",
        '<p align="center">',
        "  " + still(f'<img src="assets/activity.svg" width="100%" alt="{esc(activity_alt(stats))}">'),
        "</p>",
        "",
        "### Languages",
        "",
        still(f'<img src="assets/languages.svg" width="100%" alt="{esc(languages_alt(stats))}">'),
        "",
        languages_legend(stats),
        "",
        f"<sub>Share of code in our {stats.active_projects} active projects; forks and archived repositories are "
        f"not counted.</sub>",
        "",
        "### Projects per area",
        "",
        '<p align="center">',
        "  " + still(f'<img src="assets/areas.svg" width="100%" alt="{esc(areas_alt(stats))}">'),
        "</p>",
        "",
        "## What we build",
        "",
        txt(content["build"]["intro"]),
        "",
        *areas_table(stats, content),
        "",
        "## Open-source forks",
        "",
        txt(content["forks"]["intro"]),
        "",
        *forks_table(stats),
        "",
        f'<sub>{txt(content["forks"]["note"])}</sub>',
        "",
        "## What we work with",
        "",
        txt(content["tech"]),
        "",
        *tech_table(stats),
        "",
        "## How we work",
        "",
        *(f'- **{txt(item["title"])}:** {txt(item["text"])}' for item in content["how_we_work"]),
        "",
        "## Security",
        "",
        txt(content["security"]),
        "",
        "<p>",
        f"  {button('report', org)}",
        f"  {button('security', org)}",
        "</p>",
        "",
        "---",
        "",
        f'<sub>{txt(content["footer"])}</sub>',
        "",
    ]
    return "\n".join(lines)


def render_profile(stats: Stats, content: dict) -> dict[str, str]:
    """Every generated file, by its path under profile/. A pure function of its inputs."""
    files = {
        "README.md": render_readme(stats, content),
        "assets/activity.svg": render_activity(stats),
        "assets/areas.svg": render_areas(stats),
        "assets/languages.svg": render_languages(stats),
        "assets/spacer.svg": SPACER,
        "assets/stats.json": stats_to_json(stats),
    }
    for index, lang in enumerate(stats.languages):
        files[f"assets/swatch-{index}.svg"] = render_swatch(language_colour(lang.name))
    return files


# ------------------------------------------------------------------------ main


def generate(snapshot: Snapshot, org: str, profile: Path, today: str) -> Stats:
    """Renders the profile into `profile`, or raises without writing anything if an output would leak."""
    private = [repo for repo in snapshot.repos if repo.private]
    if not private:
        raise StatsError("no private repository is visible: check the App's installation")
    content_text = (profile / "content.json").read_text(encoding="utf-8")
    content = load_content(content_text)
    previous_path = profile / "assets" / "stats.json"
    previous = previous_path.read_text(encoding="utf-8") if previous_path.is_file() else None
    stats = resolve_date(compute(snapshot, org), previous, today)
    for _, names in stats.tech:
        for name in names:
            if not (tech_badges.BADGES / tech_badges.badge_file(name)).is_file():
                raise StatsError(f"there is no badge for {name}: run scripts/tech_badges.py")
    files = render_profile(stats, content)
    texts = {f"profile/{name}": text for name, text in files.items()}
    texts["profile/content.json"] = content_text
    texts["generator"] = Path(__file__).read_text(encoding="utf-8")
    leaks = find_leaks(texts, private)
    if leaks:
        raise StatsError("refusing to write: " + "; ".join(leaks))
    # Only now are old files replaced, so a failed run leaves the last good profile in place.
    for stale in (profile / "assets").glob(STALE_GENERATED.removeprefix("assets/")):
        if f"assets/{stale.name}" not in files:
            stale.unlink()
    for name, text in files.items():
        path = profile / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return stats


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--org", required=True)
    parser.add_argument("--check-only", action="store_true",
                        help="only check profile/ and every tracked file; write nothing")
    args = parser.parse_args(argv)
    try:
        if args.check_only:
            problems = check_repository(ROOT, private_repos_of(args.org))
            for problem in problems:
                print(f"refused: {problem}", file=sys.stderr)
            if problems:
                return 1
            print("checked profile/ and every tracked file: nothing private, nothing unexpected")
            return 0
        snapshot = collect(args.org)
        today = f"{datetime.now(UTC):%Y-%m-%d}"
        stats = generate(snapshot, args.org, PROFILE, today)
        print(f"wrote the profile: snapshot {stats.date}, {stats.total_repos} repositories, "
              f"{stats.commits_12m} commits")
    except StatsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - public log: print the type, never the value
        print(f"error: unexpected {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
