#!/usr/bin/env python3
"""The technologies the profile can show, and their badges.

TECH lists every technology the "What we work with" table may show, by category, each badge linking to the
project's site. The daily profile job (scripts/profile.py) shows the ones our active repositories use: a language
when GitHub counts code in it, anything else when a repository carries its topic. A topic missing from TECH is
ignored, so free text from a repository never reaches the profile.

Running this script writes profile/assets/badges/*.svg (each technology's official name and logo on its
colour). They are drawn once with shields.io and committed, so the profile needs no outside service; rerun it after
adding a technology:

    python3 -I scripts/tech_badges.py

This is the only script here that uses the network, and it is run by hand, never in CI. The same badges, colours
and logo files are used on the StormSolutions organization profile.
"""

from __future__ import annotations

import base64
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGOS = ROOT / "profile" / "logos"
BADGES = ROOT / "profile" / "assets" / "badges"
TIMEOUT_S = 20
AA = 4.5  # WCAG 2.1 AA contrast for normal text


@dataclass(frozen=True)
class Tech:
    name: str
    url: str
    color: str  # RRGGBB
    logo: str = ""  # Simple Icons slug
    file: str = ""  # the project's own logo in profile/logos/
    topic: str = ""  # repository topic that marks a repository as using it; defaults to the slug of the name

    @property
    def topics(self) -> set[str]:
        return {self.topic or re.sub(r"[^a-z0-9]+", "-", self.name.lower()).strip("-")}


# Colours come from the projects themselves (checked 2026-12-17): Simple Icons' official hex for every `logo`
# badge; the logo file's colour for Carbon, nftables and Zabbix; the blue of the PaperMC logo for Paper, Folia and
# Velocity (their own logos are white); site colours for Purpur, PacketEvents, Reposilite, Calagopus and Restic,
# which publish no brand colour. Axum shows Tokio's logo, the project it belongs to; PacketEvents has no logo.
# Logo files: PaperMC/website (paper, folia, velocity), calagopus.com, reposilite.com, netfilter.org (nftables),
# RefineDev (carbon) and the projects' GitHub organization avatars (purpur, restic, zabbix).
TECH: dict[str, tuple[Tech, ...]] = {
    "LANGUAGES": (
        Tech("Java", "https://openjdk.org/", "000000", logo="openjdk"),
        Tech("TypeScript", "https://www.typescriptlang.org/", "3178C6", logo="typescript"),
        Tech("Rust", "https://www.rust-lang.org/", "000000", logo="rust"),
        Tech("Python", "https://www.python.org/", "3776AB", logo="python"),
    ),
    "MINECRAFT PLATFORM": (
        Tech("Purpur", "https://purpurmc.org/", "392955", file="purpur.png"),
        Tech("Folia", "https://papermc.io/software/folia", "428EDA", file="folia.svg"),
        Tech("Paper", "https://papermc.io/software/paper", "428EDA", file="paper.svg"),
        Tech("Carbon", "https://refinedev.xyz/", "F14F64", file="carbon.png"),
        Tech("Velocity", "https://papermc.io/software/velocity", "428EDA", file="velocity.svg"),
        Tech("PacketEvents", "https://github.com/retrooper/packetevents", "18181B"),
    ),
    "WEB & APPLICATIONS": (
        Tech("Node.js", "https://nodejs.org/", "5FA04E", logo="nodedotjs", topic="nodejs"),
        Tech("Fastify", "https://fastify.dev/", "000000", logo="fastify"),
        Tech("React", "https://react.dev/", "61DAFB", logo="react"),
        Tech("Angular", "https://angular.dev/", "0F0F11", logo="angular"),
        Tech("Vite", "https://vite.dev/", "9135FF", logo="vite"),
        Tech("Axum", "https://github.com/tokio-rs/axum", "000000", logo="tokio"),
        Tech("WebRTC", "https://webrtc.org/", "333333", logo="webrtc"),
        Tech("discord.js", "https://discord.js.org/", "5865F2", logo="discorddotjs"),
    ),
    "DATA STORES": (
        Tech("MySQL", "https://www.mysql.com/", "4479A1", logo="mysql"),
        Tech("MariaDB", "https://mariadb.org/", "003545", logo="mariadb"),
        Tech("Redis", "https://redis.io/", "FF4438", logo="redis"),
    ),
    "BUILD & CI/CD": (
        Tech("Gradle", "https://gradle.org/", "02303A", logo="gradle"),
        Tech("Docker", "https://www.docker.com/", "6172FF", logo="docker"),
        Tech("GitHub Actions", "https://github.com/features/actions", "2088FF", logo="githubactions"),
        Tech("Reposilite", "https://reposilite.com/", "553C9A", file="reposilite.png"),
    ),
    "INFRASTRUCTURE & OPERATIONS": (
        Tech("Ansible", "https://www.ansible.com/", "EE0000", logo="ansible"),
        Tech("Calagopus", "https://calagopus.com/", "228BE6", file="calagopus.svg"),
        Tech("Nginx", "https://nginx.org/", "009639", logo="nginx"),
        Tech("WireGuard", "https://www.wireguard.com/", "88171A", logo="wireguard"),
        Tech("nftables", "https://netfilter.org/projects/nftables/", "204A87", file="nftables.png"),
        Tech("Restic", "https://restic.net/", "202020", file="restic.png"),
        Tech("Zabbix", "https://www.zabbix.com/", "D40000", file="zabbix.png"),
        Tech("Cloudflare", "https://www.cloudflare.com/", "F38020", logo="cloudflare"),
        Tech("Let's Encrypt", "https://letsencrypt.org/", "003A70", logo="letsencrypt", topic="letsencrypt"),
        Tech("Debian", "https://www.debian.org/", "A81D33", logo="debian"),
    ),
}


def all_tech() -> list[Tech]:
    return [tech for row in TECH.values() for tech in row]


def contrast(a: str, b: str) -> float:
    """WCAG 2.1 contrast ratio of two RRGGBB colours."""

    def luminance(hex_colour: str) -> float:
        channels = []
        for i in (0, 2, 4):
            c = int(hex_colour[i:i + 2], 16) / 255
            channels.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
        r, g, b_ = channels
        return 0.2126 * r + 0.7152 * g + 0.0722 * b_

    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def badge_ink(tech: Tech) -> tuple[str, str]:
    """(SVG text colour, Simple Icons logo colour): white where it passes WCAG AA, else black.

    Black then always passes: every colour reaches at least 4.58:1 against white or black.
    """
    if contrast("FFFFFF", tech.color) >= AA:
        return "#fff", "white"
    return "#000", "black"


def badge_file(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + ".svg"


def badge_url(tech: Tech) -> str:
    label = urllib.parse.quote(tech.name.replace("-", "--").replace("_", "__"), safe="")
    params = {"style": "flat-square"}
    if tech.logo:
        params["logo"] = tech.logo
        params["logoColor"] = badge_ink(tech)[1]
    elif tech.file:
        data = base64.b64encode((LOGOS / tech.file).read_bytes()).decode("ascii")
        kind = "image/svg+xml" if tech.file.endswith(".svg") else "image/png"
        params["logo"] = f"data:{kind};base64,{data}"
    return f"https://img.shields.io/badge/{label}-{tech.color}?{urllib.parse.urlencode(params)}"


TEXT_GROUP = re.compile(r'<g fill="#[0-9a-f]{3,6}" text-anchor="middle"')


def finish_badge(tech: Tech, svg: str) -> str:
    """Checks a badge from shields.io and sets our text colour on it (shields.io picks its own)."""
    if not svg.startswith("<svg") or re.search(r"<script|<foreignObject|\son\w+=", svg, re.IGNORECASE):
        raise ValueError(f"badge for {tech.name}: not a plain SVG")
    ET.fromstring(svg)
    if (tech.logo or tech.file) and "<image" not in svg:
        raise ValueError(f"badge for {tech.name} came back without its logo")
    if len(TEXT_GROUP.findall(svg)) != 1:
        raise ValueError(f"badge for {tech.name}: unexpected SVG layout from shields.io")
    if f'fill="#{tech.color.lower()}"' not in svg:
        raise ValueError(f"badge for {tech.name} came back without #{tech.color}")
    return TEXT_GROUP.sub(f'<g fill="{badge_ink(tech)[0]}" text-anchor="middle"', svg)


def fetch_badge(tech: Tech) -> str:
    request = urllib.request.Request(badge_url(tech), headers={"User-Agent": "profile-badges"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # fixed https host, no user input
        return finish_badge(tech, response.read().decode("utf-8"))


LANGUAGES = "LANGUAGES"  # the category whose entries GitHub's language statistics can also detect


def detect(languages: set[str], topics: set[str]) -> list[tuple[str, list[Tech]]]:
    """The categories and technologies to show, in TECH order; empty categories are dropped."""
    shown = []
    for category, techs in TECH.items():
        used = [t for t in techs if t.topics & topics or (category == LANGUAGES and t.name in languages)]
        if used:
            shown.append((category, used))
    return shown


def badge_svg(tech: Tech) -> str:
    """The committed badge of a technology."""
    return (BADGES / badge_file(tech.name)).read_text(encoding="utf-8")


def main() -> None:
    BADGES.mkdir(parents=True, exist_ok=True)
    wanted = {badge_file(t.name) for t in all_tech()}
    for tech in all_tech():
        (BADGES / badge_file(tech.name)).write_text(fetch_badge(tech), encoding="utf-8")
    for stale in BADGES.glob("*.svg"):
        if stale.name not in wanted:
            stale.unlink()
    print(f"wrote {len(wanted)} badges")


if __name__ == "__main__":
    main()
