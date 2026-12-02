#!/usr/bin/env python3
"""Collect open AMD-related issues with the facts triage needs (knowledge/issue_triage.md).

An issue is AMD-related when its title has an AMD word (AMD, ROCm, MI3xx, aiter, gfx9xx, HIP, MoRI) or its
body names an AMD GPU (MI3xx, MI30x / MI35x, gfx942, gfx950). `found_in` says which (`title`, `body`, or
`issue` for --issue); a body match also carries up to three lines that name the GPU (`gpu_lines`), since
many of them only mention it.

For each issue: kind (user issue, roadmap, tracker, internal), age, reporter association, linked PRs
that cite the issue explicitly (with their state, and `closes` when one closes it with a GitHub keyword:
Fixes, Closes or Resolves #N), replies from anyone but the reporter (with --with-comments), and the
projected date of sglang's 60-day inactivity auto-close. It assigns no priority: that is the triager's
judgement. With --issue the record also carries the report itself: its `body`, and with --with-comments
every comment in full (`all_comments`), since a triage reads what was reported, not only its state.

  scan_issues.py --out issues.json [--md issues.md] [--with-comments] [--no-prs] [--limit N]
  scan_issues.py --issue 38849 --with-comments --out issue.json

GitHub may answer a search in part (`incomplete_results`, fewer items than it counts, a page that cannot be
read): what was read is kept. Two kinds of search are made, and a part of each is another matter. The searches
that find the issues: where one did not give all there is, they are listed under `incomplete`, with what was
found all the same, and the script ends with exit 4: the issues are a part of the open AMD ones, which a scan
does not take for all of them. The search for an issue's linked PRs: the issue is there whatever that search
gave, so it is marked (`linked_prs_incomplete`: its linked PRs may lack one, or could not be read), said on
stderr, and the exit code stays 0, as it does with --issue, where the issue is read by its number. After two
such requests in a row that failed, GitHub is taken for out of reach: the issues left are marked without being
asked for, since each would wait as long again.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _github as gh  # noqa: E402

DEFAULT_REPO = "sgl-project/sglang"
TITLE_KEYWORDS = [
    "AMD",
    "ROCm",
    "MI300X OR MI355X OR MI325X OR MI308X OR MI300",
    "aiter OR gfx950 OR gfx942 OR HIP OR mori",
]
# The body only by GPU name: torch's collect_env puts "ROCM used to build PyTorch: N/A" and "HIP runtime
# version: N/A" in CUDA reports, and an AMD EPYC host says AMD.
BODY_KEYWORDS = [
    "MI300X OR MI325X OR MI308X OR MI300A OR MI300",
    "MI355X OR MI350X OR MI35X OR MI30X",
    "gfx950 OR gfx942",
]
# 8xMI355X and libaiter_gfx942.so are common: no \b there
_GPU = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=\dx))(?:MI3\d\d[AX]?|MI3[05]X)(?![A-Za-z0-9])"
                  r"|(?<![A-Za-z0-9])gfx9(?:4[02]|50)(?![0-9])", re.I)
MAINTAINER_ASSOC = {"COLLABORATOR", "MEMBER", "OWNER"}
INACTIVE_DAYS = 60

_ROADMAP = re.compile(r"\broadmap\b", re.I)
_TRACKER = re.compile(r"\[failure tracker\]", re.I)
_INTERNAL = re.compile(r"\[aiter-upgrade\]|\[tracking\]|test-first ci|pr readiness|scout status|"
                       r"prs for community review", re.I)


def classify_kind(title: str, labels: list[str]) -> str:
    """user | roadmap | tracker | internal (issue_triage.md §1)."""
    if "ci-failure-tracker" in labels or _TRACKER.search(title):
        return "tracker"
    if _ROADMAP.search(title):
        return "roadmap"
    if _INTERNAL.search(title):
        return "internal"
    return "user"


def cites_issue(text: str, number: int) -> bool:
    """True when a PR title/body refers to the issue explicitly (#N, issue N, or its URL)."""
    return re.search(rf"(#|/issues/|/pull/|\bissue\s+){number}\b", text or "", re.I) is not None


def closes_issue(text: str, number: int, repo: str = DEFAULT_REPO) -> bool:
    """True when a PR title or body closes the issue as GitHub reads it: close, fix or resolve in any tense, then,
    on the same line, #N, <repo>#N or the issue's URL. A title counts as well, since a squash merge's commit
    carries it. A PR that only cites the issue may name it as background, or be the change that caused it."""
    keyword = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?[ \t]+"
    ref = rf"(?:(?:{re.escape(repo)})?#|https://github\.com/{re.escape(repo)}/issues/){number}\b"
    return re.search(keyword + ref, text or "", re.I) is not None


def gpu_lines(body: str, most: int = 3, width: int = 200) -> list[str]:
    """Up to `most` distinct lines of an issue body that name an AMD GPU, each cut to `width` characters
    around the first name, so a long line still shows it."""
    out: list[str] = []
    for line in (body or "").splitlines():
        line = line.strip()
        m = _GPU.search(line)
        if not m:
            continue
        start = max(0, min(m.start() - width // 2, len(line) - width))
        cut = ("..." if start else "") + line[start:start + width] + ("..." if start + width < len(line) else "")
        if cut not in out:
            out.append(cut)
        if len(out) == most:
            break
    return out


def parse_time(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def projected_auto_close(updated_at: str, days: int = INACTIVE_DAYS) -> str:
    """Date (UTC) of the first daily 00:00 UTC run after updated_at + days."""
    due = parse_time(updated_at) + dt.timedelta(days=days)
    run = due.replace(hour=0, minute=0, second=0, microsecond=0)
    if run < due:
        run += dt.timedelta(days=1)
    return run.date().isoformat()


def reply_status(comments: list[dict], reporter: str) -> dict:
    others = [c for c in comments
              if c.get("user", {}).get("login") not in (reporter, None)
              and not c.get("user", {}).get("login", "").endswith("[bot]")]
    return {
        "replies_from_others": len(others),
        "repliers": sorted({c["user"]["login"] for c in others}),
        "maintainer_replied": any(c.get("author_association") in MAINTAINER_ASSOC for c in others),
        "only_reporter_or_bots": len(comments) > 0 and not others,
    }


def linked_prs(repo: str, number: int) -> list[dict]:
    # (the first page of matches: the pull request that cites the issue is among the first. Where GitHub counts more
    # than the page holds, the search is a part, and the issue is marked for it. A request that fails is the caller's.)
    items = gh.search_issues(f"repo:{repo} is:pr {number} in:title,body", per_page=50, max_pages=1)
    out = []
    for it in items:
        if it.get("number") == number:
            continue
        title, body = it.get("title") or "", it.get("body") or ""
        if not cites_issue(title + "\n" + body, number):
            continue
        merged = (it.get("pull_request") or {}).get("merged_at")
        out.append({
            "number": it["number"],
            "title": it.get("title", ""),
            "state": "merged" if merged else it.get("state", ""),
            "closes": closes_issue(title, number, repo) or closes_issue(body, number, repo),
            "author": (it.get("user") or {}).get("login", ""),
            "created_at": it.get("created_at", ""),
            "merged_at": merged or "",
            "updated_at": it.get("updated_at", ""),
        })
    return sorted(out, key=lambda p: p["created_at"])


def summarize(it: dict, now: dt.datetime) -> dict:
    labels = [l["name"] for l in it.get("labels", [])]
    created = it.get("created_at", "")
    return {
        "number": it["number"],
        "title": it.get("title", ""),
        "url": it.get("html_url", ""),
        "kind": classify_kind(it.get("title", ""), labels),
        "labels": labels,
        "reporter": (it.get("user") or {}).get("login", ""),
        "association": it.get("author_association", ""),
        "created_at": created,
        "updated_at": it.get("updated_at", ""),
        "age_days": (now - parse_time(created)).days if created else None,
        "comments": it.get("comments", 0),
        "reactions": (it.get("reactions") or {}).get("total_count", 0),
        "projected_auto_close": projected_auto_close(it["updated_at"]) if it.get("updated_at") else "",
        "found_in": it.get("found_in", ""),
        **({"gpu_lines": gpu_lines(it.get("body", ""))} if it.get("found_in") == "body" else {}),
    }


def collect(repo: str, issue: int | None, limit: int | None) -> list[dict]:
    if issue:
        return [{**gh.get(f"/repos/{repo}/issues/{issue}"), "found_in": "issue"}]
    seen: dict[int, dict] = {}
    for kw in TITLE_KEYWORDS:
        for it in gh.search_issues(f"repo:{repo} is:issue is:open {kw} in:title", keep=True):
            seen.setdefault(it["number"], {**it, "found_in": "title"})
    # GitHub's search matches loosely; a body hit counts only where a GPU name is really there
    for kw in BODY_KEYWORDS:
        for it in gh.search_issues(f"repo:{repo} is:issue is:open {kw} in:body", keep=True):
            if it["number"] not in seen and gpu_lines(it.get("body", "")):
                seen[it["number"]] = {**it, "found_in": "body"}
    items = sorted(seen.values(), key=lambda i: i["number"])
    return items[:limit] if limit else items


def to_markdown(rows: list[dict]) -> str:
    lines = ["| Issue | Age (d) | Reporter | Replies (others) | Linked PRs | Auto-close | Title |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        prs = ", ".join(f"#{p['number']} {p['state']}{' (closes it)' if p.get('closes') else ''}"
                        for p in r.get("linked_prs", [])) or "none"
        rep = r.get("replies", {}).get("replies_from_others", "?") if "replies" in r else "?"
        lines.append(f"| #{r['number']} | {r['age_days']} | {r['reporter']} ({r['association']}) | {rep} | "
                     f"{prs} | {r['projected_auto_close']} | {r['title'].replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--issue", type=int, help="one issue instead of the keyword search")
    ap.add_argument("--with-comments", action="store_true", help="fetch comments to compute replies (core API)")
    ap.add_argument("--no-prs", action="store_true", help="skip the linked-PR search (one search call per issue)")
    ap.add_argument("--limit", type=int, help="only the first N issues (testing)")
    ap.add_argument("--out", required=True, help="JSON output path")
    ap.add_argument("--md", help="optional Markdown table for user issues")
    a = ap.parse_args()

    now = dt.datetime.now(dt.timezone.utc)
    items = collect(a.repo, a.issue, a.limit)
    incomplete = list(gh.INCOMPLETE)  # of the searches that find the issues: the ones made so far
    users, excluded = [], []
    failed = 0  # requests for an issue's linked pull requests that failed, in a row
    for it in items:
        if "pull_request" in it:
            continue
        row = summarize(it, now)
        if a.issue:
            row["body"] = it.get("body") or ""  # the report itself: the search lists carry only its state
        if row["kind"] != "user" and not a.issue:
            excluded.append({k: row[k] for k in ("number", "title", "kind")})
            continue
        if not a.no_prs:
            noted = len(gh.INCOMPLETE)
            row["linked_prs"] = []
            # A request that fails leaves the issue without them, and the issue is there all the same. Two in a row:
            # GitHub is out of reach, and is not asked for each issue left, which would wait as long again every time
            # (a scan has some fifty of them). Those are marked as these two are.
            if failed < 2:
                try:
                    row["linked_prs"] = linked_prs(a.repo, row["number"])
                    failed = 0
                except gh.ERRORS as e:
                    failed += 1
                    print(f"[scan_issues] #{row['number']}: its linked PRs could not be read ({str(e) or type(e).__name__})"
                          + ("; that is two requests in a row: those of the issues left are not asked for" if failed == 2 else ""),
                          file=sys.stderr)
            if failed or len(gh.INCOMPLETE) > noted:  # the issue is there all the same; of its pull requests, a part or none
                row["linked_prs_incomplete"] = True
        if a.with_comments and row["comments"]:
            # One issue is read whole: as many pages as its comment count needs, so that the newest (a maintainer
            # naming the original report, say) is not cut off. A scan of many keeps the default page budget.
            pages = {"max_pages": row["comments"] // 100 + 2} if a.issue else {}
            comments = gh.paginate(f"/repos/{a.repo}/issues/{row['number']}/comments", **pages)
            row["replies"] = reply_status(comments, row["reporter"])
            row["last_comments"] = [{"author": c["user"]["login"], "association": c.get("author_association", ""),
                                     "created_at": c["created_at"], "body": (c.get("body") or "")[:600]}
                                    for c in comments[-4:]]
            if a.issue:
                row["all_comments"] = [{"author": c["user"]["login"], "association": c.get("author_association", ""),
                                        "created_at": c["created_at"], "body": c.get("body") or ""} for c in comments]
        elif a.with_comments:
            row["replies"] = reply_status([], row["reporter"])
        users.append(row)
        print(f"[scan_issues] #{row['number']} {row['kind']} prs={len(row.get('linked_prs', []))}", file=sys.stderr)

    out = {"generated_at": now.isoformat(timespec="seconds"), "repo": a.repo,
           "auto_close_rule": f"open issues untouched for {INACTIVE_DAYS} days are closed by a daily 00:00 UTC job",
           "issues": users, "excluded": excluded, "incomplete": incomplete}
    Path(a.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    if a.md:
        Path(a.md).write_text(to_markdown(users))
    print(f"[scan_issues] {len(users)} issue(s), {len(excluded)} excluded -> {a.out}", file=sys.stderr)
    unsure = [r["number"] for r in users if r.get("linked_prs_incomplete")]
    if unsure:
        print("[scan_issues] GitHub did not give all there is of the pull requests that cite %s: the linked PRs listed for "
              "them may lack one, or were not read (`linked_prs_incomplete`)" % ", ".join("#%d" % n for n in unsure), file=sys.stderr)
    if incomplete:
        print(f"[scan_issues] NOT COMPLETE: GitHub did not give all there is for {len(incomplete)} of the searches that find the "
              f"issues, listed under `incomplete` in {a.out}: the issues found are a part of the open ones (exit 4)", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
