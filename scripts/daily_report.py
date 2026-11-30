#!/usr/bin/env python3
"""Check a scan's daily report before it is shared, and find the last ones shared. It reads GitHub and posts nothing:
the report goes to InferPilot's repository as an issue through scripts/share_daily_report.py, or by a human's hand.

    python3 scripts/daily_report.py check RUN_DIR/daily_report.md   # public-safe, titled and short enough?
    python3 scripts/daily_report.py latest                          # the newest shared report: date, URL, age, body
    python3 scripts/daily_report.py shared --out-dir RUN_DIR/shared # the newest shared reports, each saved as a file

check: exit 3 when a line holds a secret (a token or key by its form) or names a local path (under one of the usual
roots or one this machine mounts storage on, or the root itself), this machine or a sibling, or the company's network
(the lines are listed, a secret redacted), exit 5 when a table row or list item names a pull request or issue by its
number alone, without its title (the lines are listed), exit 7 when the report has no model support dashboard that
reads back whole (scripts/model_support.py render writes it, and the next scan goes on from it), exit 4 when the body
is longer than a GitHub issue allows.
latest: the shared report of the latest date in InferPilot's repository (the origin of this checkout), an issue that
carries the report's marker and was opened by an account that can write to the repository (anyone can open an issue
there), `{}` when there is none; it reads a public repository, with GITHUB_TOKEN when set. In a repository a person
owns that is the owner and every collaborator; in an organization's, what a member or a collaborator may do GitHub
says to a token that can itself write. Exit 6 when it does not say, and such an account's issue would be among the
last reports a scan may go on from (five), or when the issues are too many to read as far as those: which report
is the last cannot be told, and no scan goes on from an older one in its place.
shared: the shared reports of the latest dates, --limit of them (5), each saved under --out-dir as <date>_<issue>.md;
it prints them, the latest first, with the file of each. A scan's model support dashboard goes on from the newest
one that carries a dashboard which reads, and the newest report is not always that one.
Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import functools
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model_support  # noqa: E402

API = "https://api.github.com"
MARKER = "<!-- inferpilot:daily-report -->"
ISSUE_LIMIT = 65536  # characters GitHub accepts in an issue body
# Whose issue is a report. Anyone can open an issue in a public repository, with the report's marker and a title of
# any date, and change it afterwards. A scan goes on from the report it finds: its queue, and its model support
# dashboard, which is kept in the reports and nowhere else. Only an issue of an account that can write to the
# repository is a report. GitHub's author_association says who may be such an account: the owner, a member of the
# owner's organization, a collaborator. What the last two may do there it says when asked (writes).
WRITERS = ("OWNER", "MEMBER", "COLLABORATOR")
# How many of the last reports a scan may go on from: the newest one, and those before it for a model support
# dashboard where the newest carries none that reads (shared).
LAST = 5
# The system's own top-level directories, whatever is mounted on them (a host's /var, a container's /etc/hosts).
SYSTEM_ROOTS = {"bin", "boot", "dev", "etc", "lib", "lib32", "lib64", "libx32", "media", "proc", "run", "sbin", "snap",
                "sys", "usr", "var"}


def mounted_roots(mounts: str = "/proc/self/mounts") -> tuple:
    """The top-level directories storage is mounted on here (/kmd2, /nfs_shared1, ...), whatever their names."""
    try:
        with open(mounts, encoding="utf-8") as f:
            points = [fields[1] for fields in (line.split() for line in f) if len(fields) > 1]
    except OSError:
        return ()
    # The kernel writes a space, a tab or a backslash in a mount point as an octal escape (/fast\040disk).
    points = [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), p) for p in points]
    return tuple(sorted({p.split("/")[1] for p in points if p.startswith("/")} - SYSTEM_ROOTS - {""}))


def local_paths(roots: tuple = ()) -> re.Pattern:
    """Paths under a local root, or the root itself: the usual names, and the roots given (those this machine
    mounts storage on)."""
    return re.compile(r"(?<![\w.-])/(?:data\d*|mnt|home|root|workspace|sgl-workspace|apps|shared|nfs\w*|kmd\d*|scratch"
                      r"|raid\w*|work|export|models|opt|tmp|srv%s)(?:/|(?![\w-]))|confluence|jira\."
                      % "".join("|" + re.escape(r) for r in roots), re.I)


LOCAL = local_paths(mounted_roots())
# The company's network, which tests/test_hygiene.py keeps out of this repository with the same patterns: a
# host of amd.com that is not public, an internal site, a private network address.
AMD_HOST = re.compile(r"\b[a-z0-9][a-z0-9.-]*\.amd\.com\b", re.I)
# Public, or named on purpose: the LLM gateway Claude Code runs on.
PUBLIC_AMD = {"www.amd.com", "rocm.docs.amd.com", "rocm.blogs.amd.com", "instinct.docs.amd.com", "llm-api.amd.com"}
INTERNAL_SITE = re.compile(r"\b(?:confluence|jira)\.[a-z0-9-]+\.[a-z]|\b[a-z0-9-]+\.(?:atlassian\.net|sharepoint\.com)\b"
                           # a host under .internal, in lower case; not an import (from google.protobuf.internal import x),
                           # self.unique_id.internal or grpc.StatusCode.INTERNAL
                           r"|(?<![\w.])(?<!from )(?<!import )(?-i:(?:[a-z0-9-]+\.)+internal)\b", re.I)
PRIVATE_IP = re.compile(r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?!\d|\.\d)")
# A secret by its form, or a variable given one, which tests/test_hygiene.py keeps out of this repository too.
SECRET = re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gh[ousr]_[A-Za-z0-9]{20,}|sk-ant-[A-Za-z0-9_-]{16,}"
                    r"|\bsk-[A-Za-z0-9_-]{32,}|AKIA[0-9A-Z]{16}|\bhf_[A-Za-z0-9]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
                    r"|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35}"
                    # the gateway's key as its header carries it
                    r"|Ocp-Apim-Subscription-Key[\"']?\s*[:=]\s*[\"']?[0-9a-fA-F]{32}"
                    # a variable that holds a key, given a value rather than <your key> or $ANOTHER
                    r"|\b(?:LLM_GATEWAY_KEY|JUDGE_KEY|ANTHROPIC_API_KEY|ANTHROPIC_AUTH_TOKEN|CLAUDE_CODE_OAUTH_TOKEN|CURSOR_API_KEY"
                    r"|OPENAI_API_KEY|HF_TOKEN|GH_TOKEN|GITHUB_TOKEN|INFERPILOT_REPO_TOKEN)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-./+]{16,}")
# A row or item the template opens with [#<n>](<url>) <title>, written without the title: at any indentation and
# after any list marker, the link (or a bare #<n>) is followed only by the end of its cell or item, *new*, or a
# colon before a space or the end (a title may open with :rocket:).
UNTITLED = re.compile(r"^[ \t]*(?:\|\s*|(?:[-*+]|\d+[.)])\s+)(?:\[#\d+\]\([^)\s]*\)|#\d+)\s*(?:\*new\*\s*)?(?:\||:(?:\s|$)|$)")


def title(date: str) -> str:
    """The title a shared report gets, which latest reads its date from."""
    return "InferPilot daily report %s" % date


def repo_from_url(url: str) -> str:
    """owner/name of a GitHub remote URL (https or ssh), '' for anything else."""
    m = re.match(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+/[^/]+?)(?:\.git)?/?$", url.strip())
    return m.group(1) if m else ""


def default_repo() -> str:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        url = subprocess.run(["git", "-C", here, "remote", "get-url", "origin"], capture_output=True, text=True).stdout
    except OSError:
        return ""
    return repo_from_url(url)


def this_host() -> str:
    """This machine's name without its domain: a mention of the full name holds it too."""
    return socket.gethostname().split(".")[0]


@functools.lru_cache(maxsize=None)
def machine_names(host: str):
    """This machine's name, and the stem its cluster's siblings share (node-m01-13: node-m01-12 too)."""
    stem = host
    while re.search(r"[-_.][a-z]?\d+$", stem, re.I):
        stem = re.sub(r"[-_.][a-z]?\d+$", "", stem, flags=re.I)
    if stem != host and len(stem) >= 8:
        return re.compile(r"(?<![a-z0-9-])%s(?:[-_.][a-z]?\d+)*(?![a-z0-9-])" % re.escape(stem), re.I)
    return re.compile(r"(?<![a-z0-9-])%s(?![a-z0-9-])" % re.escape(host), re.I)


def machine(line: str, host: str) -> bool:
    """Whether a line names this machine (inside a word too) or a sibling in its cluster."""
    return bool(host) and (host.lower() in line.lower() or bool(machine_names(host).search(line)))


def network(line: str) -> bool:
    """Whether a line names the company's network: an internal site or host, a private address."""
    return bool(INTERNAL_SITE.search(line) or PRIVATE_IP.search(line)
                or any(m.group(0).lower() not in PUBLIC_AMD for m in AMD_HOST.finditer(line)))


def leaks(body: str, host: str = "", local: re.Pattern | None = None) -> list:
    """Lines that would make something private public: a secret, local paths, this machine or a sibling, the
    company's network. A secret is listed redacted, so that the listing does not spread it. `local`: the paths
    that are local on the machine a text comes from (local_paths of its roots), when that is not this one."""
    out = []
    for n, line in enumerate(body.splitlines(), 1):
        if SECRET.search(line) or (local or LOCAL).search(line) or network(line) or machine(line, host):
            out.append("%d: %s" % (n, SECRET.sub("<secret>", line).strip()[:160]))
    return out


def untitled(body: str) -> list:
    """Lines that name a pull request or issue by its number alone where the template gives its title too."""
    return ["%d: %s" % (n, line.strip()[:160]) for n, line in enumerate(body.splitlines(), 1) if UNTITLED.match(line)]


def check(body: str, host: str = "") -> dict:
    """What stands between a report and its sharing; `dashboard` says why its model support dashboard does not read
    back, '' when it does."""
    return {"leaks": leaks(body, host), "untitled": untitled(body), "dashboard": model_support.problem(body),
            "chars": len(body), "limit": ISSUE_LIMIT, "marker": MARKER in body}


def verdict(r: dict) -> int:
    """check's exit code for what check() found, 0 when the report may be shared; the findings go to stderr."""
    if r["leaks"]:
        print("daily_report: not public-safe; it holds a secret or names something local or internal:\n  "
              + "\n  ".join(r["leaks"]), file=sys.stderr)
        return 3
    if r["untitled"]:
        print("daily_report: these name a pull request or issue by its number alone; write each as [#<n>](<url>) <title>:\n  "
              + "\n  ".join(r["untitled"]), file=sys.stderr)
        return 5
    if r["dashboard"]:
        print("daily_report: %s; every report carries it: write it into the report with scripts/model_support.py render "
              "--state <the scan's model_support.json> --into <the report> (refresh --out makes that file where the scan "
              "left none)" % r["dashboard"], file=sys.stderr)
        return 7
    if r["chars"] > ISSUE_LIMIT:
        print("daily_report: %d characters, more than an issue's %d; shorten it" % (r["chars"], ISSUE_LIMIT), file=sys.stderr)
        return 4
    return 0


def age_hours(stamp: str, now: dt.datetime | None = None) -> float:
    """Hours since a GitHub timestamp (2026-11-09T01:11:40Z)."""
    then = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    return round(((now or dt.datetime.now(dt.timezone.utc)) - then).total_seconds() / 3600, 1)


def get(path: str):
    token = os.environ.get("GITHUB_TOKEN") or ""
    req = urllib.request.Request(API + path, headers={"Accept": "application/vnd.github+json", "User-Agent": "inferpilot",
                                                      **({"Authorization": "Bearer " + token} if token else {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def report_date(issue: dict) -> str:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", issue.get("title", ""))
    return m.group(1) if m else ""


class Unverified(OSError):
    """Which issue is the last report cannot be told: GitHub does not say what the account that opened one may do
    in the repository."""


def writes(repo: str, issue: dict, asked: dict):
    """Whether the account that opened an issue can write to the repository: only its issue is a report. The owner
    can, and so can every collaborator of a repository that a person owns: such a repository has no other kind.
    In an organization's, a member may have no access to this repository, and a collaborator may have been let in
    to read or to triage: GitHub is asked what the account may do there, once for each. It answers a token that
    can itself write to the repository. True, False, or None where it does not answer: the account's issue may be
    a report or not. `asked` keeps the answers: each account's under ("account", <login>), apart from whose
    repository it is ("owner") and the HTTP status of a refusal ("status"), whatever an account is called."""
    login, association = (issue.get("user") or {}).get("login") or "", issue.get("author_association")
    if association == "OWNER":
        return True
    if association not in WRITERS or not login:
        return False
    if "owner" not in asked:
        about = get("/repos/%s" % repo)
        asked["owner"] = ((about.get("owner") or {}).get("type") if isinstance(about, dict) else "") or "unknown"
    if association == "COLLABORATOR" and asked["owner"] == "User":
        return True
    account = ("account", login)
    if account not in asked:
        try:
            may = get("/repos/%s/collaborators/%s/permission" % (repo, urllib.parse.quote(login, safe="")))
            asked[account] = isinstance(may, dict) and may.get("permission") in ("admin", "write")
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403, 404):
                raise
            asked[account] = False if e.code == 404 else None  # 404: no such account; else GitHub does not say
            if e.code != 404:
                asked["status"] = e.code
    return asked[account]


def shared(repo: str, limit: int = 0, pages: int = 100) -> list:
    """The shared reports, the latest date first (by its title; one shared late is older all the same), `limit` of
    them at most, all of them when 0: the issues that carry the marker and whose author can write to the
    repository (writes), among the repository's issues, a page of 100 at a time from the newest on. The issues
    come in the order they were opened in, which is not the order of the reports' dates: a report shared late sits
    before newer ones, so the first page that holds a report is not the last word. The reading stops where no issue
    further on can be among them: at the end of the issues, or, once `limit` of them are found, where the issues
    were opened before the day of the oldest of those, since an issue opened before a day is no report of that day
    or of a later one. Unverified when the answer is not known: `pages` pages do not get that far, or GitHub does
    not say whether an account can write whose issue would be among them (it says so to a token that can itself
    write to the repository). An older report given in its place would start a scan from a dashboard that a newer
    one has moved on from."""
    maybe, asked = [], {}  # the issues that may be reports, each with whether its account can write: True, or None
    for page in range(1, pages + 1):
        batch = get("/repos/%s/issues?state=all&per_page=100&sort=created&direction=desc&page=%d" % (repo, page))
        for i in batch:
            if "pull_request" not in i and MARKER in (i.get("body") or ""):
                can = writes(repo, i, asked)
                if can is not False:  # a yes, or not known: only True is a yes below
                    maybe.append((i, can))
        if len(batch) < 100:
            break
        newest = sorted((report_date(i) for i, _can in maybe), reverse=True)[:limit]
        if limit and len(newest) == limit and min((b.get("created_at") or "")[:10] for b in batch) < newest[-1]:
            break
    else:
        raise Unverified("the newest %d issues of %s were read without reaching %s: which report is the last cannot be told"
                         % (pages * 100, repo, "the %d last reports" % limit if limit else "the end of them"))
    maybe.sort(key=lambda m: (report_date(m[0]), m[0].get("created_at") or ""), reverse=True)
    out = []
    for i, can in (maybe[:limit] if limit else maybe):
        if can is not True:
            raise Unverified("GitHub does not say what %s may do in %s (HTTP %s: GITHUB_TOKEN is not set, or its account cannot "
                             "write there), so whether its issue #%s of %s is a report cannot be told, nor which report is the "
                             "last: read them with a token that can write to the repository (README step 1)"
                             % ((i.get("user") or {}).get("login"), repo, asked.get("status"), i.get("number"), report_date(i) or "no date"))
        out.append(i)
    return [{"date": report_date(i), "number": i["number"], "url": i.get("html_url", ""), "state": i.get("state", ""),
             "created_at": i.get("created_at") or "", "age_hours": age_hours(i["created_at"]) if i.get("created_at") else None,
             "body": i.get("body", "")} for i in out]


def latest(repo: str, pages: int = 100) -> dict:
    """The shared report of the latest date, {} when there is none (shared). It is the first of the last reports
    a scan may go on from, and is told only when all of them can be: Unverified otherwise, though the newest one
    alone may be the owner's. A scan that starts on it reads the others next."""
    found = shared(repo, LAST, pages)
    return found[0] if found else {}


def save(reports: list, out_dir: str) -> list:
    """Each report's text as a file of its own under out_dir, <date>_<issue>.md; the reports with `path` for `body`."""
    os.makedirs(out_dir, exist_ok=True)
    out = []
    for r in reports:
        path = os.path.join(out_dir, "%s_%d.md" % (r["date"] or "undated", r["number"]))
        with open(path, "w", encoding="utf-8") as f:
            f.write(r["body"])
        out.append({**{k: v for k, v in r.items() if k != "body"}, "path": path})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check a daily report, or find the last ones shared. It reads GitHub only.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="is the report public-safe, every pull request and issue titled, its model support "
                                     "dashboard there, short enough for an issue?")
    c.add_argument("file")
    lt = sub.add_parser("latest", help="the newest shared report in InferPilot's repository")
    lt.add_argument("--repo", default="", help="owner/name (default: the origin of this checkout)")
    sh = sub.add_parser("shared", help="the newest shared reports, each saved as a file: what a scan's model support "
                                       "dashboard may go on from")
    sh.add_argument("--repo", default="", help="owner/name (default: the origin of this checkout)")
    sh.add_argument("--out-dir", required=True, help="where each is saved, as <date>_<issue>.md (RUN_DIR/shared)")
    sh.add_argument("--limit", type=int, default=LAST, help="how many, of the latest dates (default: %d)" % LAST)
    a = ap.parse_args(argv)
    if a.cmd == "check":
        r = check(open(a.file, encoding="utf-8").read(), this_host())
        print(json.dumps(r, indent=1))
        return verdict(r)
    repo = a.repo or default_repo()
    if not repo:
        print("daily_report: no GitHub repository (set --repo owner/name)", file=sys.stderr)
        return 1
    try:
        print(json.dumps(latest(repo) if a.cmd == "latest" else save(shared(repo, max(1, a.limit)), a.out_dir), indent=1))
        return 0
    except Unverified as e:  # not a failure to read: what was read does not say which report is the last
        print("daily_report: %s" % e, file=sys.stderr)
        return 6
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
        print("daily_report: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
