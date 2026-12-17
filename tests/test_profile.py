"""Unit tests for scripts/profile.py. Synthetic data only (made-up repository names); no network."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
ROOT = SCRIPTS.parent


def load_profile_module():
    """scripts/profile.py by path, under another name: `profile` is also a standard library module."""
    if "bs_profile" in sys.modules:
        return sys.modules["bs_profile"]
    spec = importlib.util.spec_from_file_location("bs_profile", SCRIPTS / "profile.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["bs_profile"] = module
    spec.loader.exec_module(module)
    return module


p = load_profile_module()

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
TODAY = "2026-06-15"
ORG = "example-org"
CONTENT_TEXT = (ROOT / "profile" / "content.json").read_text(encoding="utf-8")


def repo(name: str, *, private: bool = True, fork: bool = False, archived: bool = False,
         description: str = "", language: str = "Java", pushed_days_ago: int | None = 3,
         topics: tuple[str, ...] = ()) -> p.Repo:
    pushed = NOW - timedelta(days=pushed_days_ago) if pushed_days_ago is not None else None
    return p.Repo(name, description, private, fork, archived, language, pushed, topics)


def raw_repo(name: str, **overrides: object) -> dict:
    raw = {"name": name, "description": None, "private": True, "fork": False, "archived": False,
           "language": "Java", "pushed_at": "2026-06-10T00:00:00Z",
           "html_url": f"https://github.com/example-org/{name}"}
    raw.update(overrides)
    return raw


def snapshot() -> p.Snapshot:
    repos = [
        repo("mc-alpha", description="A synthetic gameplay plugin", topics=("paper", "redis")),
        repo("mc-beta", pushed_days_ago=90),
        repo("web-gamma", language="TypeScript", topics=("react",)),
        repo("loose-tool"),
        repo("archive-old", archived=True, pushed_days_ago=400),
        repo("upstream-fork", private=False, fork=True),
        repo("old-fork", private=False, fork=True, archived=True, pushed_days_ago=None),
        repo("secret-fork", fork=True),
        repo(".github", private=False, language=""),
        repo(".github-members", language=""),
    ]
    weekly = {name: [1] * 52 for name in ("mc-alpha", "mc-beta", "web-gamma", "loose-tool")}
    languages = {"mc-alpha": {"Java": 600}, "web-gamma": {"TypeScript": 300, "Go": 100}}
    return p.Snapshot(repos, languages, weekly, {"upstream-fork": "someone/Upstream", "old-fork": ""})


def stats(today: str = TODAY) -> p.Stats:
    return p.resolve_date(p.compute(snapshot(), ORG), None, today)


def content() -> dict:
    return p.load_content(CONTENT_TEXT)


class FakeApi:
    """Answers API paths from a dict of path prefix -> list of responses."""

    def __init__(self, routes: dict[str, list[p.Response]]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, path: str) -> p.Response:
        self.calls.append(path)
        for prefix, responses in self.routes.items():
            if path.startswith(prefix):
                return responses.pop(0) if len(responses) > 1 else responses[0]
        raise AssertionError(f"unexpected path {path}")


class ComputeTests(unittest.TestCase):
    def test_counts(self) -> None:
        s = stats()
        self.assertEqual(s.total_repos, 10)
        self.assertEqual((s.private_repos, s.public_repos), (7, 3))
        self.assertEqual(s.active_projects, 4)  # forks, archived and profile repositories excluded
        self.assertEqual(s.committed_4w, 4)
        self.assertEqual(s.commits_12m, 4 * 52)

    def test_projects_with_recent_commits(self) -> None:
        snap = snapshot()
        weekly = dict(snap.weekly_commits, **{"mc-beta": [3] * 48 + [0] * 4})
        s = p.compute(p.Snapshot(snap.repos, snap.languages, weekly), ORG)
        self.assertEqual(s.committed_4w, 3)

    def test_areas_follow_prefixes_in_display_order(self) -> None:
        self.assertEqual(stats().areas, (("Minecraft plugins", 2), ("Web apps", 1), ("Other", 1)))

    def test_generic_area_labels(self) -> None:
        snap = p.Snapshot([repo("calagopus-x"), repo("dc-y")], {}, {"calagopus-x": [0] * 52, "dc-y": [0] * 52})
        self.assertEqual(p.compute(snap, ORG).areas, (("Extensions", 1), ("Bots", 1)))

    def test_tech_comes_from_languages_and_topics_of_active_projects_only(self) -> None:
        repos = [
            repo("mc-a", topics=("paper", "redis", "made-up-topic")),
            repo("web-b", topics=("react",)),
            repo("archive-c", archived=True, topics=("ansible",)),
            repo("some-fork", fork=True, private=False, topics=("zabbix",)),
        ]
        languages = {"mc-a": {"Java": 10, "Go": 5}, "web-b": {"TypeScript": 0}}
        s = p.compute(p.Snapshot(repos, languages, {}), ORG)
        self.assertEqual(dict(s.tech), {
            "LANGUAGES": ("Java",),  # Go has no badge; TypeScript has no code
            "MINECRAFT PLATFORM": ("Paper",),
            "WEB & APPLICATIONS": ("React",),
            "DATA STORES": ("Redis",),
        })

    def test_language_without_a_slot_folds_into_other(self) -> None:
        s = stats()
        self.assertEqual([lang.name for lang in s.languages], ["Java", "TypeScript", "Other"])
        self.assertEqual(s.languages[-1].includes, ("Go",))
        self.assertAlmostEqual(sum(lang.percent for lang in s.languages), 100.0, places=1)
        self.assertEqual(s.language_count, 3)

    def test_language_shares_cap_and_empty(self) -> None:
        totals = {name: 100 - i for i, name in enumerate(p.LANGUAGE_SLOTS)}
        shares = p.language_shares(totals)
        self.assertEqual(len(shares), p.MAX_LANGUAGE_SEGMENTS + 1)
        self.assertEqual(shares[-1].name, "Other")
        self.assertEqual(p.language_shares({}), ())

    def test_only_public_forks_maintained_first(self) -> None:
        s = stats()
        self.assertEqual([f.label for f in s.forks], ["Upstream", "old-fork"])
        self.assertEqual(s.forks[0].updated, "2026-06-12")
        self.assertEqual(s.forks[1].updated, "")
        self.assertEqual(s.maintained_forks, 1)


class SnapshotFileTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        s = stats()
        self.assertEqual(p.stats_from_json(p.stats_to_json(s)), s)

    def test_number_lists_stay_on_one_line(self) -> None:
        text = p.stats_to_json(stats())
        self.assertIn('"weekly_commits": [' + ", ".join(["4"] * 52) + "]", text)
        self.assertTrue(text.endswith("}\n"))

    def test_date_kept_when_numbers_are_unchanged(self) -> None:
        previous = p.stats_to_json(stats("2026-06-01"))
        later = p.resolve_date(p.compute(snapshot(), ORG), previous, "2026-06-15")
        self.assertEqual(later.date, "2026-06-01")

    def test_date_moves_when_a_number_changes(self) -> None:
        previous = p.stats_to_json(stats("2026-06-01"))
        changed = replace(p.compute(snapshot(), ORG), commits_12m=1)
        self.assertEqual(p.resolve_date(changed, previous, "2026-06-15").date, "2026-06-15")

    def test_unreadable_previous_snapshot_counts_as_changed(self) -> None:
        self.assertEqual(p.resolve_date(p.compute(snapshot(), ORG), "{not json", TODAY).date, TODAY)
        self.assertEqual(p.resolve_date(p.compute(snapshot(), ORG), "{}", TODAY).date, TODAY)


class ContentTests(unittest.TestCase):
    def valid(self) -> dict:
        return json.loads(CONTENT_TEXT)

    def problems(self, data: object) -> str:
        with self.assertRaises(p.ContentError) as ctx:
            p.load_content(json.dumps(data))
        return str(ctx.exception)

    def test_committed_content_is_valid_and_covers_every_area(self) -> None:
        c = content()
        self.assertEqual(set(c["build"]["areas"]), set(p.AREA_LABELS))
        self.assertTrue(c["how_we_work"])

    def test_missing_and_unknown_keys(self) -> None:
        data = self.valid()
        del data["footer"]
        data["extra"] = "x"
        message = self.problems(data)
        self.assertIn("content.json is missing footer", message)
        self.assertIn("content.json has unknown keys extra", message)

    def test_empty_or_wrong_types(self) -> None:
        data = self.valid()
        data["tagline"] = "   "
        data["how_we_work"] = "not a list"
        data["forks"]["note"] = 3
        message = self.problems(data)
        self.assertIn("tagline must be a non-empty string", message)
        self.assertIn("how_we_work must be a non-empty list", message)
        self.assertIn("forks.note must be a non-empty string", message)

    def test_area_descriptions_must_match_the_areas(self) -> None:
        data = self.valid()
        del data["build"]["areas"]["Bots"]
        data["build"]["areas"]["Discord bots"] = "x"
        message = self.problems(data)
        self.assertIn("build.areas is missing Bots", message)
        self.assertIn("build.areas has unknown keys Discord bots", message)

    def test_how_we_work_items(self) -> None:
        data = self.valid()
        data["how_we_work"].append({"title": "Only a title"})
        self.assertIn("how_we_work[4] is missing text", self.problems(data))

    def test_not_json(self) -> None:
        with self.assertRaises(p.ContentError):
            p.load_content("{")

    def test_whitespace_is_collapsed(self) -> None:
        data = self.valid()
        data["intro"] = "two\n   lines"
        self.assertEqual(p.load_content(json.dumps(data))["intro"], "two lines")


class LeakGuardTests(unittest.TestCase):
    private = [repo("mc-secretplugin", description="Very confidential anticheat thing")]

    def test_finds_name_case_insensitively_without_echoing_it(self) -> None:
        findings = p.find_leaks({"card.svg": "<text>MC-SecretPlugin</text>"}, self.private)
        self.assertEqual(findings, ["card.svg contains a private repository name"])
        self.assertNotIn("secretplugin", " ".join(findings).lower())

    def test_finds_description(self) -> None:
        findings = p.find_leaks({"README.md": "we ship a very CONFIDENTIAL\n  anticheat thing"}, self.private)
        self.assertEqual(findings, ["README.md contains a private repository description"])

    def test_finds_values_behind_character_references(self) -> None:
        self.assertEqual(p.find_leaks({"a.svg": "mc&#45;secretplugin"}, self.private),
                         ["a.svg contains a private repository name"])

    def test_clean_output_passes(self) -> None:
        self.assertEqual(p.find_leaks({"a.svg": "Minecraft plugins 2"}, self.private), [])

    def test_names_match_only_as_whole_tokens(self) -> None:
        private = [repo("stats")]
        self.assertEqual(p.find_leaks({"a.svg": "statistics and stats-card and web-stats"}, private), [])
        for text in ("see (stats) for details", "github.com/example-org/stats/issues", "clone stats.git"):
            with self.subTest(text=text):
                self.assertEqual(p.find_leaks({"a.md": text}, private), ["a.md contains a private repository name"])

    def test_short_descriptions_are_not_needles(self) -> None:
        private = [repo("mc-x1y2z3", description="Plugin")]
        self.assertEqual(p.find_leaks({"a.svg": "Minecraft plugin"}, private), [])

    def test_generator_itself_names_no_private_repository(self) -> None:
        source = (SCRIPTS / "profile.py").read_text(encoding="utf-8")
        self.assertEqual(p.find_leaks({"generator": source}, self.private), [])


class FileCheckTests(unittest.TestCase):
    private = [repo("mc-secretplugin", description="Very confidential anticheat thing")]

    def clean(self) -> dict[str, bytes | None]:
        return {
            "profile/README.md": b"# Hello",
            "profile/content.json": b"{}",
            "profile/assets/activity.svg": b"<svg/>",
            "profile/assets/swatch-3.svg": b"<svg/>",
            "profile/assets/banner.jpg": b"\xff\xd8\xff",
            "profile/assets/badges/java.svg": b"<svg/>",
            "profile/logos/paper.svg": b"<svg/>",
        }

    def test_clean_profile_passes(self) -> None:
        self.assertEqual(p.check_files(self.clean(), self.private, profile_only=True), [])

    def test_refuses_a_leaking_file(self) -> None:
        files = self.clean() | {"profile/README.md": b"Built by mc-secretplugin"}
        self.assertEqual(p.check_files(files, self.private, profile_only=True),
                         ["profile/README.md contains a private repository name"])

    def test_refuses_a_leak_inside_a_binary_file(self) -> None:
        files = self.clean() | {"profile/logos/paper.png": b"\x89PNG\x00tEXt mc-secretplugin \xff"}
        self.assertEqual(p.check_files(files, self.private, profile_only=True),
                         ["profile/logos/paper.png contains a private repository name"])

    def test_refuses_an_unexpected_file(self) -> None:
        for path in ("profile/notes.txt", "profile/assets/extra.svg", "profile/assets/badges/x.png",
                     "profile/assets/sub/activity.svg"):
            with self.subTest(path=path):
                files = self.clean() | {path: b"harmless"}
                self.assertEqual(p.check_files(files, self.private, profile_only=True),
                                 [f"{path}: a file the profile does not have"])

    def test_refuses_an_oversized_file(self) -> None:
        files = self.clean() | {"profile/assets/activity.svg": b"x" * (p.MAX_FILE_BYTES + 1)}
        self.assertEqual(p.check_files(files, self.private, profile_only=True),
                         [f"profile/assets/activity.svg: larger than {p.MAX_FILE_BYTES} bytes"])

    def test_refuses_links_and_special_files(self) -> None:
        files = self.clean() | {"profile/assets/hero.svg": None}
        self.assertEqual(p.check_files(files, self.private, profile_only=True),
                         ["profile/assets/hero.svg: not a regular file"])

    def test_a_leaking_file_name_is_withheld(self) -> None:
        files = self.clean() | {"profile/assets/mc-secretplugin.svg": b"<svg/>"}
        problems = p.check_files(files, self.private, profile_only=True)
        self.assertEqual(problems, ["a file name contains a private repository name",
                                    "a file whose name is withheld: a file the profile does not have"])
        self.assertNotIn("secretplugin", " ".join(problems))

    def test_tracked_files_are_checked_for_leaks_but_not_against_the_allowlist(self) -> None:
        files = {"scripts/tool.py": b"print('ok')", "docs/big.bin": b"x" * (p.MAX_FILE_BYTES + 1)}
        self.assertEqual(p.check_files(files, self.private, profile_only=False), [])
        files["tests/x.py"] = "# Very confidential anticheat thing".encode()
        self.assertEqual(p.check_files(files, self.private, profile_only=False),
                         ["tests/x.py contains a private repository description"])

    def test_check_repository_walks_profile_and_tracked_files(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "profile" / "assets").mkdir(parents=True)
            (root / "profile" / "README.md").write_text("clean", encoding="utf-8")
            (root / "notes.md").write_text("mentions mc-secretplugin", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
            (root / "profile" / "assets" / "stray.txt").write_text("untracked", encoding="utf-8")
            self.assertEqual(p.check_repository(root, self.private), [
                "profile/assets/stray.txt: a file the profile does not have",
                "notes.md contains a private repository name",
            ])

    def test_no_visible_private_repository_fails(self) -> None:
        api = FakeApi({"orgs/o/repos": [p.Response(200, [raw_repo("pub", private=False)])]})
        with self.assertRaises(p.StatsError):
            p.private_repos_of("o", api)


class ApiTests(unittest.TestCase):
    def test_participation_polls_only_pending_repositories_in_rounds(self) -> None:
        api = FakeApi({
            "repos/o/a/stats/participation": [p.Response(202, {}), p.Response(200, {"all": [2] * 52})],
            "repos/o/b/stats/participation": [p.Response(200, {"all": [1] * 52})],
        })
        sleeps: list[float] = []
        weekly = p.participation("o", ["a", "b"], api, sleeps.append)
        self.assertEqual(weekly, {"a": [2] * 52, "b": [1] * 52})
        self.assertEqual(sleeps, [2])  # one pause between the two rounds
        self.assertEqual(api.calls.count("repos/o/b/stats/participation"), 1)

    def test_participation_empty_repository(self) -> None:
        api = FakeApi({"repos/o/r/stats/participation": [p.Response(204, None)]})
        self.assertEqual(p.participation("o", ["r"], api, lambda _: None), {"r": [0] * 52})

    def test_participation_pads_short_series(self) -> None:
        api = FakeApi({"repos/o/r/stats/participation": [p.Response(200, {"all": [5, 6]})]})
        self.assertEqual(p.participation("o", ["r"], api, lambda _: None)["r"][-3:], [0, 5, 6])

    def test_participation_gives_up_without_a_final_pause(self) -> None:
        api = FakeApi({"repos/o/r/stats/participation": [p.Response(202, {})]})
        sleeps: list[float] = []
        with self.assertRaises(p.StatsError):
            p.participation("o", ["r"], api, sleeps.append)
        self.assertEqual(len(api.calls), p.STATS_RETRIES)
        self.assertEqual(len(sleeps), p.STATS_RETRIES - 1)
        self.assertLessEqual(sum(sleeps), 60)

    def test_paginate_follows_full_pages(self) -> None:
        api = FakeApi({"orgs/o/repos": [p.Response(200, [{}] * 100), p.Response(200, [{}] * 3)]})
        self.assertEqual(len(p.paginate("orgs/o/repos?type=all", api)), 103)
        self.assertIn("&per_page=100&page=2", api.calls[1])

    def test_paginate_rejects_non_list(self) -> None:
        api = FakeApi({"x": [p.Response(200, {"message": "nope"})]})
        with self.assertRaises(p.StatsError):
            p.paginate("x", api)

    def test_gh_api_error_does_not_echo_the_path(self) -> None:
        done = subprocess.CompletedProcess([], 1, stdout="HTTP/2.0 404 Not Found\nA: b\n\n{}", stderr="")
        with mock.patch.object(p.subprocess, "run", return_value=done):
            with self.assertRaises(p.StatsError) as ctx:
                p.gh_api("repos/o/mc-secretplugin/languages")
        self.assertIn("404", str(ctx.exception))
        self.assertNotIn("secretplugin", str(ctx.exception))

    def test_gh_api_parses_status_and_body(self) -> None:
        done = subprocess.CompletedProcess([], 0, stdout='HTTP/2.0 200 OK\r\nA: b\r\n\r\n{"Java": 1}', stderr="")
        with mock.patch.object(p.subprocess, "run", return_value=done):
            self.assertEqual(p.gh_api("p"), p.Response(200, {"Java": 1}))

    def test_gh_api_timeout(self) -> None:
        with mock.patch.object(p.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 60)):
            with self.assertRaises(p.StatsError):
                p.gh_api("p")

    def test_collect_wires_endpoints_together(self) -> None:
        api = FakeApi({
            "orgs/o/repos": [p.Response(200, [raw_repo("mc-a"), raw_repo("f", fork=True, private=False)])],
            "repos/o/mc-a/languages": [p.Response(200, {"Java": 10})],
            "repos/o/mc-a/stats/participation": [p.Response(200, {"all": [1] * 52})],
            "repos/o/f": [p.Response(200, {"name": "f", "parent": {"full_name": "upstream/f"}})],
        })
        api.routes["orgs/o/repos"][0].body.append(raw_repo("archive-x", archived=True))
        api.routes["orgs/o/repos"][0].body[0]["topics"] = ["paper", "redis"]
        snap = p.collect("o", api, lambda _: None)
        self.assertEqual(snap.languages, {"mc-a": {"Java": 10}})
        self.assertEqual(snap.upstreams, {"f": "upstream/f"})
        self.assertEqual(snap.repos[0].topics, ("paper", "redis"))
        # Forks carry upstream history and archived repositories may hold imported history.
        self.assertEqual(list(snap.weekly_commits), ["mc-a"])
        self.assertFalse(any("/stats/" in call for call in api.calls if "mc-a" not in call))
        # Metadata: read covers every endpoint used; nothing may need Pull requests or Contents.
        self.assertFalse(any("/pulls" in call or "/contents" in call or "/releases" in call for call in api.calls))


class ImageTests(unittest.TestCase):
    def test_every_generated_image_is_well_formed_and_animated_safely(self) -> None:
        files = p.render_profile(stats(), content())
        svgs = {name: text for name, text in files.items() if name.endswith(".svg")}
        self.assertEqual(sorted(svgs), ["assets/activity.svg", "assets/areas.svg", "assets/languages.svg",
                                        "assets/spacer.svg", "assets/swatch-0.svg", "assets/swatch-1.svg",
                                        "assets/swatch-2.svg"])
        for name, svg in svgs.items():
            with self.subTest(image=name):
                ET.fromstring(svg)
                self.assertNotIn("<script", svg)
                if "animation" in svg:
                    self.assertIn("prefers-reduced-motion: reduce", svg)
        self.assertIn("2026-06-15", svgs["assets/activity.svg"])

    def test_zero_activity_renders(self) -> None:
        s = p.resolve_date(p.compute(p.Snapshot([repo("mc-a")], {}, {"mc-a": [0] * 52}), ORG), None, TODAY)
        for name, text in p.render_profile(s, content()).items():
            if name.endswith(".svg"):
                ET.fromstring(text)

    def test_text_is_escaped(self) -> None:
        self.assertEqual(p.esc('<a & "b">'), "&lt;a &amp; &quot;b&quot;&gt;")
        self.assertEqual(p.txt("don't <b>"), "don't &lt;b&gt;")

    def test_compact_and_ticks(self) -> None:
        self.assertEqual(p.compact(1284), "1,284")
        self.assertEqual(p.compact(12900), "12.9K")
        self.assertEqual(p.compact(20000), "20K")
        self.assertEqual(p.nice_step(7), 2)
        self.assertEqual(p.nice_step(180), 50)


IMG = re.compile(r"<img\b[^>]*>")
TAG = re.compile(r"<(/?)(a|picture)\b[^>]*>")


def image_wrappers(readme: str) -> list[tuple[str, str]]:
    """(the innermost a/picture element around each <img>, that element's opening tag)."""
    found = []
    for match in IMG.finditer(readme):
        stack: list[str] = []
        for tag in TAG.finditer(readme[: match.start()]):
            if tag.group(1):
                stack.pop()
            else:
                stack.append(tag.group(0))
        found.append((stack[-1].split()[0].strip("<>") if stack else "", stack[-1] if stack else ""))
    return found


class ReadmeTests(unittest.TestCase):
    def readme(self) -> str:
        return p.render_profile(stats(), content())["README.md"]

    def test_sections_in_order_without_emoji(self) -> None:
        readme = self.readme()
        headers = re.findall(r"^(#{2,3}) (.+)$", readme, re.MULTILINE)
        self.assertEqual([text for level, text in headers if level == "##"], [
            "By the numbers", "Activity", "What we build", "Open-source forks", "What we work with",
            "How we work", "Security"])
        for _, text in headers:
            self.assertRegex(text, r"^[A-Za-z][A-Za-z -]*$")

    def test_numbers_are_real_text_with_the_snapshot_date(self) -> None:
        readme = self.readme()
        self.assertIn("A snapshot of our repositories, 2026-06-15.", readme)
        self.assertIn("<b>10</b><br><sub>REPOSITORIES</sub><br><sub>7 private · 3 public</sub>", readme)
        self.assertIn("<b>208</b><br><sub>COMMITS</sub>", readme)
        self.assertIn("<b>2</b><br><sub>OPEN-SOURCE FORKS</sub><br><sub>1 maintained</sub>", readme)

    def test_only_buttons_and_tech_badges_are_links_around_images(self) -> None:
        readme = self.readme()
        tech_urls = {tech.url for tech in p.tech_badges.all_tech()}
        buttons = 0
        for kind, tag in image_wrappers(readme):
            with self.subTest(tag=tag):
                self.assertIn(kind, ("a", "picture"))
                if kind == "a":
                    href = re.search(r'href="([^"]+)"', tag).group(1)
                    if href not in tech_urls:
                        buttons += 1
                        self.assertTrue(href.startswith(f"https://github.com/orgs/{ORG}/")
                                        or href.startswith(f"https://github.com/{ORG}/.github/"), href)
        self.assertEqual(buttons, 6)  # four under the header, two under Security
        for img in IMG.findall(readme):
            self.assertRegex(img, r'src="assets/[a-z0-9/-]+\.svg"')

    def test_private_repository_names_never_appear(self) -> None:
        files = p.render_profile(stats(), content())
        private = [r for r in snapshot().repos if r.private]
        self.assertEqual(p.find_leaks(files, private), [])
        self.assertNotIn("secret-fork", files["README.md"])

    def test_forks_table_lists_public_forks_with_links(self) -> None:
        readme = self.readme()
        section = readme.split("## Open-source forks")[1].split("## ")[0]
        self.assertIn(f'<a href="https://github.com/{ORG}/upstream-fork"><b>Upstream</b></a>', section)
        self.assertIn('<a href="https://github.com/someone/Upstream">someone/Upstream</a>', section)
        self.assertIn("<td>2026-06-12</td><td>maintained</td>", section)
        self.assertIn(f'<a href="https://github.com/{ORG}/old-fork"><b>old-fork</b></a></td><td>unknown</td>'
                      "<td>never</td><td>archived</td>", section)
        self.assertLess(section.index("Upstream"), section.index("old-fork"))

    def test_odd_upstream_names_are_not_linked(self) -> None:
        s = replace(stats(), forks=(p.Fork("x", 'evil"/<x>', False, ""),))
        readme = p.render_readme(s, content())
        self.assertIn("<td>unknown</td>", readme)
        self.assertNotIn("evil", readme)

    def test_tech_table_links_badges_to_official_sites(self) -> None:
        readme = self.readme()
        self.assertIn('<a href="https://papermc.io/software/paper"><img src="assets/badges/paper.svg" height="24" '
                      'alt="Paper"></a>', readme)
        self.assertIn("<sub><b>DATA STORES</b></sub>", readme)
        self.assertNotIn("Zabbix", readme)  # not used by any synthetic project

    def test_area_table_and_content_texts(self) -> None:
        readme = self.readme()
        c = content()
        self.assertIn(f'<tr><td><b>Minecraft plugins</b></td><td align="right">2</td>'
                      f'<td>{c["build"]["areas"]["Minecraft plugins"]}</td></tr>', readme)
        self.assertNotIn("<b>Bots</b>", readme)  # no project there
        for text in (c["tagline"], c["footer"], c["how_we_work"][0]["text"]):
            self.assertIn(p.txt(text), readme)

    def test_html_blocks_have_no_blank_lines(self) -> None:
        for block in re.findall(r"<(table|p)\b.*?</\1>", self.readme(), re.DOTALL):
            self.assertNotIn("\n\n", block)


class DeterminismTests(unittest.TestCase):
    def test_same_input_gives_identical_bytes(self) -> None:
        self.assertEqual(p.render_profile(stats(), content()), p.render_profile(stats(), content()))

    def make_profile(self, tmp: Path) -> Path:
        profile = tmp / "profile"
        (profile / "assets").mkdir(parents=True)
        (profile / "content.json").write_text(CONTENT_TEXT, encoding="utf-8")
        return profile

    def written(self, profile: Path) -> dict[str, bytes]:
        return {path.relative_to(profile).as_posix(): path.read_bytes()
                for path in sorted(profile.rglob("*")) if path.is_file()}

    def test_an_unchanged_rerun_on_a_later_day_rewrites_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile = self.make_profile(Path(tmp))
            p.generate(snapshot(), ORG, profile, "2026-06-15")
            first = self.written(profile)
            p.generate(snapshot(), ORG, profile, "2026-06-16")
            self.assertEqual(self.written(profile), first)
            self.assertIn(b'"date": "2026-06-15"', first["assets/stats.json"])

    def test_a_change_moves_the_date_and_removes_stale_swatches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile = self.make_profile(Path(tmp))
            p.generate(snapshot(), ORG, profile, "2026-06-15")
            self.assertTrue((profile / "assets" / "swatch-2.svg").exists())
            snap = snapshot()
            fewer = p.Snapshot(snap.repos, {"mc-alpha": {"Java": 600}}, snap.weekly_commits, snap.upstreams)
            p.generate(fewer, ORG, profile, "2026-06-16")
            self.assertFalse((profile / "assets" / "swatch-1.svg").exists())
            self.assertIn("A snapshot of our repositories, 2026-06-16.",
                          (profile / "README.md").read_text(encoding="utf-8"))

    def test_refuses_to_write_when_output_would_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile = self.make_profile(Path(tmp))
            data = json.loads(CONTENT_TEXT)
            data["intro"] = "We build mc-alpha."
            (profile / "content.json").write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(p.StatsError) as ctx:
                p.generate(snapshot(), ORG, profile, TODAY)
            self.assertNotIn("mc-alpha", str(ctx.exception))
            self.assertFalse((profile / "README.md").exists())

    def test_refuses_without_any_visible_private_repository(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile = self.make_profile(Path(tmp))
            public = p.Snapshot([repo("mc-a", private=False)], {}, {"mc-a": [0] * 52})
            with self.assertRaises(p.StatsError):
                p.generate(public, ORG, profile, TODAY)


class MainTests(unittest.TestCase):
    def test_unexpected_errors_print_only_the_type(self) -> None:
        err = io.StringIO()
        with mock.patch.object(p, "collect", side_effect=KeyError("mc-secretplugin")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(p.main(["--org", "o"]), 1)
        self.assertEqual(err.getvalue().strip(), "error: unexpected KeyError")

    def test_check_only_reports_problems_and_fails(self) -> None:
        err = io.StringIO()
        with mock.patch.object(p, "private_repos_of", return_value=[repo("mc-x")]), \
                mock.patch.object(p, "check_repository", return_value=["profile/x: a file the profile does not have"]), \
                contextlib.redirect_stderr(err):
            self.assertEqual(p.main(["--org", "o", "--check-only"]), 1)
        self.assertIn("refused: profile/x", err.getvalue())


if __name__ == "__main__":
    unittest.main()
