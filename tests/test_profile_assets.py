"""Unit tests for scripts/profile_assets.py and the chart animations."""

from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import profile_assets as a  # noqa: E402
from test_profile import p  # noqa: E402  scripts/profile.py, loaded by path

TINY_JPEG = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffd9")  # synthetic, not a real banner


class AssetTests(unittest.TestCase):
    def test_hero_embeds_the_banner_and_respects_reduced_motion(self) -> None:
        svg = a.hero_svg(TINY_JPEG)
        ET.fromstring(svg)
        self.assertIn("data:image/jpeg;base64,", svg)
        self.assertIn("prefers-reduced-motion: reduce", svg)
        self.assertNotIn("<script", svg)

    def test_buttons_are_well_formed_and_fit_their_labels(self) -> None:
        for index, button in enumerate(a.BUTTONS):
            with self.subTest(button=button.name):
                svg = a.button_svg(button, delay=index * 0.6)
                root = ET.fromstring(svg)
                self.assertIn(button.label, svg)
                self.assertIn("prefers-reduced-motion: reduce", svg)
                self.assertNotIn("<script", svg)
                self.assertGreater(int(root.get("width")), a.text_width(button.label) + 40)

    def test_build_writes_hero_and_every_button(self) -> None:
        names = sorted(path.name for path in a.build())
        self.assertEqual(names, sorted(["hero.svg"] + [f"{b.name}.svg" for b in a.BUTTONS]))

    def test_committed_assets_match_the_script(self) -> None:
        for path, content in a.build().items():
            with self.subTest(asset=path.name):
                self.assertEqual(path.read_text(encoding="utf-8"), content,
                                 "rerun scripts/profile_assets.py and commit the result")


class ChartAnimationTests(unittest.TestCase):
    def test_charts_animate_and_stop_for_reduced_motion(self) -> None:
        self.assertIn("prefers-reduced-motion: reduce", p.ANIMATION_STYLE)
        self.assertEqual(p.delay(0.256), ' style="animation-delay:0.26s"')


if __name__ == "__main__":
    unittest.main()
