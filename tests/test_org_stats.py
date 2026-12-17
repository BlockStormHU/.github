"""Unit tests for scripts/org_stats.py. Synthetic data only; no network."""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import org_stats as s  # noqa: E402

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)


def repo(name: str, *, private: bool = True, fork: bool = False, archived: bool = False,
         description: str = "", language: str = "Java", pushed_days_ago: int | None = 3,
         topics: tuple[str, ...] = ()) -> s.Repo:
    pushed = NOW - timedelta(days=pushed_days_ago) if pushed_days_ago is not None else None
    return s.Repo(name, description, private, fork, archived, language, pushed, topics)


def raw_repo(name: str, **overrides: object) -> dict:
    raw = {"name": name, "description": None, "private": True, "fork": False, "archived": False,
           "language": "Java", "pushed_at": "2026-06-10T00:00:00Z",
           "html_url": f"https://github.com/example-org/{name}"}
    raw.update(overrides)
    return raw


class FakeApi:
    """Answers API paths from a dict of path prefix -> list of responses."""

    def __init__(self, routes: dict[str, list[s.Response]]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, path: str) -> s.Response:
        self.calls.append(path)
        for prefix, responses in self.routes.items():
            if path.startswith(prefix):
                return responses.pop(0) if len(responses) > 1 else responses[0]
        raise AssertionError(f"unexpected path {path}")


class ComputeTests(unittest.TestCase):
    def snapshot(self) -> s.Snapshot:
        repos = [
            repo("mc-alpha", description="A synthetic gameplay plugin"),
            repo("mc-beta", pushed_days_ago=90),
            repo("web-gamma", language="TypeScript"),
            repo("loose-tool"),
            repo("archive-old", archived=True, pushed_days_ago=400),
            repo("upstream-fork", private=False, fork=True),
            repo("old-fork", private=False, fork=True, archived=True, pushed_days_ago=None),
            repo(".github", private=False, language=""),
            repo(".github-members", language=""),
        ]
        weekly = {name: [1] * 52 for name in ("mc-alpha", "mc-beta", "web-gamma", "loose-tool")}
        languages = {"mc-alpha": {"Java": 600}, "web-gamma": {"TypeScript": 300, "Go": 100}}
        return s.Snapshot(repos, languages, weekly)

    def test_counts(self) -> None:
        stats = s.compute(self.snapshot(), NOW)
        self.assertEqual(stats.total_repos, 9)
        self.assertEqual((stats.private_repos, stats.public_repos), (6, 3))
        self.assertEqual(stats.active_projects, 4)  # forks, archived and profile repositories excluded
        self.assertEqual(stats.archived_repos, 2)
        self.assertEqual((stats.forks, stats.active_forks), (2, 1))
        self.assertEqual(stats.committed_4w, 4)
        self.assertEqual(stats.commits_12m, 4 * 52)

    def test_projects_with_recent_commits(self) -> None:
        snapshot = self.snapshot()
        weekly = dict(snapshot.weekly_commits, **{"mc-beta": [3] * 48 + [0] * 4})
        stats = s.compute(s.Snapshot(snapshot.repos, snapshot.languages, weekly), NOW)
        self.assertEqual(stats.committed_4w, 3)

    def test_areas_follow_prefixes_in_display_order(self) -> None:
        stats = s.compute(self.snapshot(), NOW)
        self.assertEqual(stats.areas, [("Minecraft plugins", 2), ("Web apps", 1), ("Other", 1)])

    def test_generic_area_labels(self) -> None:
        snapshot = s.Snapshot([repo("calagopus-x"), repo("dc-y")], {}, {"calagopus-x": [0] * 52, "dc-y": [0] * 52})
        self.assertEqual(s.compute(snapshot, NOW).areas, [("Extensions", 1), ("Bots", 1)])

    def test_tech_comes_from_languages_and_topics_of_active_projects_only(self) -> None:
        repos = [
            repo("mc-a", topics=("paper", "redis", "made-up-topic")),
            repo("web-b", topics=("react",)),
            repo("archive-c", archived=True, topics=("ansible",)),
            repo("some-fork", fork=True, private=False, topics=("zabbix",)),
        ]
        languages = {"mc-a": {"Java": 10, "Go": 5}, "web-b": {"TypeScript": 0}}
        stats = s.compute(s.Snapshot(repos, languages, {}), NOW)
        shown = {category: [t.name for t in techs] for category, techs in stats.tech}
        self.assertEqual(shown, {
            "LANGUAGES": ["Java"],  # Go has no badge; TypeScript has no code
            "MINECRAFT PLATFORM": ["Paper"],
            "WEB & APPLICATIONS": ["React"],
            "DATA STORES": ["Redis"],
        })

    def test_language_without_a_slot_folds_into_other(self) -> None:
        stats = s.compute(self.snapshot(), NOW)
        self.assertEqual([name for name, _ in stats.languages], ["Java", "TypeScript", "Other"])
        self.assertAlmostEqual(sum(share for _, share in stats.languages), 100.0)
        self.assertEqual(stats.language_count, 3)

    def test_language_shares_cap_and_empty(self) -> None:
        totals = {name: 100 - i for i, name in enumerate(s.LANGUAGE_SLOTS)}
        shares = s.language_shares(totals)
        self.assertEqual(len(shares), s.MAX_LANGUAGE_SEGMENTS + 1)
        self.assertEqual(shares[-1][0], "Other")
        self.assertEqual(s.language_shares({}), [])


class LeakGuardTests(unittest.TestCase):
    private = [repo("mc-secretplugin", description="Very confidential anticheat thing")]

    def test_finds_name_case_insensitively_without_echoing_it(self) -> None:
        findings = s.find_leaks({"card.svg": "<text>MC-SecretPlugin</text>"}, self.private)
        self.assertEqual(findings, ["card.svg contains a private repository name"])
        self.assertNotIn("secretplugin", " ".join(findings).lower())

    def test_finds_description(self) -> None:
        findings = s.find_leaks({"README.md": "we ship a very CONFIDENTIAL anticheat thing"}, self.private)
        self.assertEqual(findings, ["README.md contains a private repository description"])

    def test_clean_output_passes(self) -> None:
        self.assertEqual(s.find_leaks({"a.svg": "Minecraft plugins 2"}, self.private), [])

    def test_names_match_only_as_whole_tokens(self) -> None:
        private = [repo("stats")]
        self.assertEqual(s.find_leaks({"a.svg": "statistics and stats-card and .stats"}, private), [])
        self.assertEqual(s.find_leaks({"a.md": "see (stats) for details"}, private),
                         ["a.md contains a private repository name"])
        self.assertEqual(s.find_leaks({"a.md": "github.com/example-org/stats/issues"}, private),
                         ["a.md contains a private repository name"])

    def test_short_descriptions_are_not_needles(self) -> None:
        private = [repo("mc-x1y2z3", description="Plugin")]
        self.assertEqual(s.find_leaks({"a.svg": "Minecraft plugin"}, private), [])

    def test_rendered_cards_never_contain_repository_names(self) -> None:
        snapshot = ComputeTests().snapshot()
        cards = s.render_all(s.compute(snapshot, NOW))
        self.assertEqual(s.find_leaks(cards, [r for r in snapshot.repos if r.private]), [])

    def test_generator_itself_names_no_private_repository(self) -> None:
        source = (Path(s.__file__)).read_text(encoding="utf-8")
        self.assertEqual(s.find_leaks({"generator": source}, self.private), [])


class ApiTests(unittest.TestCase):
    def test_participation_polls_only_pending_repositories_in_rounds(self) -> None:
        api = FakeApi({
            "repos/o/a/stats/participation": [s.Response(202, {}), s.Response(200, {"all": [2] * 52})],
            "repos/o/b/stats/participation": [s.Response(200, {"all": [1] * 52})],
        })
        sleeps: list[float] = []
        weekly = s.participation("o", ["a", "b"], api, sleeps.append)
        self.assertEqual(weekly, {"a": [2] * 52, "b": [1] * 52})
        self.assertEqual(sleeps, [2])  # one pause between the two rounds
        self.assertEqual(api.calls.count("repos/o/b/stats/participation"), 1)

    def test_participation_empty_repository(self) -> None:
        api = FakeApi({"repos/o/r/stats/participation": [s.Response(204, None)]})
        self.assertEqual(s.participation("o", ["r"], api, lambda _: None), {"r": [0] * 52})

    def test_participation_pads_short_series(self) -> None:
        api = FakeApi({"repos/o/r/stats/participation": [s.Response(200, {"all": [5, 6]})]})
        self.assertEqual(s.participation("o", ["r"], api, lambda _: None)["r"][-3:], [0, 5, 6])

    def test_participation_gives_up_without_a_final_pause(self) -> None:
        api = FakeApi({"repos/o/r/stats/participation": [s.Response(202, {})]})
        sleeps: list[float] = []
        with self.assertRaises(s.StatsError):
            s.participation("o", ["r"], api, sleeps.append)
        self.assertEqual(len(api.calls), s.STATS_RETRIES)
        self.assertEqual(len(sleeps), s.STATS_RETRIES - 1)
        self.assertLessEqual(sum(sleeps), 60)

    def test_paginate_follows_full_pages(self) -> None:
        api = FakeApi({"orgs/o/repos": [s.Response(200, [{}] * 100), s.Response(200, [{}] * 3)]})
        self.assertEqual(len(s.paginate("orgs/o/repos?type=all", api)), 103)
        self.assertIn("&per_page=100&page=2", api.calls[1])

    def test_paginate_rejects_non_list(self) -> None:
        api = FakeApi({"x": [s.Response(200, {"message": "nope"})]})
        with self.assertRaises(s.StatsError):
            s.paginate("x", api)

    def test_gh_api_error_does_not_echo_the_path(self) -> None:
        done = subprocess.CompletedProcess([], 1, stdout="HTTP/2.0 404 Not Found\nA: b\n\n{}", stderr="")
        with mock.patch.object(s.subprocess, "run", return_value=done):
            with self.assertRaises(s.StatsError) as ctx:
                s.gh_api("repos/o/mc-secretplugin/languages")
        self.assertIn("404", str(ctx.exception))
        self.assertNotIn("secretplugin", str(ctx.exception))

    def test_gh_api_parses_status_and_body(self) -> None:
        done = subprocess.CompletedProcess([], 0, stdout='HTTP/2.0 200 OK\r\nA: b\r\n\r\n{"Java": 1}', stderr="")
        with mock.patch.object(s.subprocess, "run", return_value=done):
            self.assertEqual(s.gh_api("p"), s.Response(200, {"Java": 1}))

    def test_gh_api_timeout(self) -> None:
        with mock.patch.object(s.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 60)):
            with self.assertRaises(s.StatsError):
                s.gh_api("p")

    def test_collect_wires_endpoints_together(self) -> None:
        api = FakeApi({
            "orgs/o/repos": [s.Response(200, [raw_repo("mc-a"), raw_repo("f", fork=True, private=False)])],
            "repos/o/mc-a/languages": [s.Response(200, {"Java": 10})],
            "repos/o/mc-a/stats/participation": [s.Response(200, {"all": [1] * 52})],
            "repos/o/f": [s.Response(200, {"name": "f", "parent": {"full_name": "upstream/f"}})],
        })
        api.routes["orgs/o/repos"][0].body.append(raw_repo("archive-x", archived=True))
        api.routes["orgs/o/repos"][0].body[0]["topics"] = ["paper", "redis"]
        snapshot = s.collect("o", NOW, api, lambda _: None)
        self.assertEqual(snapshot.languages, {"mc-a": {"Java": 10}})
        self.assertEqual(snapshot.upstreams, {"f": "upstream/f"})
        self.assertEqual(snapshot.repos[0].topics, ("paper", "redis"))
        # Forks carry upstream history and archived repositories may hold imported history.
        self.assertEqual(list(snapshot.weekly_commits), ["mc-a"])
        self.assertFalse(any("/stats/" in call for call in api.calls if "mc-a" not in call))
        # Metadata: read covers every endpoint used; nothing may need Pull requests or Contents.
        self.assertFalse(any("/pulls" in call or "/contents" in call or "/releases" in call for call in api.calls))


class RenderTests(unittest.TestCase):
    def test_every_card_is_well_formed_svg(self) -> None:
        cards = s.render_all(s.compute(ComputeTests().snapshot(), NOW))
        self.assertEqual(sorted(cards), sorted(f"{name}.svg" for name in s.RENDERERS))
        for name, svg in cards.items():
            with self.subTest(card=name):
                root = ET.fromstring(svg)
                self.assertTrue(root.tag.endswith("svg"))
                self.assertNotIn("<script", svg)
                if name in ("highlights.svg", "activity.svg"):
                    self.assertIn("Updated 2026-06-15", svg)

    def test_forks_card_lists_public_forks_maintained_first(self) -> None:
        snapshot = ComputeTests().snapshot()
        snapshot = s.Snapshot(snapshot.repos, snapshot.languages, snapshot.weekly_commits,
                              {"upstream-fork": "someone/Upstream", "old-fork": ""})
        stats = s.compute(snapshot, NOW)
        self.assertEqual([f.label for f in stats.forks_list], ["Upstream", "old-fork"])
        svg = s.render_forks(stats, s.THEME)
        self.assertLess(svg.index("Upstream"), svg.index("old-fork"))
        self.assertIn("someone/Upstream", svg)
        self.assertIn("archived", svg)
        self.assertIn("3 days ago", svg)

    def test_private_forks_stay_off_the_forks_card(self) -> None:
        snapshot = s.Snapshot([repo("mc-a"), repo("secret-fork", fork=True)], {}, {"mc-a": [0] * 52})
        stats = s.compute(snapshot, NOW)
        self.assertEqual(stats.forks_list, [])
        self.assertNotIn("secret-fork", s.render_forks(stats, s.THEME))

    def test_long_upstream_names_are_shortened(self) -> None:
        self.assertEqual(s.shorten("short/name", 42), "short/name")
        long_name = "a-very-long-community-organization/some-long-plugin-name"
        self.assertEqual(len(s.shorten(long_name, 42)), 42)
        self.assertTrue(s.shorten(long_name, 42).endswith("…"))

    def test_ago(self) -> None:
        self.assertEqual(s.ago(None, NOW), "never")
        self.assertEqual(s.ago(NOW - timedelta(hours=3), NOW), "today")
        self.assertEqual(s.ago(NOW - timedelta(days=1), NOW), "1 day ago")
        self.assertEqual(s.ago(NOW - timedelta(days=20), NOW), "2 weeks ago")
        self.assertEqual(s.ago(NOW - timedelta(days=95), NOW), "3 months ago")
        self.assertEqual(s.ago(NOW - timedelta(days=800), NOW), "2 years ago")

    def test_zero_activity_renders(self) -> None:
        snapshot = s.Snapshot([repo("mc-a")], {}, {"mc-a": [0] * 52})
        for svg in s.render_all(s.compute(snapshot, NOW)).values():
            ET.fromstring(svg)

    def test_tech_card_embeds_each_badge_once_and_wraps_long_rows(self) -> None:
        topics = tuple(topic for tech in s.tech_badges.all_tech() for topic in tech.topics)
        snapshot = s.Snapshot([repo("mc-a", topics=topics)], {"mc-a": {"Java": 1}}, {"mc-a": [0] * 52})
        stats = s.compute(snapshot, NOW)
        svg = s.render_tech(stats, s.THEME)
        root = ET.fromstring(svg)
        images = root.findall(".//{http://www.w3.org/2000/svg}image")
        self.assertEqual(len(images), len(s.tech_badges.all_tech()))
        self.assertTrue(all(image.get("href", "").startswith("data:image/svg+xml;base64,") for image in images))
        for image in images:
            self.assertLessEqual(float(image.get("x")) + float(image.get("width")), 816)
        # The longest row (infrastructure) needs a second line.
        self.assertGreater(len({image.get("y") for image in images}), len(stats.tech))
        self.assertIn("Let&#x27;s Encrypt", svg)
        self.assertIn("prefers-reduced-motion: reduce", svg)

    def test_tech_card_without_topics_shows_languages_or_a_note(self) -> None:
        stats = s.compute(s.Snapshot([repo("mc-a")], {}, {"mc-a": [0] * 52}), NOW)
        self.assertIn("Nothing detected yet.", s.render_tech(stats, s.THEME))
        stats = s.compute(s.Snapshot([repo("mc-a")], {"mc-a": {"Rust": 3}}, {"mc-a": [0] * 52}), NOW)
        self.assertIn("Rust", s.render_tech(stats, s.THEME))

    def test_text_is_escaped(self) -> None:
        self.assertEqual(s.esc('<a & "b">'), "&lt;a &amp; &quot;b&quot;&gt;")

    def test_compact_and_ticks(self) -> None:
        self.assertEqual(s.compact(1284), "1,284")
        self.assertEqual(s.compact(12900), "12.9K")
        self.assertEqual(s.compact(20000), "20K")
        self.assertEqual(s.nice_step(7), 2)
        self.assertEqual(s.nice_step(180), 50)


class MainTests(unittest.TestCase):
    def test_unexpected_errors_print_only_the_type(self) -> None:
        err = io.StringIO()
        with mock.patch.object(s, "run_public", side_effect=KeyError("mc-secretplugin")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(s.main(["--org", "o", "--out", "x"]), 1)
        self.assertEqual(err.getvalue().strip(), "error: unexpected KeyError")

    def test_refuses_to_write_when_output_would_leak(self) -> None:
        snapshot = s.Snapshot([repo("mc-a"), repo("mc-hidden")], {}, {"mc-a": [0] * 52, "mc-hidden": [0] * 52})
        with mock.patch.object(s, "collect", return_value=snapshot), \
                mock.patch.object(Path, "read_bytes", return_value=b"mentions mc-hidden \x89PNG"), \
                mock.patch.object(Path, "read_text", return_value="generator source"), \
                mock.patch.object(Path, "write_text") as write:
            with self.assertRaises(s.StatsError):
                s.run_public("o", Path("out"), [Path("README.md")], NOW)
            write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
