#!/usr/bin/env python3
"""Generate minimalist dark and light SVG profile cards from GitHub GraphQL stats.

Uses only the Python 3 standard library. Authenticates with GITHUB_TOKEN / GH_TOKEN
when available (e.g. inside GitHub Actions) and falls back to `gh api graphql` locally.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import html
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request


SANS_FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO_FONT = "ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, monospace"

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0D1117",
        "surface": "#161B22",
        "border": "#30363D",
        "divider": "#21262D",
        "text_primary": "#F0F6FC",
        "text_secondary": "#8B949E",
        "text_muted": "#6E7681",
        "accent": "#58A6FF",
        "green": "#3FB950",
        "ring_track": "#21262D",
        "other_lang": "#484F58",
        "dot_opacity": "0.16",
    },
    "light": {
        "bg": "#FFFFFF",
        "surface": "#F6F8FA",
        "border": "#D0D7DE",
        "divider": "#EAEEF2",
        "text_primary": "#1F2328",
        "text_secondary": "#59636E",
        "text_muted": "#656D76",
        "accent": "#0969DA",
        "green": "#1A7F37",
        "ring_track": "#EAEEF2",
        "other_lang": "#8C959F",
        "dot_opacity": "0.24",
    },
}

USER_REPOS_QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    name
    login
    createdAt
    followers {
      totalCount
    }
    contributionsCollection {
      contributionYears
    }
    repositories(
      first: 100
      after: $cursor
      ownerAffiliations: OWNER
      privacy: PUBLIC
      isFork: false
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        name
        stargazerCount
        forkCount
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
  }
}
"""


@dataclass
class LanguageStat:
    name: str
    bytes_count: int
    percentage: float
    color: str


@dataclass
class ProfileStats:
    login: str
    display_name: str
    created_date: date
    followers: int
    public_repos: int
    total_stars: int
    total_commits: int
    total_prs: int
    total_contributions: int
    current_streak: int
    current_start: date | None
    current_end: date | None
    longest_streak: int
    longest_start: date | None
    longest_end: date | None
    last_active_date: date | None
    languages: list[LanguageStat]


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def fmt_num(value: int) -> str:
    return f"{value:,}"


def fmt_date(d: date) -> str:
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def fmt_range(start: date | None, end: date | None) -> str:
    if start is None or end is None:
        return "No activity"
    if start == end:
        return fmt_date(start)
    if start.year == end.year:
        return f"{start.strftime('%b')} {start.day} \u2013 {end.strftime('%b')} {end.day}, {end.year}"
    return f"{fmt_date(start)} \u2013 {fmt_date(end)}"


def graphql_query(query: str, variables: dict[str, object]) -> dict[str, object]:
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

    if token:
        req = urllib.request.Request(
            "https://api.github.com/graphql",
            data=payload,
            headers={
                "Authorization": f"bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "No0ffence-profile-cards",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"GitHub GraphQL HTTP {exc.code}: {body}") from exc
    else:
        proc = subprocess.run(
            ["gh", "api", "graphql", "--input", "-"],
            input=payload,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"`gh api graphql` failed ({proc.returncode}): {stderr}")
        data = json.loads(proc.stdout.decode("utf-8"))

    if "errors" in data and data["errors"]:
        raise RuntimeError(f"GitHub GraphQL errors: {json.dumps(data['errors'])}")
    if not data.get("data") or not data["data"].get("user"):
        raise RuntimeError("GitHub GraphQL response missing data.user")
    return data["data"]["user"]


def fetch_profile_stats(username: str) -> ProfileStats:
    cursor: str | None = None
    user_meta: dict[str, object] | None = None
    repos: list[dict[str, object]] = []

    while True:
        user_data = graphql_query(USER_REPOS_QUERY, {"login": username, "cursor": cursor})
        if user_meta is None:
            user_meta = user_data
        repo_conn = user_data["repositories"]
        repos.extend(repo_conn["nodes"])
        page_info = repo_conn["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        cursor = page_info["endCursor"]

    assert user_meta is not None
    login = str(user_meta["login"])
    display_name = str(user_meta.get("name") or login)
    created_date = datetime.fromisoformat(
        str(user_meta["createdAt"]).replace("Z", "+00:00")
    ).date()
    followers = int(user_meta["followers"]["totalCount"])
    years = sorted(set(int(y) for y in user_meta["contributionsCollection"]["contributionYears"]))
    today_utc = datetime.now(timezone.utc).date()
    if not years:
        years = [today_utc.year]

    public_repos = 0
    total_stars = 0
    lang_bytes: dict[str, int] = defaultdict(int)
    lang_colors: dict[str, str] = {}

    for repo in repos:
        is_profile_repo = str(repo["name"]).lower() == username.lower()
        total_stars += int(repo["stargazerCount"])
        if is_profile_repo:
            continue
        public_repos += 1
        for edge in repo["languages"]["edges"]:
            size = int(edge["size"])
            if size <= 0:
                continue
            node = edge["node"]
            lang_name = str(node["name"])
            lang_bytes[lang_name] += size
            if node.get("color") and lang_name not in lang_colors:
                lang_colors[lang_name] = str(node["color"])

    total_lang_bytes = sum(lang_bytes.values())
    sorted_langs = sorted(lang_bytes.items(), key=lambda kv: (-kv[1], kv[0].lower()))
    languages: list[LanguageStat] = []
    if total_lang_bytes > 0:
        top_langs = sorted_langs[:6]
        rest_bytes = sum(size for _, size in sorted_langs[6:])
        for name, size in top_langs:
            pct = (size / total_lang_bytes) * 100.0
            languages.append(
                LanguageStat(
                    name=name,
                    bytes_count=size,
                    percentage=pct,
                    color=lang_colors.get(name, "#8B949E"),
                )
            )
        if rest_bytes > 0:
            rest_pct = (rest_bytes / total_lang_bytes) * 100.0
            if rest_pct >= 0.1:
                languages.append(
                    LanguageStat(
                        name="Other",
                        bytes_count=rest_bytes,
                        percentage=rest_pct,
                        color="__OTHER__",
                    )
                )

    year_blocks = []
    for y in years:
        year_blocks.append(
            f'y{y}: contributionsCollection(from: "{y}-01-01T00:00:00Z", '
            f'to: "{y}-12-31T23:59:59Z") {{\n'
            "  totalCommitContributions\n"
            "  totalPullRequestContributions\n"
            "  contributionCalendar {\n"
            "    weeks {\n"
            "      contributionDays {\n"
            "        date\n"
            "        contributionCount\n"
            "      }\n"
            "    }\n"
            "  }\n"
            "}"
        )
    contrib_query = "query($login: String!) {\n  user(login: $login) {\n" + "\n".join(year_blocks) + "\n  }\n}"
    contrib_data = graphql_query(contrib_query, {"login": username})

    total_commits = 0
    total_prs = 0
    days_map: dict[date, int] = {}

    for y in years:
        block = contrib_data[f"y{y}"]
        total_commits += int(block["totalCommitContributions"])
        total_prs += int(block["totalPullRequestContributions"])
        for week in block["contributionCalendar"]["weeks"]:
            for day_item in week["contributionDays"]:
                d = date.fromisoformat(str(day_item["date"]))
                if d > today_utc:
                    continue
                cnt = int(day_item["contributionCount"])
                if d not in days_map or cnt > days_map[d]:
                    days_map[d] = cnt

    total_contributions = sum(days_map.values())

    longest_streak = 0
    longest_start: date | None = None
    longest_end: date | None = None
    last_active_date: date | None = None

    if days_map:
        min_day = min(days_map.keys())
        max_day = max(today_utc, max(days_map.keys()))
        run_len = 0
        run_start: date | None = None
        cursor_day = min_day
        while cursor_day <= max_day:
            cnt = days_map.get(cursor_day, 0)
            if cnt > 0:
                last_active_date = cursor_day
                if run_len == 0:
                    run_start = cursor_day
                run_len += 1
                if run_len >= longest_streak:
                    longest_streak = run_len
                    longest_start = run_start
                    longest_end = cursor_day
            else:
                run_len = 0
                run_start = None
            cursor_day += timedelta(days=1)

    current_streak = 0
    current_start: date | None = None
    current_end: date | None = None

    anchor: date | None = None
    if days_map.get(today_utc, 0) > 0:
        anchor = today_utc
    elif days_map.get(today_utc - timedelta(days=1), 0) > 0:
        anchor = today_utc - timedelta(days=1)

    if anchor is not None:
        current_end = anchor
        d_cur = anchor
        while days_map.get(d_cur, 0) > 0:
            current_start = d_cur
            current_streak += 1
            d_cur -= timedelta(days=1)

    return ProfileStats(
        login=login,
        display_name=display_name,
        created_date=created_date,
        followers=followers,
        public_repos=public_repos,
        total_stars=total_stars,
        total_commits=total_commits,
        total_prs=total_prs,
        total_contributions=total_contributions,
        current_streak=current_streak,
        current_start=current_start,
        current_end=current_end,
        longest_streak=longest_streak,
        longest_start=longest_start,
        longest_end=longest_end,
        last_active_date=last_active_date,
        languages=languages,
    )


def lang_color_for_theme(lang: LanguageStat, theme_name: str, palette: dict[str, str]) -> str:
    if lang.color == "__OTHER__":
        return palette["other_lang"]
    if theme_name == "dark" and lang.name == "C" and lang.color.lower() == "#555555":
        return "#8B949E"
    return lang.color


def render_banner_svg(stats: ProfileStats, theme_name: str) -> str:
    p = THEMES[theme_name]
    w, h = 880, 190
    dots = []
    for gx in range(568, 860, 18):
        for gy in range(22, 174, 18):
            if 612 <= gx <= 844 and 36 <= gy <= 154:
                continue
            dots.append(f'<circle cx="{gx}" cy="{gy}" r="1" fill="{p["text_muted"]}" opacity="{p["dot_opacity"]}"/>')
    dots_markup = "\n    ".join(dots)

    aria = esc(f"{stats.display_name} (@{stats.login}) - Python & AI/ML Developer")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{aria}">
  <defs>
    <clipPath id="banner-clip-{theme_name}">
      <rect x="0" y="0" width="{w}" height="{h}" rx="12"/>
    </clipPath>
    <radialGradient id="banner-glow-{theme_name}" cx="78%" cy="24%" r="55%">
      <stop offset="0%" stop-color="{p['accent']}" stop-opacity="0.12"/>
      <stop offset="100%" stop-color="{p['accent']}" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <g clip-path="url(#banner-clip-{theme_name})">
    <rect x="0" y="0" width="{w}" height="{h}" fill="{p['bg']}"/>
    <rect x="0" y="0" width="{w}" height="{h}" fill="url(#banner-glow-{theme_name})"/>
    {dots_markup}
    <text x="40" y="45" font-family="{MONO_FONT}" font-size="11.5" font-weight="600" fill="{p['accent']}" letter-spacing="1.2">WARSAW, POLAND  \u00b7  42 WARSAW</text>
    <text x="40" y="92">
      <tspan font-family="{SANS_FONT}" font-size="38" font-weight="700" fill="{p['text_primary']}" letter-spacing="-0.6">{esc(stats.display_name)}</tspan>
      <tspan font-family="{MONO_FONT}" font-size="17.5" font-weight="500" fill="{p['text_muted']}" dx="10">@{esc(stats.login)}</tspan>
    </text>
    <text x="40" y="126" font-family="{SANS_FONT}" font-size="17" font-weight="500" fill="{p['text_secondary']}">Python &amp; AI/ML Developer</text>
    <text x="40" y="156" font-family="{MONO_FONT}" font-size="12.5" fill="{p['text_muted']}">C &amp; Systems Programming  \u00b7  Algorithms  \u00b7  Applied ML</text>

    <rect x="614" y="40" width="226" height="110" rx="8" fill="{p['surface']}" stroke="{p['border']}" stroke-width="1"/>
    <circle cx="822" cy="56" r="6.5" fill="{p['green']}" opacity="0.18"/>
    <circle cx="822" cy="56" r="3.2" fill="{p['green']}"/>
    <text font-family="{MONO_FONT}" font-size="11.5" y="72">
      <tspan x="632" fill="{p['text_muted']}">focus</tspan>
      <tspan x="692" fill="{p['text_primary']}" font-weight="500">Python / AI-ML</tspan>
    </text>
    <text font-family="{MONO_FONT}" font-size="11.5" y="100">
      <tspan x="632" fill="{p['text_muted']}">base</tspan>
      <tspan x="692" fill="{p['text_primary']}" font-weight="500">C \u00b7 Systems \u00b7 Algo</tspan>
    </text>
    <text font-family="{MONO_FONT}" font-size="11.5" y="128">
      <tspan x="632" fill="{p['text_muted']}">school</tspan>
      <tspan x="692" fill="{p['text_primary']}" font-weight="500">42 Warsaw</tspan>
    </text>
  </g>
  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="11.5" fill="none" stroke="{p['border']}" stroke-width="1"/>
</svg>
"""


def render_stats_svg(stats: ProfileStats, theme_name: str) -> str:
    p = THEMES[theme_name]
    w, h = 432, 200

    tiles = [
        (
            20,
            60,
            "Commits",
            fmt_num(stats.total_commits),
            f'<circle cx="7" cy="7" r="2.5"/><line x1="1" y1="7" x2="4.5" y2="7"/><line x1="9.5" y1="7" x2="13" y2="7"/>',
        ),
        (
            222,
            60,
            "Public Repos",
            fmt_num(stats.public_repos),
            f'<path d="M2.5 2.5A1.5 1.5 0 0 1 4 1h7.5v12H4a1.5 1.5 0 0 1-1.5-1.5V2.5z"/><line x1="2.5" y1="10" x2="11.5" y2="10"/>',
        ),
        (
            20,
            128,
            "Stars Earned",
            fmt_num(stats.total_stars),
            f'<polygon points="7,1.2 8.8,4.9 12.8,5.5 9.9,8.3 10.6,12.3 7,10.4 3.4,12.3 4.1,8.3 1.2,5.5 5.2,4.9"/>',
        ),
        (
            222,
            128,
            "Pull Requests",
            fmt_num(stats.total_prs),
            f'<circle cx="3.5" cy="3.5" r="1.8"/><circle cx="3.5" cy="10.5" r="1.8"/><circle cx="10.5" cy="10.5" r="1.8"/><line x1="3.5" y1="5.3" x2="3.5" y2="8.7"/><path d="M5.3 3.5H8.5A2 2 0 0 1 10.5 5.5V8.7"/>',
        ),
    ]

    tile_markup = []
    for tx, ty, label, val, icon_svg in tiles:
        tile_markup.append(
            f"""  <rect x="{tx}" y="{ty}" width="190" height="58" rx="8" fill="{p['surface']}" stroke="{p['border']}" stroke-width="1"/>
  <g transform="translate({tx + 14}, {ty + 11})" fill="none" stroke="{p['accent']}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
    {icon_svg}
  </g>
  <text x="{tx + 34}" y="{ty + 22}" font-family="{SANS_FONT}" font-size="11.5" font-weight="500" fill="{p['text_secondary']}">{esc(label)}</text>
  <text x="{tx + 14}" y="{ty + 47}" font-family="{MONO_FONT}" font-size="21" font-weight="700" fill="{p['text_primary']}">{esc(val)}</text>"""
        )

    aria = esc(
        f"GitHub Overview for {stats.login}: {stats.total_commits} commits, "
        f"{stats.public_repos} public repos, {stats.total_stars} stars, {stats.total_prs} pull requests"
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{aria}">
  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="11.5" fill="{p['bg']}" stroke="{p['border']}" stroke-width="1"/>
  <text x="20" y="30" font-family="{SANS_FONT}" font-size="14" font-weight="600" fill="{p['text_primary']}">GitHub Overview</text>
  <rect x="356" y="15" width="56" height="20" rx="10" fill="{p['surface']}" stroke="{p['border']}" stroke-width="1"/>
  <text x="384" y="28.5" text-anchor="middle" font-family="{MONO_FONT}" font-size="10" font-weight="600" fill="{p['text_muted']}" letter-spacing="0.6">PUBLIC</text>
  <line x1="20" y1="48" x2="412" y2="48" stroke="{p['divider']}" stroke-width="1"/>
{chr(10).join(tile_markup)}
</svg>
"""


def render_langs_svg(stats: ProfileStats, theme_name: str) -> str:
    p = THEMES[theme_name]
    w, h = 432, 200
    bar_x, bar_y, bar_w, bar_h = 20, 62, 392, 10

    bar_segments = []
    if stats.languages:
        cur_x = float(bar_x)
        total_pct = sum(lang.percentage for lang in stats.languages) or 100.0
        for idx, lang in enumerate(stats.languages):
            seg_color = lang_color_for_theme(lang, theme_name, p)
            if idx == len(stats.languages) - 1:
                seg_w = (bar_x + bar_w) - cur_x
            else:
                seg_w = (lang.percentage / total_pct) * bar_w
            if seg_w > 0:
                bar_segments.append(
                    f'    <rect x="{cur_x:.2f}" y="{bar_y}" width="{seg_w:.2f}" height="{bar_h}" fill="{seg_color}"/>'
                )
            cur_x += seg_w
    else:
        bar_segments.append(
            f'    <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" fill="{p["surface"]}"/>'
        )

    legend_items = []
    n_langs = len(stats.languages)
    if n_langs <= 6:
        row_ys = [98, 126, 154]
    else:
        row_ys = [94, 116, 138, 160]

    for idx, lang in enumerate(stats.languages):
        col = idx % 2
        row = idx // 2
        if row >= len(row_ys):
            break
        y = row_ys[row]
        dot_cx = 25 if col == 0 else 235
        name_x = 37 if col == 0 else 247
        pct_x = 198 if col == 0 else 412
        dot_color = lang_color_for_theme(lang, theme_name, p)
        legend_items.append(
            f'  <circle cx="{dot_cx}" cy="{y - 4}" r="4.5" fill="{dot_color}"/>\n'
            f'  <text x="{name_x}" y="{y}" font-family="{SANS_FONT}" font-size="12.5" font-weight="500" fill="{p["text_primary"]}">{esc(lang.name)}</text>\n'
            f'  <text x="{pct_x}" y="{y}" text-anchor="end" font-family="{MONO_FONT}" font-size="11.5" fill="{p["text_secondary"]}">{lang.percentage:.1f}%</text>'
        )

    aria_summary = ", ".join(f"{l.name} {l.percentage:.1f}%" for l in stats.languages)
    aria = esc(f"Top Languages for {stats.login} excluding profile repository: {aria_summary}")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{aria}">
  <defs>
    <clipPath id="langs-bar-clip-{theme_name}">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5"/>
    </clipPath>
  </defs>
  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="11.5" fill="{p['bg']}" stroke="{p['border']}" stroke-width="1"/>
  <text x="20" y="30" font-family="{SANS_FONT}" font-size="14" font-weight="600" fill="{p['text_primary']}">Top Languages</text>
  <text x="412" y="29" text-anchor="end" font-family="{MONO_FONT}" font-size="10" font-weight="600" fill="{p['text_muted']}" letter-spacing="0.6">BY CODEBASE</text>
  <line x1="20" y1="48" x2="412" y2="48" stroke="{p['divider']}" stroke-width="1"/>
  <g clip-path="url(#langs-bar-clip-{theme_name})">
{chr(10).join(bar_segments)}
  </g>
{chr(10).join(legend_items)}
  <text x="20" y="185" font-family="{MONO_FONT}" font-size="10" fill="{p['text_muted']}">Public repositories \u00b7 excluding {esc(stats.login)}</text>
</svg>
"""


def render_streak_svg(stats: ProfileStats, theme_name: str) -> str:
    p = THEMES[theme_name]
    w, h = 880, 156

    total_range = f"{fmt_date(stats.created_date)} \u2013 Present"
    if stats.current_streak > 0:
        current_sub = fmt_range(stats.current_start, stats.current_end)
        ring_stroke = p["accent"]
        ring_opacity = "1"
        ring_dash = ""
    else:
        current_sub = (
            f"Last active: {fmt_date(stats.last_active_date)}"
            if stats.last_active_date
            else "No recent activity"
        )
        ring_stroke = p["accent"]
        ring_opacity = "0.45"
        ring_dash = ' stroke-dasharray="42 164"'

    longest_sub = (
        fmt_range(stats.longest_start, stats.longest_end)
        if stats.longest_streak > 0
        else "No activity yet"
    )

    aria = esc(
        f"Contribution streak for {stats.login}: {stats.total_contributions} total contributions, "
        f"{stats.current_streak} day current streak, {stats.longest_streak} day longest streak"
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="{aria}">
  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="11.5" fill="{p['bg']}" stroke="{p['border']}" stroke-width="1"/>

  <line x1="293" y1="26" x2="293" y2="130" stroke="{p['divider']}" stroke-width="1"/>
  <line x1="587" y1="26" x2="587" y2="130" stroke="{p['divider']}" stroke-width="1"/>

  <text x="146" y="66" text-anchor="middle" font-family="{MONO_FONT}" font-size="30" font-weight="700" fill="{p['text_primary']}">{esc(fmt_num(stats.total_contributions))}</text>
  <text x="146" y="102" text-anchor="middle" font-family="{SANS_FONT}" font-size="12.5" font-weight="600" fill="{p['text_secondary']}">Total Contributions</text>
  <text x="146" y="124" text-anchor="middle" font-family="{MONO_FONT}" font-size="11" fill="{p['text_muted']}">{esc(total_range)}</text>

  <circle cx="440" cy="54" r="26" fill="none" stroke="{p['ring_track']}" stroke-width="3.5"/>
  <circle cx="440" cy="54" r="26" fill="none" stroke="{ring_stroke}" stroke-width="3.5" stroke-linecap="round" opacity="{ring_opacity}"{ring_dash} transform="rotate(-90 440 54)"/>
  <text x="440" y="62" text-anchor="middle" font-family="{MONO_FONT}" font-size="22" font-weight="700" fill="{p['text_primary']}">{esc(fmt_num(stats.current_streak))}</text>
  <text x="440" y="102" text-anchor="middle" font-family="{SANS_FONT}" font-size="12.5" font-weight="600" fill="{p['accent']}">Current Streak</text>
  <text x="440" y="124" text-anchor="middle" font-family="{MONO_FONT}" font-size="11" fill="{p['text_muted']}">{esc(current_sub)}</text>

  <text x="734" y="66" text-anchor="middle" font-family="{MONO_FONT}" font-size="30" font-weight="700" fill="{p['text_primary']}">{esc(fmt_num(stats.longest_streak))}</text>
  <text x="734" y="102" text-anchor="middle" font-family="{SANS_FONT}" font-size="12.5" font-weight="600" fill="{p['text_secondary']}">Longest Streak (days)</text>
  <text x="734" y="124" text-anchor="middle" font-family="{MONO_FONT}" font-size="11" fill="{p['text_muted']}">{esc(longest_sub)}</text>
</svg>
"""


def write_cards(stats: ProfileStats, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    generators = {
        "banner": render_banner_svg,
        "stats": render_stats_svg,
        "langs": render_langs_svg,
        "streak": render_streak_svg,
    }
    for theme_name in ("dark", "light"):
        for card_name, fn in generators.items():
            path = out_dir / f"{card_name}-{theme_name}.svg"
            path.write_text(fn(stats, theme_name), encoding="utf-8")
            written.append(path)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate GitHub profile SVG cards.")
    parser.add_argument("--user", default=os.environ.get("GITHUB_REPOSITORY_OWNER", "No0ffence"))
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "assets",
    )
    args = parser.parse_args()

    stats = fetch_profile_stats(args.user)
    written = write_cards(stats, args.out_dir)

    print(
        f"Generated {len(written)} SVG cards for @{stats.login} "
        f"(repos={stats.public_repos}, stars={stats.total_stars}, "
        f"commits={stats.total_commits}, prs={stats.total_prs}, "
        f"contributions={stats.total_contributions}, "
        f"current_streak={stats.current_streak}, longest_streak={stats.longest_streak})"
    )
    for lang in stats.languages:
        print(f"  - {lang.name}: {lang.percentage:.1f}% ({lang.bytes_count} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
