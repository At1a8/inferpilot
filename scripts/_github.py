"""Minimal GitHub REST client for InferPilot's scan scripts (standard library only).

A token from GITHUB_TOKEN raises the limits (search 30/min, core 5000/h); without one,
search allows 10 requests per minute and core 60 per hour per IP, and the IP may be shared.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"


def _token() -> str:
    return os.environ.get("GITHUB_TOKEN") or ""


def search_pause() -> float:
    return 2.2 if _token() else 6.5


def request(url: str, retries: int = 6) -> object:
    return answer(url, retries)[0]


def answer(url: str, retries: int = 6) -> tuple:
    """(what GitHub answers a URL with, the headers of its answer), after the waits a rate limit asks for."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "inferpilot-scan"}
    tok = _token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                return json.load(resp), resp.headers
        except urllib.error.HTTPError as e:
            if e.code in (403, 429) and attempt < retries - 1:
                wait = 15 * (attempt + 1)
                retry_after = e.headers.get("Retry-After")
                reset = e.headers.get("X-RateLimit-Reset")
                if retry_after and retry_after.isdigit():
                    wait = int(retry_after)
                elif reset and reset.isdigit() and e.headers.get("X-RateLimit-Remaining") == "0":
                    wait = int(reset) - int(time.time()) + 1
                wait = max(1, min(wait, 120))
                print(f"[github] HTTP {e.code}, waiting {wait}s (attempt {attempt + 1}/{retries})", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except urllib.error.URLError:
            if attempt < retries - 1:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"unreachable: {url}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def text(path: str) -> str:
    """A plain-text resource, e.g. a job log (needs a token). GitHub answers with a redirect to signed
    storage, which is fetched without the token: it must not leave api.github.com."""
    req = urllib.request.Request(API + path, headers={"User-Agent": "inferpilot-scan",
                                                      **({"Authorization": f"Bearer {_token()}"} if _token() else {})})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=40) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 307) or not e.headers.get("Location"):
            raise
        with urllib.request.urlopen(e.headers["Location"], timeout=120) as resp:
            return resp.read().decode("utf-8", "replace")


def get(path: str, params: dict | None = None) -> object:
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return request(url)


def follow(path: str, params: dict | None = None, max_pages: int = 50):
    """The pages of a listing that GitHub pages by a cursor, not by a number: each as (the page, whether another
    follows it), `max_pages` of them at most. The next page's address is in the answer's Link header."""
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    for _ in range(max_pages):
        page, headers = answer(url)
        nxt = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("Link") or "")
        yield page, bool(nxt)
        if not nxt:
            return
        url = nxt.group(1)


def paginate(path: str, params: dict | None = None, max_pages: int = 20) -> list:
    out: list = []
    p = dict(params or {})
    p.setdefault("per_page", 100)
    for page in range(1, max_pages + 1):
        p["page"] = page
        items = get(path, p)
        if not isinstance(items, list):
            break
        out.extend(items)
        if len(items) < p["per_page"]:
            break
    return out


# The searches that did not give all there is, with what they gave all the same: each time it was asked, GitHub
# said `incomplete_results` (it stopped looking before it had looked everywhere), or gave no result at all, or gave
# fewer items than it counts (`total_count`) of those that were asked for. A script that must have all of them
# looks here when it is done, and does not pass for one that collected its source (scan_issues.py and scan_ci.py:
# `incomplete`, exit 4).
INCOMPLETE: list = []
SEARCH_TRIES = 3  # times a search is asked while what GitHub gives is a part of it


def _search_once(query: str, per_page: int, max_pages: int, whole: bool) -> tuple:
    """One reading of a search, page by page: (its items, each once; how many GitHub counts; whether they are all
    that was asked for; whether asking again can give more)."""
    out: list = []
    seen: set = set()
    partial, total = False, 0
    for page in range(1, max_pages + 1):
        d = get("/search/issues", {"q": query, "per_page": per_page, "page": page})
        time.sleep(search_pause())
        if not isinstance(d, dict):  # no search result at all
            return out, total, False, True
        partial = partial or bool(d.get("incomplete_results"))
        items = d.get("items") or []
        for item in items:  # a result that moved to the next page between two requests comes twice
            key = item.get("id", item.get("number")) if isinstance(item, dict) else None
            if key is None or key not in seen:
                seen.add(key)
                out.append(item)
        counted = d.get("total_count")
        total = max(total, counted if isinstance(counted, int) else 0)
        if not items or page * per_page >= total:
            break
    # What was asked for: all that GitHub counts, or as many of them as the pages asked for hold. However the
    # reading stopped (a short page, an empty one, the last page), fewer items than that are a part.
    wanted = total if whole else min(total, max_pages * per_page)
    return out, total, not partial and len(out) >= wanted, not (whole and total > max_pages * per_page)


def search_issues(query: str, per_page: int = 100, max_pages: int = 10, whole: bool = True) -> list:
    """The items of an issue/PR search, each once: all of them (GitHub caps search results at 1000), or its first
    `max_pages` pages for a caller that wants the best matches and not all of them (`whole=False`). A search that
    gives a part of what was asked for is asked again, SEARCH_TRIES times in all, from its first page: the pages
    of one reading belong together. One that stays a part goes into INCOMPLETE, with what it gave last; so does
    one with more results than the pages hold where all were asked for, which no asking again changes."""
    for _ in range(SEARCH_TRIES):
        out, total, complete, again = _search_once(query, per_page, max_pages, whole)
        if complete or not again:
            break
    if not complete and query not in INCOMPLETE:
        INCOMPLETE.append(query)
        print(f"[github] the search did not give all there is ({len(out)} of {total}): {query}", file=sys.stderr)
    return out
