"""Unit tests for scripts/tech_badges.py and the committed badges. No network: nothing here calls shields.io."""

from __future__ import annotations

import re
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import tech_badges as t  # noqa: E402

SAMPLE = t.Tech("Example", "https://example.org/", "3178C6", logo="example")
# Synthetic stand-in for a shields.io badge, the same shape as the real ones.
SAMPLE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="60" height="20"><rect width="60" height="20" fill="#3178c6"/>'
    '<g fill="#000" text-anchor="middle"><image x="5" y="3" width="14" height="14" href="data:image/svg+xml;base64,AA=="/>'
    '<text x="350" y="140">Example</text></g></svg>'
)


class TechBadgeTests(unittest.TestCase):
    def test_every_colour_has_text_that_passes_wcag_aa(self) -> None:
        for tech in t.all_tech():
            with self.subTest(tech=tech.name):
                ink = t.badge_ink(tech)[0].lstrip("#")
                ink = "FFFFFF" if ink == "fff" else "000000"
                self.assertGreaterEqual(t.contrast(ink, tech.color), t.AA)

    def test_finish_badge_sets_our_text_colour(self) -> None:
        svg = t.finish_badge(SAMPLE, SAMPLE_SVG)
        self.assertIn('<g fill="#fff" text-anchor="middle"', svg)

    def test_finish_badge_refuses_unsafe_or_wrong_badges(self) -> None:
        bad = {
            "script": SAMPLE_SVG.replace("</svg>", "<script>alert(1)</script></svg>"),
            "event handler": SAMPLE_SVG.replace("<rect ", '<rect onload="x()" '),
            "no logo": re.sub(r"<image[^>]*/>", "", SAMPLE_SVG),
            "wrong colour": SAMPLE_SVG.replace("#3178c6", "#123456"),
            "not svg": "<html></html>",
        }
        for case, svg in bad.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                t.finish_badge(SAMPLE, svg)

    def test_detect_keeps_tech_order_and_drops_empty_categories(self) -> None:
        shown = t.detect({"Python", "Go"}, {"redis", "nodejs", "java", "unknown"})
        self.assertEqual([(c, [x.name for x in techs]) for c, techs in shown], [
            ("LANGUAGES", ["Java", "Python"]),
            ("WEB & APPLICATIONS", ["Node.js"]),
            ("DATA STORES", ["Redis"]),
        ])

    def test_topics_are_unique_and_valid_github_topics(self) -> None:
        topics = [topic for tech in t.all_tech() for topic in tech.topics]
        self.assertEqual(len(topics), len(set(topics)))
        for topic in topics:
            self.assertRegex(topic, r"^[a-z0-9][a-z0-9-]{0,49}$")

    def test_only_languages_are_detected_by_name(self) -> None:
        self.assertEqual(t.detect({"Paper", "Redis"}, set()), [])

    def test_committed_badges_are_exactly_the_listed_ones(self) -> None:
        committed = sorted(path.name for path in t.BADGES.glob("*.svg"))
        self.assertEqual(committed, sorted(t.badge_file(tech.name) for tech in t.all_tech()))

    def test_committed_badges_are_plain_svgs_in_their_colour(self) -> None:
        for tech in t.all_tech():
            with self.subTest(tech=tech.name):
                svg = (t.BADGES / t.badge_file(tech.name)).read_text(encoding="utf-8")
                ET.fromstring(svg)
                self.assertIsNone(re.search(r"<script|<foreignObject|\son\w+=", svg, re.IGNORECASE))
                self.assertIn(f'fill="#{tech.color.lower()}"', svg)
                self.assertIn(f'<g fill="{t.badge_ink(tech)[0]}" text-anchor="middle"', svg)

    def test_logo_files_are_exactly_the_used_ones(self) -> None:
        used = sorted(tech.file for tech in t.all_tech() if tech.file)
        self.assertEqual(sorted(path.name for path in t.LOGOS.iterdir()), used)


if __name__ == "__main__":
    unittest.main()
