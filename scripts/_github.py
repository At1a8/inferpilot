"""Minimal GitHub REST client for InferPilot's scan scripts (standard library only).

A token from GITHUB_TOKEN raises the limits (search 30/min, core 5000/h); without one,
search allows 10 requests per minute and core 60 per hour per IP, and the IP may be shared.
"""
from __future__ import annotations

import json
import os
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
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "inferpilot-scan"}
    tok = _token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                return json.load(resp)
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


# The searches that did not give all there is, with what they gave all the same: GitHub said `incomplete_results`
# (it stopped looking before it had looked everywhere) each time it was asked, or gave no result at all, or has more
# results than were read where all were asked for. A script that must have all of them looks here when it is done,
# and does not pass for one that collected its source (scan_issues.py and scan_ci.py: `incomplete`, exit 4).
INCOMPLETE: list = []
SEARCH_TRIES = 3  # times a page is asked for while GitHub answers it in part


def search_issues(query: str, per_page: int = 100, max_pages: int = 10, whole: bool = True) -> list:
    """All items of an issue/PR search (GitHub caps search results at 1000), or its first `max_pages` pages for a
    caller that wants the best matches and not all of them (`whole=False`). A search that did not give all there
    is goes into INCOMPLETE."""
    out: list = []
    partial, total = False, 0
    for page in range(1, max_pages + 1):
        for _ in range(SEARCH_TRIES):
            d = get("/search/issues", {"q": query, "per_page": per_page, "page": page})
            time.sleep(search_pause())
            if not (isinstance(d, dict) and d.get("incomplete_results")):
                break
        else:
            partial = True  # in part every time: what it gave is taken, and said to be a part
        if not isinstance(d, dict):
            partial = True  # no search result at all
            break
        items = d.get("items") or []
        out.extend(items)
        total = d.get("total_count", 0)
        if not items or page * per_page >= total:
            break
    else:
        partial = partial or (whole and max_pages * per_page < total)  # more than the pages read
    if partial and query not in INCOMPLETE:
        INCOMPLETE.append(query)
        print(f"[github] the search did not give all there is: {query}", file=sys.stderr)
    return out
