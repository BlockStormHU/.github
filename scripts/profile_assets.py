#!/usr/bin/env python3
"""Builds the static, animated assets of the public profile.

Writes profile/assets/hero.svg (the banner with a light sweep, a soft glow
and drifting blocks) and profile/assets/buttons/*.svg (the link buttons).
They never change on their own, so they are committed; rerun this script
after changing the banner or a button:

    python3 -I scripts/profile_assets.py

Animations are CSS inside the SVG (GitHub shows SVG images without scripts),
and every animation stops for viewers who ask for reduced motion.
"""

from __future__ import annotations

import base64
import html
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "profile" / "assets"
BANNER = ASSETS / "banner.jpg"
FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"

SURFACE = "#142628"
BORDER = "#24403f"
INK = "#eef4f4"
ACCENT = "#3ad0dc"

REDUCED_MOTION = "@media (prefers-reduced-motion: reduce) { * { animation: none !important; } }"

# (x, size, duration s, delay s): blocks drifting up across the banner.
BLOCKS: tuple[tuple[int, int, float, float], ...] = (
    (120, 14, 11.0, 0.0), (300, 10, 13.0, 3.5), (470, 18, 12.0, 6.0), (1190, 12, 10.5, 1.5),
    (1350, 16, 12.5, 4.5), (1520, 10, 11.5, 7.5), (560, 8, 14.0, 9.0), (1110, 9, 13.5, 11.0),
)


def hero_svg(banner_jpeg: bytes) -> str:
    width, height = 1680, 336
    data = base64.b64encode(banner_jpeg).decode("ascii")
    blocks = "".join(
        f'<rect class="block" x="{x}" y="{height - 30}" width="{size}" height="{size}" rx="2" '
        f'style="animation-duration:{duration}s;animation-delay:{delay}s"/>'
        for x, size, duration, delay in BLOCKS
    )
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="t">
<title id="t">BlockStorm</title>
<defs>
  <clipPath id="frame"><rect width="{width}" height="{height}" rx="14"/></clipPath>
  <radialGradient id="glow" cx="50%" cy="52%" r="34%">
    <stop offset="0" stop-color="{ACCENT}" stop-opacity="0.55"/>
    <stop offset="1" stop-color="{ACCENT}" stop-opacity="0"/>
  </radialGradient>
  <linearGradient id="sweep" x1="0" x2="1" y1="0" y2="0">
    <stop offset="0" stop-color="#ffffff" stop-opacity="0"/>
    <stop offset="0.5" stop-color="#ffffff" stop-opacity="0.22"/>
    <stop offset="1" stop-color="#ffffff" stop-opacity="0"/>
  </linearGradient>
</defs>
<style>
  .glow {{ opacity: 0.18; animation: pulse 5s ease-in-out infinite alternate; mix-blend-mode: screen; }}
  .sweep {{ opacity: 0; animation: sweep 8s ease-in-out 1s infinite; mix-blend-mode: screen; }}
  .block {{ fill: {ACCENT}; opacity: 0; animation-name: drift; animation-timing-function: linear;
            animation-iteration-count: infinite; animation-fill-mode: both; }}
  @keyframes pulse {{ from {{ opacity: 0.10; }} to {{ opacity: 0.30; }} }}
  @keyframes sweep {{
    0% {{ opacity: 1; transform: translateX(-700px) skewX(-18deg); }}
    35% {{ opacity: 1; transform: translateX({width + 200}px) skewX(-18deg); }}
    36%, 100% {{ opacity: 0; transform: translateX({width + 200}px) skewX(-18deg); }}
  }}
  @keyframes drift {{
    0% {{ opacity: 0; transform: translateY(0) rotate(0deg); }}
    20% {{ opacity: 0.30; }}
    80% {{ opacity: 0.12; }}
    100% {{ opacity: 0; transform: translateY(-{height - 40}px) rotate(90deg); }}
  }}
  .block {{ transform-box: fill-box; transform-origin: center; }}
  {REDUCED_MOTION}
</style>
<g clip-path="url(#frame)">
  <image href="data:image/jpeg;base64,{data}" width="{width}" height="{height}"/>
  <rect class="glow" width="{width}" height="{height}" fill="url(#glow)"/>
  {blocks}
  <rect class="sweep" x="0" y="-40" width="420" height="{height + 80}" fill="url(#sweep)"/>
</g>
</svg>
'''


@dataclass(frozen=True)
class Button:
    name: str
    label: str
    icon: str  # SVG path data in a 16x16 box, drawn as a 1.6px stroke


# Simple line icons drawn for this profile (16x16 grid).
ICON_FORK = "M5 3.5a1.5 1.5 0 1 0 0 .01M11 3.5a1.5 1.5 0 1 0 0 .01M8 12.5a1.5 1.5 0 1 0 0 .01M5 5v1.5a2 2 0 0 0 2 2h2a2 2 0 0 0 2-2V5M8 8.5V11"
ICON_REPOS = "M3 2.5h8.5a1 1 0 0 1 1 1v10H4.5a1.5 1.5 0 0 1-1.5-1.5zM3 12a1.5 1.5 0 0 1 1.5-1.5h8M6 5.5h4"
ICON_SHIELD = "M8 1.5l5.5 2v4c0 3.3-2.3 5.8-5.5 7-3.2-1.2-5.5-3.7-5.5-7v-4zM5.8 8l1.6 1.6L10.5 6.5"
ICON_REPORT = "M3.5 14.5V2M3.5 2.5h8l-1.8 3 1.8 3h-8"

BUTTONS: tuple[Button, ...] = (
    Button("forks", "Open-source forks", ICON_FORK),
    Button("repositories", "Public repositories", ICON_REPOS),
    Button("security", "Security policy", ICON_SHIELD),
    Button("report", "Report a vulnerability", ICON_REPORT),
)


def text_width(label: str, size: float = 14) -> float:
    """Approximate rendered width of a semibold system-font label."""
    narrow = set("iljtfrI.,:;' ")
    wide = set("mwMWOQGD")
    units = sum(0.32 if c in narrow else 0.85 if c in wide else 0.6 for c in label)
    return units * size


def button_svg(button: Button, delay: float) -> str:
    height, pad, icon = 40, 18, 16
    width = round(pad + icon + 10 + text_width(button.label) + pad)
    label = html.escape(button.label)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{label}">
<title>{label}</title>
<style>
  .ring {{ animation: ring 4s ease-in-out {delay}s infinite; }}
  @keyframes ring {{ 0%, 70%, 100% {{ stroke: {BORDER}; }} 35% {{ stroke: {ACCENT}; }} }}
  {REDUCED_MOTION}
</style>
<rect class="ring" x="1" y="1" width="{width - 2}" height="{height - 2}" rx="{(height - 2) / 2}" fill="{SURFACE}" stroke="{BORDER}" stroke-width="1.5"/>
<path d="{button.icon}" transform="translate({pad},{(height - icon) / 2})" fill="none" stroke="{ACCENT}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
<text x="{pad + icon + 10}" y="{height / 2 + 5}" font-family="{FONT}" font-size="14" font-weight="600" fill="{INK}">{label}</text>
</svg>
'''


def build() -> dict[Path, str]:
    files = {ASSETS / "hero.svg": hero_svg(BANNER.read_bytes())}
    for index, button in enumerate(BUTTONS):
        files[ASSETS / "buttons" / f"{button.name}.svg"] = button_svg(button, delay=index * 0.6)
    return files


def main() -> None:
    for path, content in build().items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
