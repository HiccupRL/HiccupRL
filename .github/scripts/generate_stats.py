#!/usr/bin/env python3
"""Generate light and dark GitHub Readme Stats SVGs using the GitHub API."""

from __future__ import annotations

import datetime as dt
import html
import json
import math
import os
import pathlib
import urllib.error
import urllib.parse
import urllib.request


GRAPHQL_QUERY = """
query userInfo($login: String!, $after: String) {
  user(login: $login) {
    name
    login
    contributionsCollection {
      totalCommitContributions
      totalPullRequestReviewContributions
    }
    repositoriesContributedTo(
      first: 1
      contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]
    ) {
      totalCount
    }
    pullRequests(first: 1) {
      totalCount
    }
    openIssues: issues(states: OPEN) {
      totalCount
    }
    closedIssues: issues(states: CLOSED) {
      totalCount
    }
    followers {
      totalCount
    }
    repositories(
      first: 100
      ownerAffiliations: OWNER
      orderBy: {direction: DESC, field: STARGAZERS}
      after: $after
    ) {
      nodes {
        stargazerCount
      }
      pageInfo {
        hasNextPage
        endCursor
      }
    }
  }
}
"""


def k_formatter(num: int) -> str:
    if abs(num) > 999:
        val = round(num / 1000, 1)
        return f"{int(val)}k" if val.is_integer() else f"{val:.1f}k"
    return str(num)


def exponential_cdf(x: float) -> float:
    return 1.0 - (2.0 ** (-x))


def log_normal_cdf(x: float) -> float:
    return x / (1.0 + x)


def calculate_rank(
    commits: int,
    prs: int,
    issues: int,
    reviews: int,
    stars: int,
    followers: int,
) -> tuple[str, float]:
    commits_median, commits_weight = 250.0, 2.0
    prs_median, prs_weight = 50.0, 3.0
    issues_median, issues_weight = 25.0, 1.0
    reviews_median, reviews_weight = 2.0, 1.0
    stars_median, stars_weight = 50.0, 4.0
    followers_median, followers_weight = 10.0, 1.0

    total_weight = (
        commits_weight
        + prs_weight
        + issues_weight
        + reviews_weight
        + stars_weight
        + followers_weight
    )

    rank = 1.0 - (
        commits_weight * exponential_cdf(commits / commits_median)
        + prs_weight * exponential_cdf(prs / prs_median)
        + issues_weight * exponential_cdf(issues / issues_median)
        + reviews_weight * exponential_cdf(reviews / reviews_median)
        + stars_weight * log_normal_cdf(stars / stars_median)
        + followers_weight * log_normal_cdf(followers / followers_median)
    ) / total_weight

    percentile = rank * 100.0
    thresholds = [1, 12.5, 25, 37.5, 50, 62.5, 75, 87.5, 100]
    levels = ["S", "A+", "A", "A-", "B+", "B", "B-", "C+", "C"]

    level = "C"
    for threshold, candidate in zip(thresholds, levels):
        if percentile <= threshold:
            level = candidate
            break

    return level, percentile


def api_request(
    url: str,
    token: str | None,
    method: str = "GET",
    payload: dict | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict | list:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "github-stats-svg-generator",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)

    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_stats_graphql(username: str, token: str) -> dict:
    after = None
    total_stars = 0
    base_user = None

    while True:
        res = api_request(
            "https://api.github.com/graphql",
            token=token,
            method="POST",
            payload={
                "query": GRAPHQL_QUERY,
                "variables": {"login": username, "after": after},
            },
        )
        if not isinstance(res, dict) or "errors" in res or not res.get("data", {}).get("user"):
            raise RuntimeError(f"GraphQL query failed: {res}")

        user = res["data"]["user"]
        if base_user is None:
            base_user = user

        repos = user["repositories"]
        for node in repos.get("nodes") or []:
            total_stars += int(node.get("stargazerCount", 0))

        page_info = repos.get("pageInfo") or {}
        if page_info.get("hasNextPage"):
            after = page_info.get("endCursor")
        else:
            break

    assert base_user is not None
    contrib = base_user["contributionsCollection"]
    return {
        "name": base_user.get("name") or base_user.get("login") or username,
        "stars": total_stars,
        "commits": int(contrib.get("totalCommitContributions", 0)),
        "reviews": int(contrib.get("totalPullRequestReviewContributions", 0)),
        "prs": int(base_user["pullRequests"].get("totalCount", 0)),
        "issues": int(base_user["openIssues"].get("totalCount", 0))
        + int(base_user["closedIssues"].get("totalCount", 0)),
        "contribs": int(base_user["repositoriesContributedTo"].get("totalCount", 0)),
        "followers": int(base_user["followers"].get("totalCount", 0)),
    }


def fetch_stats_rest(username: str, token: str | None) -> dict:
    user = api_request(f"https://api.github.com/users/{username}", token)
    assert isinstance(user, dict)

    stars = 0
    page = 1
    while True:
        repos = api_request(
            f"https://api.github.com/users/{username}/repos?per_page=100&type=owner&page={page}",
            token,
        )
        if not isinstance(repos, list) or not repos:
            break
        stars += sum(int(r.get("stargazers_count", 0)) for r in repos)
        if len(repos) < 100:
            break
        page += 1

    one_year_ago = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=365)).strftime("%Y-%m-%d")
    q_commits = urllib.parse.quote(f"author:{username} committer-date:>={one_year_ago}")
    commits_res = api_request(
        f"https://api.github.com/search/commits?q={q_commits}&per_page=1",
        token,
    )
    q_prs = urllib.parse.quote(f"author:{username} type:pr")
    prs_res = api_request(f"https://api.github.com/search/issues?q={q_prs}&per_page=1", token)
    q_issues = urllib.parse.quote(f"author:{username} type:issue")
    issues_res = api_request(f"https://api.github.com/search/issues?q={q_issues}&per_page=1", token)

    return {
        "name": user.get("name") or user.get("login") or username,
        "stars": stars,
        "commits": int(commits_res.get("total_count", 0)) if isinstance(commits_res, dict) else 0,
        "reviews": 0,
        "prs": int(prs_res.get("total_count", 0)) if isinstance(prs_res, dict) else 0,
        "issues": int(issues_res.get("total_count", 0)) if isinstance(issues_res, dict) else 0,
        "contribs": 0,
        "followers": int(user.get("followers", 0)),
    }


def render_svg(
    stats: dict,
    *,
    bg_color: str,
    border_color: str,
    text_color: str,
    icon_color: str = "#CE1D2D",
    ring_color: str = "#2f80ed",
) -> str:
    level, percentile = calculate_rank(
        commits=stats["commits"],
        prs=stats["prs"],
        issues=stats["issues"],
        reviews=stats["reviews"],
        stars=stats["stars"],
        followers=stats["followers"],
    )

    circumference = 2.0 * math.pi * 40.0
    dashoffset = circumference * percentile / 100.0

    safe_name = html.escape(str(stats["name"]))
    stars_str = k_formatter(stats["stars"])
    commits_str = k_formatter(stats["commits"])
    prs_str = k_formatter(stats["prs"])
    issues_str = k_formatter(stats["issues"])
    contribs_str = k_formatter(stats["contribs"])

    return f"""<svg
  width="467"
  height="165"
  viewBox="0 0 467 165"
  fill="none"
  xmlns="http://www.w3.org/2000/svg"
  role="img"
  aria-labelledby="descId"
>
  <title id="titleId">{safe_name}'s GitHub Stats, Rank: {level}</title>
  <desc id="descId">Total Stars Earned: {stats["stars"]}, Total Commits (last year): {stats["commits"]}, Total PRs: {stats["prs"]}, Total Issues: {stats["issues"]}, Contributed to (last year): {stats["contribs"]}</desc>
  <style>
    .stat {{
      font: 600 14px 'Segoe UI', Ubuntu, "Helvetica Neue", Sans-Serif;
      fill: {text_color};
    }}
    @supports(-moz-appearance: auto) {{
      .stat {{ font-size: 12px; }}
    }}
    .stagger {{
      opacity: 0;
      animation: fadeInAnimation 0.3s ease-in-out forwards;
    }}
    .rank-text {{
      font: 800 24px 'Segoe UI', Ubuntu, Sans-Serif;
      fill: {text_color};
      animation: scaleInAnimation 0.3s ease-in-out forwards;
    }}
    .bold {{ font-weight: 700; }}
    .icon {{
      fill: {icon_color};
      display: block;
    }}
    .rank-circle-rim {{
      stroke: {ring_color};
      fill: none;
      stroke-width: 6;
      opacity: 0.2;
    }}
    .rank-circle {{
      stroke: {ring_color};
      stroke-dasharray: 250;
      fill: none;
      stroke-width: 6;
      stroke-linecap: round;
      opacity: 0.8;
      transform-origin: -10px 8px;
      transform: rotate(-90deg);
      animation: rankAnimation 1s forwards ease-in-out;
    }}
    @keyframes rankAnimation {{
      from {{ stroke-dashoffset: {circumference:.10f}; }}
      to {{ stroke-dashoffset: {dashoffset:.10f}; }}
    }}
    @keyframes scaleInAnimation {{
      from {{ transform: translate(-5px, 5px) scale(0); }}
      to {{ transform: translate(-5px, 5px) scale(1); }}
    }}
    @keyframes fadeInAnimation {{
      from {{ opacity: 0; }}
      to {{ opacity: 1; }}
    }}
  </style>

  <rect
    data-testid="card-bg"
    x="0.5"
    y="0.5"
    rx="4.5"
    height="99%"
    stroke="{border_color}"
    width="466"
    fill="{bg_color}"
    stroke-opacity="1"
  />

  <g data-testid="main-card-body" transform="translate(0, 25)">
    <g data-testid="rank-circle" transform="translate(390.5, 47.5)">
      <circle class="rank-circle-rim" cx="-10" cy="8" r="40" />
      <circle class="rank-circle" cx="-10" cy="8" r="40" />
      <g class="rank-text">
        <text x="-5" y="3" alignment-baseline="central" dominant-baseline="central" text-anchor="middle" data-testid="level-rank-icon">{level}</text>
      </g>
    </g>

    <svg x="0" y="0">
      <g transform="translate(0, 0)">
        <g class="stagger" style="animation-delay: 450ms" transform="translate(25, 0)">
          <svg data-testid="icon" class="icon" viewBox="0 0 16 16" version="1.1" width="16" height="16">
            <path fill-rule="evenodd" d="M8 .25a.75.75 0 01.673.418l1.882 3.815 4.21.612a.75.75 0 01.416 1.279l-3.046 2.97.719 4.192a.75.75 0 01-1.088.791L8 12.347l-3.766 1.98a.75.75 0 01-1.088-.79l.72-4.194L.818 6.374a.75.75 0 01.416-1.28l4.21-.611L7.327.668A.75.75 0 018 .25zm0 2.445L6.615 5.5a.75.75 0 01-.564.41l-3.097.45 2.24 2.184a.75.75 0 01.216.664l-.528 3.084 2.769-1.456a.75.75 0 01.698 0l2.77 1.456-.53-3.084a.75.75 0 01.216-.664l2.24-2.183-3.096-.45a.75.75 0 01-.564-.41L8 2.694v.001z"/>
          </svg>
          <text class="stat bold" x="25" y="12.5">Total Stars Earned:</text>
          <text class="stat bold" x="219.01" y="12.5" data-testid="stars">{stars_str}</text>
        </g>
      </g>

      <g transform="translate(0, 25)">
        <g class="stagger" style="animation-delay: 600ms" transform="translate(25, 0)">
          <svg data-testid="icon" class="icon" viewBox="0 0 16 16" version="1.1" width="16" height="16">
            <path fill-rule="evenodd" d="M1.643 3.143L.427 1.927A.25.25 0 000 2.104V5.75c0 .138.112.25.25.25h3.646a.25.25 0 00.177-.427L2.715 4.215a6.5 6.5 0 11-1.18 4.458.75.75 0 10-1.493.154 8.001 8.001 0 101.6-5.684zM7.75 4a.75.75 0 01.75.75v2.992l2.028.812a.75.75 0 01-.557 1.392l-2.5-1A.75.75 0 017 8.25v-3.5A.75.75 0 017.75 4z"/>
          </svg>
          <text class="stat bold" x="25" y="12.5">Total Commits (last year):</text>
          <text class="stat bold" x="219.01" y="12.5" data-testid="commits">{commits_str}</text>
        </g>
      </g>

      <g transform="translate(0, 50)">
        <g class="stagger" style="animation-delay: 750ms" transform="translate(25, 0)">
          <svg data-testid="icon" class="icon" viewBox="0 0 16 16" version="1.1" width="16" height="16">
            <path fill-rule="evenodd" d="M7.177 3.073L9.573.677A.25.25 0 0110 .854v4.792a.25.25 0 01-.427.177L7.177 3.427a.25.25 0 010-.354zM3.75 2.5a.75.75 0 100 1.5.75.75 0 000-1.5zm-2.25.75a2.25 2.25 0 113 2.122v5.256a2.251 2.251 0 11-1.5 0V5.372A2.25 2.25 0 011.5 3.25zM11 2.5h-1V4h1a1 1 0 011 1v5.628a2.251 2.251 0 101.5 0V5A2.5 2.5 0 0011 2.5zm1 10.25a.75.75 0 111.5 0 .75.75 0 01-1.5 0zM3.75 12a.75.75 0 100 1.5.75.75 0 000-1.5z"/>
          </svg>
          <text class="stat bold" x="25" y="12.5">Total PRs:</text>
          <text class="stat bold" x="219.01" y="12.5" data-testid="prs">{prs_str}</text>
        </g>
      </g>

      <g transform="translate(0, 75)">
        <g class="stagger" style="animation-delay: 900ms" transform="translate(25, 0)">
          <svg data-testid="icon" class="icon" viewBox="0 0 16 16" version="1.1" width="16" height="16">
            <path fill-rule="evenodd" d="M8 1.5a6.5 6.5 0 100 13 6.5 6.5 0 000-13zM0 8a8 8 0 1116 0A8 8 0 010 8zm9 3a1 1 0 11-2 0 1 1 0 012 0zm-.25-6.25a.75.75 0 00-1.5 0v3.5a.75.75 0 001.5 0v-3.5z"/>
          </svg>
          <text class="stat bold" x="25" y="12.5">Total Issues:</text>
          <text class="stat bold" x="219.01" y="12.5" data-testid="issues">{issues_str}</text>
        </g>
      </g>

      <g transform="translate(0, 100)">
        <g class="stagger" style="animation-delay: 1050ms" transform="translate(25, 0)">
          <svg data-testid="icon" class="icon" viewBox="0 0 16 16" version="1.1" width="16" height="16">
            <path fill-rule="evenodd" d="M2 2.5A2.5 2.5 0 014.5 0h8.75a.75.75 0 01.75.75v12.5a.75.75 0 01-.75.75h-2.5a.75.75 0 110-1.5h1.75v-2h-8a1 1 0 00-.714 1.7.75.75 0 01-1.072 1.05A2.495 2.495 0 012 11.5v-9zm10.5-1V9h-8c-.356 0-.694.074-1 .208V2.5a1 1 0 011-1h8zM5 12.25v3.25a.25.25 0 00.4.2l1.45-1.087a.25.25 0 01.3 0L8.6 15.7a.25.25 0 00.4-.2v-3.25a.25.25 0 00-.25-.25h-3.5a.25.25 0 00-.25.25z"/>
          </svg>
          <text class="stat bold" x="25" y="12.5">Contributed to (last year):</text>
          <text class="stat bold" x="219.01" y="12.5" data-testid="contribs">{contribs_str}</text>
        </g>
      </g>
    </svg>
  </g>
</svg>
"""


def main() -> None:
    username = os.environ.get("GITHUB_USER") or os.environ.get("GITHUB_REPOSITORY_OWNER") or "HiccupRL"
    token = os.environ.get("GITHUB_TOKEN")
    out_dir = pathlib.Path(os.environ.get("OUTPUT_DIR", "dist"))
    out_dir.mkdir(parents=True, exist_ok=True)

    stats = None
    if token:
        try:
            stats = fetch_stats_graphql(username, token)
            print(f"Fetched stats via GraphQL for {username}: {stats}")
        except Exception as exc:
            print(f"GraphQL fetch failed ({exc}), falling back to REST API...")

    if stats is None:
        stats = fetch_stats_rest(username, token)
        print(f"Fetched stats via REST for {username}: {stats}")

    light_svg = render_svg(
        stats,
        bg_color="#ffffff",
        border_color="#e4e2e2",
        text_color="#718096",
    )
    dark_svg = render_svg(
        stats,
        bg_color="#0d1117",
        border_color="#30363d",
        text_color="#c9d1d9",
    )

    (out_dir / "github-stats.svg").write_text(light_svg, encoding="utf-8")
    (out_dir / "github-stats-dark.svg").write_text(dark_svg, encoding="utf-8")
    print(f"Wrote {out_dir / 'github-stats.svg'} and {out_dir / 'github-stats-dark.svg'}")


if __name__ == "__main__":
    main()
