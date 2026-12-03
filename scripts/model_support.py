#!/usr/bin/env python3
"""The model support dashboard: which sglang features each roadmap model supports, each feature on its own, on NVIDIA
and on AMD, as the framework's main and its pull requests show (knowledge/model_support.md). Every scan makes it anew
from the repository's table, and its scan log carries it.

    python3 scripts/model_support.py refresh --repo-dir RUN_DIR/main --out RUN_DIR/model_support.json
    python3 scripts/model_support.py set --state RUN_DIR/model_support.json --model Kimi-K3.1 --platform AMD --feature SP \
        --cell "open #52479" --why "it adds the SP path on MI355X, with its test"
    python3 scripts/model_support.py skip --state RUN_DIR/model_support.json --lead L2 L5 --why "about GLM-5.2, which has no row"
    python3 scripts/model_support.py render --state RUN_DIR/model_support.json --into RUN_DIR/scan_log.md
    python3 scripts/model_support.py check RUN_DIR/scan_log.md
    python3 scripts/model_support.py save

refresh: starts from the repository's table (knowledge/model_support.json), as every scan does, and writes the
scan's dashboard (--out). (--previous starts it from the dashboard of a report instead, the first one given that has
one; no scan gives one.) It gives every pull request a cell cites as open, draft
or closed the state GitHub has now, and lists leads, which only a reader can decide: pull requests opened since then,
and with --repo-dir (a checkout of the framework at its current main) commits merged since then, whose title names a
model of the dashboard and a feature of it for a cell that is not supported yet; the features with a refused cell
whose startup checks changed; the pull requests a cell cites as merged that a commit of main reverts; the features kept
in another repository, when main pins another commit of it; and the leads a report given with --previous carries,
which its scan did not decide. Without --repo-dir it reads GitHub only. Where GitHub or the checkout cannot be read
for all of it, the cells keep the states they had, the dashboard says so, and refresh ends with exit 4 after writing
what it has: the dashboard says what it could not read, and a scan's log carries it so.
--no-github reads no pull request on purpose, and ends with exit 0.
set: one cell of the scan's dashboard, in the dashboard's notation, with what shows it (--why, one line of 400
characters at most: the report gives it as it is). A pull request takes the state GitHub has, whatever the cell says
of it (--no-github keeps it as written, and so does a GitHub that cannot be read: the scan's dashboard says which
those are, and gives the repository no table while a cell has one); one a lead found as a commit of main may be
written as on main, and a number GitHub has no pull request for is refused. Of each lead named with --lead, and of
each whose pull request the cell now cites, it decides this cell: a lead is decided with the last of the cells it
lists. It prints the cell as the report will give it: `was`, as the scan started with it, and `changed`. set, skip
and render take the scan's dashboard one at a time (a lock file beside it): commands sent together do not overwrite
one another.
skip: leads that change no cell, or whose other cells stay as they are, with why: the lead is decided whole. A lead
neither set nor skipped is not lost: the report names it, and the next scan, which starts from the table again, finds
it again.
render: the dashboard as section 5 of the scan log: what changed since the dashboard the scan started from (the
repository's table), each platform's counts, the tables, the leads left undecided. --into puts
it in the report, in place of the block between the dashboard's two markers (a report that lost the block gets the
section back, under its heading or before its Notes), and prints what the report's Summary says of it: `changed`,
`since` and `counts`; without it the section is printed.
check: exit 7 when a report has no dashboard that reads back, which a report must have to be shared
(scripts/scan_log.py check asks the same).
save: writes knowledge/model_support.json again as it is kept, a cell on a line, after an edit by hand (a new row or
column, with its cells). No scan writes that file: it is the definition, and the table every scan starts from. What
a scan finds beyond it is in that scan's report, and is found again by the next one until the table has it.

The table moves with a pull request. A scan's curator runs scripts/propose_knowledge.py --table, which makes the
table of the scan's dashboard (table_from, below) on main as it is then, in the copy of main it proposes from, and
puts it into the run's pull request: a human merges it, and no checkout's file is written for it. Only a scan that
read everything gives a table: it started from the table main has, GitHub and the framework's checkout were read
for all the dashboard needs, every lead is decided and none was dropped, every merge a cell moved with is
confirmed on main by a reader, every pull request a reader wrote into a cell was read on GitHub, and a cell
differs. Any other scan gives none, and that command says why.

It reads GitHub through _github, which reads GITHUB_TOKEN, and posts nothing. Exit 1 when a file cannot be read or
written, 2 when set is given a model, platform, feature or cell it cannot read, 4 when refresh could not read all it
needs. Standard library only.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import datetime as dt
import http.client
import json
import os
import re
import subprocess
import sys
import urllib.error
from pathlib import Path

try:
    import fcntl
except ImportError:  # not POSIX: no lock to take
    fcntl = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _github as gh  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "knowledge" / "model_support.json"
NAME = "model support dashboard"
OPEN = "<!-- inferpilot:model-support-dashboard"
CLOSE = "<!-- /inferpilot:model-support-dashboard -->"
# The two markers stand alone on their lines, as render writes them. A marker inside a line is words: a report quotes
# pull requests' titles in its other sections, and a title that held a marker must not move where the block is.
BLOCK = re.compile(r"^<!-- inferpilot:model-support-dashboard\b(?P<attrs>[^>\n]*?)-->[ \t]*\r?\n(?P<body>.*?)^"
                   + re.escape(CLOSE) + r"[ \t]*\r?$", re.S | re.M)
# The dashboard cites the same pull requests in every report. A plain link in an issue's body adds a "mentioned this"
# entry to the pull request it names, upstream, once for every report; GitHub's own redirect opens the same page.
LINKS = "https://redirect.github.com"
REFUSED, NA, NEW = "✗", "–", "*new*"
REFUSED_WORDS = {REFUSED, "x", "X", "refused"}
NA_WORDS = {NA, "-", "—", "n/a", "na"}
# The branch the dashboard writes no `into` for, by its name. GitHub says which branch is a repository's default
# (pull_state); a name alone does not, and one called master may be a side branch of a repository whose default is main.
TRUNK = "main"
STATUSES = ("supported", "reachable", "pending", "refused", "none")  # and "na", which is no cell to count
STATUS_NAMES = {"supported": "Supported", "reachable": "Reachable", "pending": "In a pull request", "refused": "Refused",
                "none": "Nothing found"}
MAX_PAGES = 100  # pages of 100 issues and pull requests read for those opened since the last dashboard, at most
MAX_LEADS = 40   # leads a scan is given to decide
KEPT_LEADS = 120  # leads a dashboard keeps, those of this scan and those carried from scan to scan
WHY_MAX = 400    # characters of the reason a cell is set with: the report gives it whole, and an issue holds 65,536
BLOCK_MAX = 25000  # characters of a report the dashboard takes at most, while its tables leave room for that (render)
LEADS_MAX = 6000   # characters of them the leads it carries to the next scan take at most
GITHUB_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, RuntimeError)
_ENTRY = re.compile(r"^(?:(open|draft|closed|merged)\s+)?(\()?([a-z][a-z0-9-]*)?(?:#(\d+)|@([0-9a-f]{7,40}))(\))?"
                    r"(?:\s+into\s+([\w./+-]+))?$")  # a branch's name, with nothing in it that the notation reads
_LINK = re.compile(r"\[([^\]]+)\]\([^)\s]*\)")
_ATTR = re.compile(r"([\w./-]+)=([\w:.+-]+)")
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.A)  # ASCII digits: the times are compared as text
_PR = re.compile(r"\(#(\d+)\)\s*$")
_REVERT = re.compile(r"^\s*(?:\[[^\]]+\]\s*)*revert\b", re.I)  # a commit's subject: Revert "<the subject it reverts> (#n)" (#m)
_SHA = re.compile(r"[0-9a-f]{7,40}")
_TAGS = re.compile(r"^((?:\[[^\]]+\]\s*)+)")
_LEADS = re.compile(r"<!-- leads: (.*?) -->", re.S)


class Unreadable(ValueError):
    """A cell, a dashboard or a report's copy of it that cannot be read; the message says what is wrong with it."""


class Outdated(Unreadable):
    """A report's dashboard that this checkout's table is too old to go on from: it has a row, a column or a pull
    request of a repository that the table neither defines nor has retired. A scan that went on without them would
    share a smaller dashboard, and the next scan would start those cells from the repository's table again."""


class UnknownRepo(Unreadable):
    """An entry of a repository the dashboard does not have (`repo`): in a command a slip of the hand, in a report
    the mark of a newer table."""

    def __init__(self, message: str, repo: str):
        super().__init__(message)
        self.repo = repo


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def spoken(stamp: str) -> str:
    """2026-11-25T00:00:00Z as a report writes it: 2026-11-25 00:00 UTC."""
    m = re.match(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d)", stamp or "")
    return "%s %s UTC" % (m.group(1), m.group(2)) if m else (stamp or "an unknown time")


def phrases(words: list) -> re.Pattern | None:
    """What a model's aliases or a feature's keywords match, in a title or a path: the words as given, in any case,
    a space standing for `-`, `_`, a space or nothing, not inside a longer word or number (`glm5`: GLM5, glm5_next;
    not GLM5.2); a trailing `*` takes the letters and digits that follow (`kimi k3*`: Kimi-K3.1, kimi_k31_pro; not
    Kimi-K2.5); a trailing `#` takes the digits that follow and no letter, the size a title gives a parallelism with
    (`pp#`: PP, PP2, PP16; not PPO, and `ep#` not EPD)."""
    alts = []
    for p in words:
        body = "[-_ ]?".join(re.escape(w) for w in p.rstrip("*#").split())
        if body:
            alts.append("%s%s" % (body, "[a-z0-9]*" if p.endswith("*") else
                                  ("[0-9]*" if p.endswith("#") else "") + r"(?![a-z0-9]|\.[0-9])"))
    return re.compile("(?<![a-z0-9])(?:%s)" % "|".join(alts), re.I) if alts else None


# ---------------------------------------------------------------------------
# A cell: entries in the notation of knowledge/model_support.md
# ---------------------------------------------------------------------------
def parse_entry(text: str, repos=("",)) -> dict:
    """One entry of a cell: ✗, –, #n, (#n), open #n, draft #n, closed #n, each `into <branch>` when its base is not
    main, merged #n into <branch>, and <repo>#n or <repo>@<sha> for another repository of the dashboard."""
    t = text.strip()
    if t in REFUSED_WORDS:
        return {"kind": "refused"}
    if t in NA_WORDS:
        return {"kind": "na"}
    m = _ENTRY.match(t)
    if not m:
        raise Unreadable("%r is no entry of a cell: write ✗, –, #n, (#n), open #n, draft #n or closed #n, with "
                         "`into <branch>` for a base that is not main" % t)
    state, left, repo, number, sha, right, base = m.groups()
    repo = repo or ""
    if repo not in repos:
        raise UnknownRepo("%r: the dashboard has no repository %r (it has %s)" % (
            t, repo, ", ".join("%s#n" % r for r in repos)), repo)
    if bool(left) != bool(right):
        raise Unreadable("%r: a parenthesis is missing" % t)
    # `into main` says nothing of the framework's own pull request. Of one of another repository it says: merged
    # there, and not, as far as anyone has read, in the commit of it that the framework pins.
    base = "" if base == TRUNK and not repo else (base or "")
    if left and (state or base or sha):
        raise Unreadable("%r: (#n) is a pull request merged on main; it takes no state and no branch" % t)
    if sha and (state or base):
        raise Unreadable("%r: a commit is on main; it takes no state and no branch" % t)
    e = {"kind": "reachable" if left else (state or "merged"), "repo": repo}
    if number:
        e["number"] = int(number)
    if sha:
        e["sha"] = sha
    if base:
        e["base"] = base
    return e


def ref(e: dict) -> str:
    return "%s%s" % (e.get("repo", ""), "#%d" % e["number"] if "number" in e else "@%s" % e["sha"])


def entry_text(e: dict, shown=ref) -> str:
    """An entry as the dashboard writes it; `shown` gives its pull request or commit (a link, in a report)."""
    kind = e["kind"]
    if kind == "refused":
        return REFUSED
    if kind == "na":
        return NA
    into = " into %s" % e["base"] if e.get("base") else ""
    if kind == "reachable":
        return "(%s)" % shown(e)
    if kind == "merged":
        return "merged %s%s" % (shown(e), into) if into else shown(e)
    return "%s %s%s" % (kind, shown(e), into)


def on_main(e: dict) -> bool:
    return e["kind"] == "reachable" or (e["kind"] == "merged" and not e.get("base"))


def normalize(entries: list) -> list:
    """A cell as the dashboard keeps it: each entry once, ✗ first, – alone, no closed pull request beside one that is
    merged or open. ✗ beside a pull request merged on main is refused: main cannot refuse what it has."""
    out, seen = [], set()
    for e in entries:
        k = e["kind"] if e["kind"] in ("refused", "na") else (e.get("repo", ""), e.get("number"), e.get("sha"))
        if k not in seen:
            seen.add(k)
            out.append(e)
    kinds = {e["kind"] for e in out}
    if "na" in kinds and len(out) > 1:
        raise Unreadable("%s (does not apply) stands alone in its cell" % NA)
    merged = [ref(e) for e in out if on_main(e)]
    if "refused" in kinds and merged:
        raise Unreadable("%s (main refuses it) and %s (merged on main) cannot both hold: read main, and write the one "
                         "that does" % (REFUSED, ", ".join(merged)))
    if kinds & {"merged", "reachable", "open", "draft"}:
        out = [e for e in out if e["kind"] != "closed"]
    return [e for e in out if e["kind"] == "refused"] + [e for e in out if e["kind"] != "refused"]


def parse_cell(text: str, repos=("",), foreign: list | None = None) -> list:
    """A cell from its text, in a store, a command or a report's table: entries apart by <br>, `;` or a new line,
    their links, bold and *new* mark dropped. `foreign`: where to name the repositories the dashboard does not
    have, in place of refusing the cell; their entries are left out, and the caller says what that means."""
    t = _LINK.sub(r"\1", text or "").replace(NEW, " ").replace("**", "").replace("`", "")
    entries = []
    for part in re.split(r"<br\s*/?>|;|\n", t):
        try:
            entries += [parse_entry(part, repos)] if part.strip() else []
        except UnknownRepo as e:
            if foreign is None:
                raise
            foreign.append(e.repo)
    return normalize(entries)


def cell_text(entries: list, sep="; ", shown=ref) -> str:
    return sep.join(entry_text(e, shown) for e in entries)


def status(entries: list) -> str:
    """What a cell comes to, for the counts: supported (merged on main, about this model and feature or with what
    runs it), reachable (in merged code, nothing runs it), pending (a pull request that is not on main yet), refused
    (main refuses it, and no pull request is open for it), none (nothing found, or only a closed attempt), na."""
    kinds = {e["kind"] for e in entries}
    waiting = any(e["kind"] in ("open", "draft") or (e["kind"] == "merged" and e.get("base")) for e in entries)
    if "na" in kinds:
        return "na"
    if "refused" in kinds:
        return "pending" if waiting else "refused"
    if any(e["kind"] == "merged" and not e.get("base") for e in entries):
        return "supported"
    if "reachable" in kinds:
        return "reachable"
    return "pending" if waiting else "none"


# ---------------------------------------------------------------------------
# The dashboard: its definition and its cells
# ---------------------------------------------------------------------------
class Dashboard:
    """The dashboard's definition (repositories, platforms, models, feature groups, features) and its cells, as
    knowledge/model_support.json and a scan's model_support.json hold them."""

    def __init__(self, d: dict, where: str = "the dashboard"):
        self.where = where
        try:
            self._read(d)
        except (KeyError, TypeError, AttributeError, re.error) as e:
            raise Unreadable("%s cannot be read: %s: %s" % (where, type(e).__name__, e))

    def _read(self, d: dict) -> None:
        if d.get("schema") != 1:
            raise Unreadable("%s has schema %r; this script reads schema 1" % (self.where, d.get("schema")))
        self.source = d.get("source", "")
        self.repos = dict(d["repos"])
        if "" not in self.repos:
            raise Unreadable('%s names no framework repository: "repos" needs the entry ""' % self.where)
        self.platforms, self.models, self.features = list(d["platforms"]), list(d["models"]), list(d["features"])
        self.groups = list(d["groups"])
        self.other_platforms = [str(t).lower() for t in d.get("other_platforms", [])]
        # The names of rows and columns that were taken out of the table, or renamed, on purpose: a report that
        # still has one is read without it. One that has a name the table never had is from a newer table.
        self.retired = [str(n) for n in d.get("retired", [])]
        # Where the framework pins the commit of another repository it installs: the file, and what finds the commit
        # in it. The dashboard is as of that commit for the features kept there, and a change of it is a lead.
        self.pins = {str(k): {"file": str(v["file"]), "match": str(v["match"])} for k, v in d.get("pins", {}).items()}
        if any(not k or k not in self.repos or re.compile(v["match"]).groups != 1 for k, v in self.pins.items()):
            raise Unreadable("%s: a pin is of a repository the dashboard has beside the framework's, and its `match` "
                             "has one group, the commit" % self.where)
        for what, items in (("platform", self.platforms), ("model", self.models), ("feature", self.features)):
            ids = [i["id"] for i in items]
            names = [i["name"].lower() for i in items]
            if not items or len(set(ids)) != len(ids) or len(set(names)) != len(names):
                raise Unreadable("%s: every %s has an id and a name of its own, and there is at least one" % (self.where, what))
        grouped = [f for g in self.groups for f in g["features"]]
        if sorted(grouped) != sorted(f["id"] for f in self.features):
            raise Unreadable("%s: every feature is in exactly one group" % self.where)
        if any(f.get("repo", "") not in self.repos for f in self.features):
            raise Unreadable("%s: a feature names a repository the dashboard does not have" % self.where)
        self.model_re = {m["id"]: phrases(m.get("aliases", [])) for m in self.models}
        self.model_not = {m["id"]: phrases(m.get("not", [])) for m in self.models}
        boundaries = [a for m in self.models for a in m.get("aliases", []) + m.get("scope", {}).get("names", [])]
        self.model_scopes = {}
        for m in self.models:
            if scope := m.get("scope"):
                names, qualifiers = phrases(scope["names"]), phrases(scope["with"])
                if not names or not qualifiers:
                    raise Unreadable("%s: a model scope needs names and qualifiers" % self.where)
                self.model_scopes[m["id"]] = (names, qualifiers, phrases(boundaries + scope.get("until", [])))
        self.checkpoint_re = phrases(sorted({s for m in self.models for s in (m["name"], m.get("checked_as", "")) if "/" in s}))
        self.feature_re = {f["id"]: phrases(f.get("keywords", [])) for f in self.features}
        self.platform_re = {p["id"]: phrases(p.get("keywords", [])) for p in self.platforms}
        # pulls: when the pull requests were last read. commits: the commit of each repository that was read up to,
        # and commits_at when that was, where it is not the same time (a scan without a checkout reads no commit).
        # at: when the scan made this dashboard. A scan that could not read GitHub leaves `pulls` where it was, so
        # that what it did not read is read again, and its dashboard is the newer one all the same.
        self.as_of = {"pulls": str(d["as_of"]["pulls"]), "commits": dict(d["as_of"].get("commits", {})),
                      **({k: str(d["as_of"][k]) for k in ("commits_at", "at") if d["as_of"].get(k)})}
        self.cells = {}
        known = {(m["id"], p["id"], f["id"]) for m in self.models for p in self.platforms for f in self.features}
        for m, rows in d.get("cells", {}).items():
            for p, row in rows.items():
                for f, entries in row.items():
                    if (m, p, f) not in known:
                        raise Unreadable("%s has a cell for %s / %s / %s, which it does not define" % (self.where, m, p, f))
                    try:
                        cell = normalize([parse_entry(e, self.repos) for e in entries])
                    except Unreadable as e:
                        raise Unreadable("%s, %s / %s / %s: %s" % (self.where, m, p, f, e))
                    if cell:
                        self.cells[(m, p, f)] = cell

    # -- lookups --
    def keys(self):
        """Every cell's key, a model's rows together and the features in the order of their groups."""
        order = [f for g in self.groups for f in g["features"]]
        return [(m["id"], p["id"], f) for m in self.models for p in self.platforms for f in order]

    def cell(self, key) -> list:
        return self.cells.get(tuple(key), [])

    def put(self, key, entries: list) -> None:
        if entries:
            self.cells[tuple(key)] = entries
        else:
            self.cells.pop(tuple(key), None)

    def named(self, what: str, word: str) -> dict:
        """The model, platform or feature a command names, by its id or its name, in any case."""
        items = {"model": self.models, "platform": self.platforms, "feature": self.features}[what]
        w = word.strip().lower()
        for i in items:
            if w in (i["id"].lower(), i["name"].lower()):
                return i
        raise Unreadable("the dashboard has no %s %r; it has: %s" % (what, word, ", ".join(i["name"] for i in items)))

    def name(self, what: str, ident: str) -> str:
        items = {"model": self.models, "platform": self.platforms, "feature": self.features}[what]
        return next(i["name"] for i in items if i["id"] == ident)

    def repo_of(self, e: dict) -> str:
        return self.repos[e.get("repo", "")]

    def url(self, e: dict) -> str:
        return "%s/%s/%s" % (LINKS, self.repo_of(e), "pull/%d" % e["number"] if "number" in e else "commit/%s" % e["sha"])

    def linked(self, e: dict) -> str:
        return "[%s](%s)" % (ref(e), self.url(e))

    def counts(self, cells: dict | None = None) -> dict:
        cells = self.cells if cells is None else cells
        out = {p["id"]: dict.fromkeys(STATUSES, 0) for p in self.platforms}
        for m, p, f in self.keys():
            s = status(cells.get((m, p, f), []))
            if s != "na":
                out[p][s] += 1
        return out

    # -- as JSON --
    def definition(self) -> dict:
        return {"schema": 1, "source": self.source, "as_of": self.as_of, "repos": self.repos, "pins": self.pins,
                "platforms": self.platforms, "other_platforms": self.other_platforms, "retired": self.retired, "models": self.models,
                "groups": self.groups, "features": self.features}

    def cells_json(self, cells: dict | None = None) -> dict:
        cells = self.cells if cells is None else cells
        out = {}
        for key in self.keys():
            if cells.get(key):
                m, p, f = key
                out.setdefault(m, {}).setdefault(p, {})[f] = [entry_text(e) for e in cells[key]]
        return out

    def cells_from(self, d: dict) -> dict:
        return {(m, p, f): normalize([parse_entry(e, self.repos) for e in entries])
                for m, rows in d.items() for p, row in rows.items() for f, entries in row.items() if entries}


def load_store(path=STORE, where: str = "") -> Dashboard:
    """The table in a file. `where`: what to call it, when its path says nothing of it (the table on main, in a copy)."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Unreadable("%s cannot be read: %s" % (where or path, e))
    return Dashboard(d, where or str(path))


def store_text(dash: Dashboard) -> str:
    """knowledge/model_support.json as it is kept: a platform, a model, a group, a feature and a cell on a line each,
    so that a change to one cell is a change to one line."""
    j = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731
    d = dash.definition()
    lines = ["{"] + [' "%s": %s,' % (k, j(d[k])) for k in ("schema", "source", "as_of", "repos", "pins", "other_platforms", "retired")]
    for k in ("platforms", "models", "groups", "features"):
        lines += [' "%s": [' % k, ",\n".join("  " + j(i) for i in d[k]), " ],"]
    lines.append(' "cells": {')
    models = []
    for m, rows in dash.cells_json().items():
        parts = []
        for p, row in rows.items():
            parts.append("   %s: {\n%s\n   }" % (j(p), ",\n".join("    %s: %s" % (j(f), j(cell)) for f, cell in row.items())))
        models.append("  %s: {\n%s\n  }" % (j(m), ",\n".join(parts)))
    lines += [",\n".join(models), " }", "}"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# The dashboard in a report: written, and read back
# ---------------------------------------------------------------------------
def row_label(dash: Dashboard, model: dict, platform: dict) -> str:
    return "**%s**" % model["name"] if platform is dash.platforms[0] else "↳ %s" % platform["name"]


def read_report(text: str, dash: Dashboard, strict: bool = True) -> dict:
    """The dashboard a report carries: its cells, when it was read, and what of it this definition does not have: a
    row, a column or a repository that was retired (`skipped`), and one it never had (`unknown`), which a newer
    table wrote. strict: it must be whole and nothing more, every cell of the definition in it, as a report to share
    has it. Not strict: a row or a column the report lacks is left out, as for a report written before the
    definition grew. Either way it is no dashboard to read when it has a row twice in a table (a model's own row is
    gone, and the row under it would pass for the model's before), or fewer cells than it says it was written with,
    or does not say with how many: whether it is whole could not be told."""
    block = BLOCK.search(text or "")
    if not block:
        raise Unreadable("it has no %s: the block from `%s -->` to `%s`" % (NAME, OPEN, CLOSE))
    attrs = dict(_ATTR.findall(block.group("attrs")))
    pulls, commits_at, written, made = attrs.pop("pulls", ""), attrs.pop("commits_at", ""), attrs.pop("cells", ""), attrs.pop("at", "")
    if not _STAMP.fullmatch(pulls):
        raise Unreadable("its %s is not filled in: the opening marker does not say when it was read (pulls=<UTC time>)" % NAME)
    features = {f["name"].lower(): f["id"] for f in dash.features}
    models = {m["name"].lower(): m for m in dash.models}
    platforms = {p["name"].lower(): p for p in dash.platforms}
    retired = {n.lower() for n in dash.retired}
    cells, seen, skipped, unknown, total = {}, set(), [], [], 0
    columns, model, rows = None, None, set()

    def left_out(what: str, name: str) -> None:
        if strict:
            raise Unreadable("its %s has a %s the dashboard does not: %s" % (NAME, what, name))
        into, item = skipped if name.lower() in retired else unknown, "%s %s" % (what, name)
        if item not in into:
            into.append(item)

    for line in block.group("body").splitlines():
        if not line.startswith("|"):
            columns = None
            continue
        row = [c.strip() for c in re.sub(r"\|\s*$", "", line[1:]).split("|")]  # the outer pipes only: an empty cell is a cell
        if columns is None:
            # Only a table that opens with a Model column is the matrix; the counts and the changes are for readers.
            columns, model, rows = ([features.get(c.lower(), "") for c in row[1:]] if row[0] == "Model" else []), None, set()
            for c, f in zip(row[1:], columns):
                if not f:
                    left_out("column", c)
            continue
        if not columns or set(row[0]) <= set("-: "):
            continue
        total += len(row) - 1
        label = row[0].replace("**", "").strip()
        if label.startswith("↳"):
            platform = platforms.get(label[1:].strip().lower())
            if model is not None and platform is None:  # under a model's row that is left out, its other rows go with it
                left_out("row", label[1:].strip())
        else:
            model, platform = models.get(label.lower()), dash.platforms[0]
            if model is None:
                left_out("row", label)
        if model is None or platform is None:
            continue
        if (model["id"], platform["id"]) in rows:
            raise Unreadable("its %s has the row of %s on %s twice in one table: a row before it is gone" % (
                NAME, model["name"], platform["name"]))
        rows.add((model["id"], platform["id"]))
        if len(row) != len(columns) + 1:
            raise Unreadable("its %s has a row of %d cells under %d columns: %s" % (NAME, len(row) - 1, len(columns), row[0]))
        for f, text_ in zip(columns, row[1:]):
            if not f:
                continue
            key = (model["id"], platform["id"], f)
            foreign = None if strict else []
            try:
                cell = parse_cell(text_, dash.repos, foreign)
            except Unreadable as e:
                raise Unreadable("its %s, %s / %s / %s: %s" % (NAME, model["name"], platform["name"], dash.name("feature", f), e))
            for repo in foreign or []:  # a pull request of a repository this table does not have: a newer table's
                left_out("repository", repo)
            if key in seen:
                raise Unreadable("its %s has the cell of %s / %s / %s twice: a column is under another's name" % (
                    NAME, model["name"], platform["name"], dash.name("feature", f)))
            seen.add(key)
            if cell:
                cells[key] = cell
    missing = [k for k in dash.keys() if k not in seen]
    # With nothing this table knows but names it never had (which only a reading that is not strict gets to): a
    # newer table's, whole for all that is known here, and the caller's to stop for (start), not a damaged report
    # to pass over for an older one.
    if (not seen and not unknown) or (strict and missing):
        m, p, f = (missing or dash.keys())[0]
        raise Unreadable("its %s lacks %d of the dashboard's %d cells, %s / %s / %s among them" % (
            NAME, len(missing), len(dash.keys()), dash.name("model", m), dash.name("platform", p), dash.name("feature", f)))
    if not re.fullmatch(r"[0-9]+", written):  # not isdigit(): ² is a digit to it, and no number to int()
        raise Unreadable("its %s does not say how many cells it was written with (cells=<n> in the opening marker): whether "
                         "rows or columns of it are gone cannot be told" % NAME)
    if total < int(written):
        raise Unreadable("its %s holds %d of the %d cells it was written with: rows or columns of it are gone" % (
            NAME, total, int(written)))
    leads = {}
    carried = _LEADS.search(block.group("body"))
    for item in carried.group(1).split(";") if carried else []:
        name, _, keys = item.strip().rpartition("=")
        leads[name or item.strip()] = [tuple(k.split("/")) for k in keys.split(",") if name and k.count("/") == 2]
    # A commit is given to git as it is read here: only what is a commit's hash, of a repository of the dashboard's.
    commits = {r: sha for r, sha in attrs.items() if r in dash.repos.values() and _SHA.fullmatch(sha)}
    as_of = {"pulls": pulls, "commits": commits, **({"commits_at": commits_at} if _STAMP.fullmatch(commits_at) else {}),
             **({"at": made} if _STAMP.fullmatch(made) else {})}
    return {"cells": cells, "seen": seen, "as_of": as_of, "skipped": skipped, "unknown": unknown,
            "leads": {k: v for k, v in leads.items() if k}}


def problem(text: str, store=STORE) -> str:
    """Why a report cannot be shared for its dashboard, '' when it carries one that reads back whole."""
    try:
        read_report(text, load_store(store))
    except Unreadable as e:
        return str(e)
    return ""


def changes(state: dict, dash: Dashboard) -> list:
    """The cells that differ from the dashboard the scan started from, each with what the scan recorded for it: what
    became of its pull requests (`moved`, by their reference), what a reader said of it last (`why`), and whether a
    pull request that merged still waits for a reader to confirm on main what its merge was taken to mean."""
    base = dash.cells_from(state.get("base", {}))
    out = []
    for key in dash.keys():
        was, cur = base.get(key, []), dash.cell(key)
        if cell_text(was) != cell_text(cur):
            log = [e for e in state.get("log", []) if (e["model"], e["platform"], e["feature"]) == key]
            read = [e for e in log if e.get("by") == "set"]
            out.append({"key": key, "was": was, "now": cur, "moved": {e["ref"]: e["why"] for e in log if e.get("ref")},
                        "why": read[-1]["why"] if read else "",
                        "unconfirmed": bool(log) and log[-1].get("by") != "set" and any(e.get("confirm") for e in log)})
    return out


def one_line(text: str) -> str:
    """Words for a table's cell: on one line, with no | to end it early."""
    return " ".join(str(text).split()).replace("|", "/")


ZWSP = "\u200b"  # a zero-width space: nothing to see, and what it stands in is no reference to GitHub
# After a letter or a digit an @ is an address and GH- the end of a word. After anything else they are marks: an
# underscore may close an emphasis there, and what follows it then begins a text of its own to GitHub.
_REF = re.compile(r"#(?=\d)|(?<![A-Za-z0-9])GH-(?=\d)|(?<![A-Za-z0-9])@(?=[A-Za-z0-9])", re.I)
_GH = re.compile(r"(?<![A-Za-z0-9])GH-(?=\d)", re.I)  # the one of them that a branch's name may hold (_ENTRY)
_GITHUB = re.compile(r"\b(?:https?://(?:www\.)?|www\.)github\.com/", re.I)  # www. alone is a link to GitHub too


def public(text: str) -> str:
    """Words from outside the dashboard (a pull request's title, a reader's reason, an error) as a line of the report
    gives them, once: on one line, and with nothing that GitHub or the next scan would take for markup of the
    report's own. A title that held the dashboard's closing marker would end the block there, and no report with
    it would read back; one that opened a comment or a <details> would hide the table from whoever reads the issue.
    The report is an issue of InferPilot's repository: there GitHub reads a bare #n or GH-n as that repository's
    own #n, links it and adds a mention to it; owner/repo#n and a link to github.com add one upstream, with every
    report; and an @name notifies its account. So a link to github.com goes through its redirect, as the
    dashboard's own links do, and a #n, a GH-n and an @name get a zero-width space after the mark, which reads the
    same and is none of these to GitHub. That holds wherever the words put them, with nothing spared: in brackets,
    in what they give as code, after a backslash, written as a character reference (the & of one is written out),
    or in a link's own target. Where a link ends is Markdown's to say and not safely guessed here: one whose target
    has a #<digit> or an @name in it is broken at that place, which is the lesser harm."""
    t = _GITHUB.sub(LINKS + "/", one_line(text).replace("&", "&amp;").replace("<", "&lt;").replace("-->", "--&gt;"))
    return _REF.sub(lambda m: m.group(0) + ZWSP, t)


def evidence(change: dict, state: dict, dash: Dashboard, whole: bool = True) -> str:
    """What shows a change: each pull request whose entry the change adds, moves or drops, with its title and what
    became of it, then what a reader recorded for the cell. Not `whole`: the pull requests and what became of them
    alone, without their titles and without the reader's words, for a report that has no room for more."""
    was, cur = {entry_text(e) for e in change["was"]}, {entry_text(e) for e in change["now"]}
    said_, seen = [], set()
    for e in [e for e in change["now"] if entry_text(e) not in was] + [e for e in change["was"] if entry_text(e) not in cur]:
        if e["kind"] in ("refused", "na") or ref(e) in seen:
            continue
        seen.add(ref(e))
        title = (state.get("pulls", {}).get("%s%s" % (dash.repo_of(e), ref(e)[len(e.get("repo", "")):])) or {}).get("title", "")
        what = change["moved"].get(ref(e), "")
        said_.append("%s%s%s" % (dash.linked(e), " " + public(title) if title and whole else "", ": " + what if what else ""))
    if change["why"]:
        said_.append(public(change["why"]) if whole else "" if said_ else "a reader's decision")
    if change["unconfirmed"]:
        said_.append("not confirmed on main")
    return "; ".join(s for s in said_ if s) or "not recorded"


def named(dash: Dashboard, l: dict) -> str:
    """A lead as a line of the report names it: its pull request or commit as a link, like every one in the section.
    (The long lists, of the leads a report drops, name each by its number, which `public` keeps from being a
    reference.)"""
    return l["as"] if l["kind"] in ("check", "revert", "pin") else entry_text(parse_entry(l["as"], dash.repos), dash.linked)


def cell_name(dash: Dashboard, key) -> str:
    """A cell as a line names it: PD · Kimi-K3.1 · AMD."""
    return " · ".join((dash.name("feature", key[2]), dash.name("model", key[0]), dash.name("platform", key[1])))


def changed_rows(changed: list, state: dict, dash: Dashboard, whole: bool = True) -> list:
    """The cells that changed as a table: what each was, what it is now, and what shows it (evidence)."""
    out = ["| Feature | Model | Platform | Was | Now | Evidence |", "|---|---|---|---|---|---|"]
    for c in changed:
        m, p, f = c["key"]
        out.append("| %s | %s | %s | %s | %s | %s |" % (
            dash.name("feature", f), dash.name("model", m), dash.name("platform", p),
            cell_text(c["was"], "; ", dash.linked) or "empty", cell_text(c["now"], "; ", dash.linked) or "empty",
            evidence(c, state, dash, whole=whole)))
    return out


def signed(n: int) -> str:
    return " (%+d)" % n if n else ""


def against(state: dict) -> str:
    """What a scan's changes are counted against, as its report's Summary says it: the previous report, whose
    dashboard the scan started from, or else the repository's table, with the day that one was read."""
    base = state.get("base_from") or "the repository's table"
    day = (state.get("base_as_of") or {}).get("pulls", "")[:10]
    return base if base == "the previous report" or not day else "%s of %s" % (base, day)


def render(state: dict, dash: Dashboard) -> str:
    """Section 5 of the scan log, between the dashboard's two markers: what it is, what changed since the
    dashboard the scan started from, each platform's counts, and the tables, which the next scan reads back. It
    takes BLOCK_MAX characters of the report at most, while the tables leave room for that: the cells that changed
    are given with their evidence whole when that fits, else with their pull requests alone, else by name, else
    by their number. The tables are whole whatever it takes, since the next scan goes on from them, and they grow
    with the pull requests the cells cite: what the section takes is printed (`chars`), and the report's other
    sections have the rest of what an issue holds."""
    block = ""
    for level in (0, 1, 2, 3):
        block = _render(state, dash, level)
        if len(block) <= BLOCK_MAX:
            break
    return block


def _render(state: dict, dash: Dashboard, level: int) -> str:
    """render, with the cells that changed given whole (level 0), short (1), by name (2) or by their number (3)."""
    changed = changes(state, dash)
    marked = {c["key"] for c in changed}
    base_from = state.get("base_from") or "the repository's table"
    commits = dash.as_of.get("commits", {})
    # When the commits were read is written where it is another time than the pull requests': a scan without a
    # checkout reads no commit, and one that could not read GitHub reads commits all the same.
    apart = dash.as_of.get("commits_at") not in (None, "", dash.as_of["pulls"])
    # cells: how many cells the tables below hold. A report that reads back with fewer has lost rows or columns.
    made = dash.as_of.get("at") not in (None, "", dash.as_of["pulls"])  # when the scan made it, where that is another time
    attrs = " ".join(["pulls=%s" % dash.as_of["pulls"]] + (["commits_at=%s" % dash.as_of["commits_at"]] if apart else [])
                     + (["at=%s" % dash.as_of["at"]] if made else [])
                     + ["cells=%d" % len(dash.keys())] + ["%s=%s" % (r, commits[r]) for r in dash.repos.values() if commits.get(r)])
    read_at = ", ".join("%s main `%s`" % (r.split("/")[-1], commits[r][:10]) for r in dash.repos.values() if commits.get(r))
    first = dash.platforms[0]
    # The leads no reader decided go with the report, in a comment the next scan reads, each with the cells of its
    # that are still to decide: none is lost between scans.
    # They take LEADS_MAX characters at most, in the order they are listed in: a lead that names many cells is
    # long, and the count of leads alone does not bound what the report carries. The rest are named and dropped.
    open_leads, crowded, kept = [], [], []
    # First, and whatever it takes of that room: the cells a table got since a report, where what happened to them
    # before that report is still to read (find_leads). They are no lead that a reader could take up by its name.
    grown = state.get("grown")
    if grown:
        kept.append("grown:%s@%s=%s" % (grown["as_of"]["pulls"], grown["as_of"]["commits"].get(dash.repos[""], ""),
                                        ",".join("/".join(k) for k in grown["keys"])))
    for l in undecided(state):
        # A changed check goes with the commits that changed it, and a revert with the commits that revert: the
        # next scan's commits begin after them, and another change to the same check would else be all a reader
        # is shown of it.
        if l["kind"] == "pin":  # with the commit the dashboard was read at and the one pinned
            name = "%s@%s" % (l["ref"], ",".join(l["range"]))
        elif l["kind"] in ("check", "revert"):  # every one of them: LEADS_MAX says what there is no room for, and it is named
            shas = ",".join(c["sha"] for c in l.get("commits", []))
            name = l["ref"] + ("@" + shas if shas else "")
        else:  # main:<entry> for one found as a commit of main (carried_leads)
            name = ("main:" if l.get("landed") else "") + l["as"]
        text = "%s=%s" % (name, ",".join("/".join((c["model"], c["platform"], c["feature"])) for c in l["cells"] if not c.get("decided")))
        if sum(len(k) + 2 for k in kept) + len(text) > LEADS_MAX:
            crowded.append(l)
        else:
            open_leads.append(l)
            kept.append(text)
    carried = "; ".join(kept)
    out = ["%s %s -->" % (OPEN, attrs)] + (["<!-- leads: %s -->" % carried] if carried else []) + [
           "Which sglang features each roadmap model supports, each feature on its own, as %s and the pull requests of "
           "%s show. Nothing is run for it. A model's first row is %s%s." % (
               read_at or "main", spoken(dash.as_of["pulls"]), first.get("is", first["name"]),
               "".join("; `↳ %s` is %s" % (p["name"], p.get("is", p["name"])) for p in dash.platforms[1:])),
           "",
           "`#n`: a merged pull request about this model and feature, or with the test or the recipe that runs it. "
           "`(#n)`: reachable in merged code, and no test or recipe runs it. `open #n`, `draft #n`: a pull request that "
           "is not merged (`into`: its base, when that is not main; `merged #n into`: merged there, not on main). "
           "`closed #n`: closed without merging. %s%s: main refuses it at startup, or the cookbook says it is not "
           "available. %s: does not apply. Empty: nothing found. %s: changed since %s. "
           "`knowledge/model_support.md` in InferPilot's repository says how a cell is read." % (
               "".join("`%s#n`: of %s (`%s@…`: a commit of it that had no pull request). " % (k, v, k)
                       for k, v in dash.repos.items() if k), REFUSED, NA, NEW, base_from),
           ""]
    since = spoken((state.get("base_as_of") or {}).get("pulls", ""))
    out += ["**Progress since %s (%s):** %s." % (since, base_from, "%d cell%s changed" % (
        len(changed), "" if len(changed) == 1 else "s") if changed else "no cell changed"), ""]
    cur, old = dash.counts(), dash.counts(dash.cells_from(state.get("base", {})))
    out += ["| Platform | %s |" % " | ".join(STATUS_NAMES[s] for s in STATUSES), "|---" * (len(STATUSES) + 1) + "|"]
    for p in dash.platforms:
        out.append("| %s | %s |" % (p["name"], " | ".join(
            "%d%s" % (cur[p["id"]][s], signed(cur[p["id"]][s] - old[p["id"]][s])) for s in STATUSES)))
    out.append("")
    if changed and level < 2:
        out += changed_rows(changed, state, dash, whole=level == 0) + [""]
    elif changed and level == 2:
        out += ["Changed: %s." % "; ".join(" · ".join((dash.name("feature", f), dash.name("model", m), dash.name("platform", p)))
                                         for m, p, f in (c["key"] for c in changed)), ""]
    for g in dash.groups:
        names = [dash.name("feature", f) for f in g["features"]]
        out += ["**%s**" % g["title"], "", "| Model | %s |" % " | ".join(names), "|---" * (len(names) + 1) + "|"]
        for m in dash.models:
            for p in dash.platforms:
                row = []
                for f in g["features"]:
                    key = (m["id"], p["id"], f)
                    text = cell_text(dash.cell(key), "<br>", dash.linked)
                    row.append(("%s %s" % (text, NEW)).strip() if key in marked else text)
                out.append("| %s | %s |" % (row_label(dash, m, p), " | ".join(row)))
        out.append("")
    notes = list(state.get("notes", []))
    if changed and level:
        notes.append("%d cells changed, more than a report has room to give with their evidence: they are %s here, "
                     "and the scan's own record has each with what shows it." % (len(changed), (
                         "given with their pull requests alone", "given by name, and marked in the tables",
                         "marked in the tables, and not listed")[level - 1]))
    if crowded:
        notes.append("%d lead%s the report has no room to carry %s dropped: %s%s." % (
            len(crowded), "" if len(crowded) == 1 else "s", "was" if len(crowded) == 1 else "were",
            ", ".join(l["ref"] for l in crowded[:60]), " and %d more" % (len(crowded) - 60) if len(crowded) > 60 else ""))
    if open_leads:
        shown = [named(dash, l) for l in open_leads[:10]]
        notes.append("%d lead%s not decided in this scan and %s over to the next: %s%s." % (
            len(open_leads), " was" if len(open_leads) == 1 else "s were", "goes" if len(open_leads) == 1 else "go",
            ", ".join(shown), " and %d more" % (len(open_leads) - 10) if len(open_leads) > 10 else ""))
    out += ["- %s" % public(n) for n in notes] + ([""] if notes else []) + [CLOSE]
    return "\n".join(out)


def place(report: str, block: str) -> str:
    """A scan log with the dashboard in it: in place of its block, as the template has one; where the report
    lost the block, under its heading for the dashboard, else as section 5 before the Notes, else at its end."""
    if BLOCK.search(report):
        return BLOCK.sub(lambda _m: block, report, count=1)
    heading = re.search(r"^##[ \t]*(?:\d+\.[ \t]*)?model support dashboard[ \t]*$", report, re.M | re.I)
    if heading:
        rest = re.search(r"^## ", report[heading.end():], re.M)
        end = heading.end() + rest.start() if rest else len(report)
        return "%s\n\n%s\n\n%s" % (report[:heading.end()], block, report[end:])
    notes = re.search(r"^## Notes[ \t]*$", report, re.M)
    at = notes.start() if notes else len(report)
    return "%s\n\n## 5. Model support dashboard\n\n%s\n\n%s" % (report[:at].rstrip("\n"), block, report[at:])


def summary(state: dict, dash: Dashboard) -> dict:
    """What a scan's dashboard comes to, for the report's Summary and the run's record: the cells that changed, since
    what, and each platform's counts."""
    leads = state.get("leads", [])
    return {"changed": len(changes(state, dash)), "since": against(state), "counts": dash.counts(), "pulls": dash.as_of["pulls"],
            "leads": {"listed": len(leads), "decided": len(leads) - len(undecided(state)), "carried": len(undecided(state))},
            "notes": state.get("notes", [])}


# ---------------------------------------------------------------------------
# A scan's dashboard: where it starts, what GitHub says of its pull requests, what a reader has to decide
# ---------------------------------------------------------------------------
def pull_state(d: dict) -> dict:
    """A pull request as GitHub's API gives it, in the dashboard's words."""
    base = d.get("base") or {}
    # As a cell can hold it (_ENTRY): a name with `;`, a backtick, `|` or `#` in it would read back as something else.
    branch = re.sub(r"[^\w./+-]", "-", base.get("ref", ""))
    default = (base.get("repo") or {}).get("default_branch") or ""
    merged = d.get("merged_at") or ""
    return {"number": d.get("number"), "title": d.get("title", ""),
            "state": "merged" if merged else "closed" if d.get("state") == "closed" else "draft" if d.get("draft") else "open",
            "base": "" if branch == default or (not default and branch == TRUNK) else branch, "branch": branch,
            "at": (merged or d.get("closed_at") or d.get("created_at") or "")[:10]}


def get_pull(repo: str, number: int) -> dict:
    d = gh.request("%s/repos/%s/pulls/%d" % (gh.API, repo, number), retries=2)
    if not isinstance(d, dict) or d.get("number") != number:
        raise ValueError("GitHub gave no pull request for %s#%d" % (repo, number))
    return pull_state(d)


def as_github_has_it(e: dict, pull: dict, pinned: bool = False) -> dict:
    """An entry with the state its pull request has now. Only a reader tells #n from (#n): a merged one keeps which
    it was, and one that was open becomes #n, the pull request that said it brings the combination. `pinned`: it
    is of a repository that the framework pins a commit of. Merged there is not in that commit yet: it becomes
    `merged <repo>#n into <branch>`, which counts as in a pull request, unless the entry has it as on main already,
    which is a reader's word that the pinned commit has it."""
    out = {"kind": pull["state"], "repo": e.get("repo", ""), "number": e["number"]}
    if pull["base"]:
        out["base"] = pull["base"]
    if pull["state"] == "merged" and not pull["base"]:
        if e["kind"] == "reachable":
            out["kind"] = "reachable"
        elif pinned and not on_main(e):
            out["base"] = pull.get("branch") or TRUNK
    return out


def moved(was: dict, cur: dict, pull: dict) -> str:
    """What happened to a pull request between two states of its entry, in a few words."""
    if cur["kind"] in ("merged", "reachable"):
        return "merged%s %s" % (" into %s" % cur["base"] if cur.get("base") else "", pull["at"])
    if cur["kind"] == "closed":
        return "closed without merging %s" % pull["at"]
    if was["kind"] == "closed":
        return "reopened%s" % (" as a draft" if cur["kind"] == "draft" else "")
    if was["kind"] != cur["kind"]:
        return "ready for review" if cur["kind"] == "open" else "back to draft"
    return "now into %s" % (cur.get("base") or "main")


def apply_pulls(dash: Dashboard, state: dict, pulls: dict) -> None:
    """Give every cell that cites one of these pull requests (by its repository's key and its number) the state
    GitHub has for it, and record each cell that changes, once for each pull request that moved. One that merged on
    main becomes #n, and its cell loses a ✗: the pull request said it brings the combination. What its merge was
    taken to mean is for a reader to confirm on main (`confirm`). A cell takes all its states at once, as it was:
    a closed pull request leaves a cell beside one that is open or merged, and one that reopened must not put out
    another that has merged since, before that one's state is given."""
    for key in dash.keys():
        was = dash.cell(key)
        cur, moves = [], []
        for e in was:
            # What the cell has on main stays: a scan found it there, or a reader did, and GitHub gives the branch
            # the pull request itself merged into for good. It is read here again only because another cell still
            # cites it as open.
            pull = pulls.get((e.get("repo", ""), e.get("number"))) if "number" in e and not on_main(e) else None
            new = as_github_has_it(e, pull, e.get("repo", "") in dash.pins) if pull else e
            cur.append(new)
            if entry_text(new) != entry_text(e):
                moves.append((e, new, pull))
        if not moves:
            continue
        landed = any(on_main(new) for _e, new, _pull in moves)
        cur = normalize([e for e in cur if not (landed and e["kind"] == "refused")])
        dash.put(key, cur)
        for e, new, pull in moves:
            # Merged in a repository that main pins a commit of: whether that commit has it is a reader's to confirm too.
            unpinned = new["kind"] == "merged" and not pull["base"] and not on_main(new)
            state["log"].append({"model": key[0], "platform": key[1], "feature": key[2], "was": cell_text(was), "now": cell_text(cur),
                                 "ref": ref(new), "why": moved(e, new, pull) + (", not yet in the commit main pins" if unpinned else ""),
                                 "by": "refresh", "confirm": on_main(new) or unpinned})


def apply_pull(dash: Dashboard, state: dict, repo_key: str, number: int, pull: dict) -> None:
    """apply_pulls, for one pull request."""
    apply_pulls(dash, state, {(repo_key, number): pull})


def cited(dash: Dashboard, kinds=("open", "draft", "closed")) -> list:
    """(repository key, number) of every pull request a cell cites in one of these states, each once."""
    return sorted({(e.get("repo", ""), e["number"]) for cell in dash.cells.values() for e in cell
                   if e["kind"] in kinds and "number" in e})


def refresh_pulls(dash: Dashboard, state: dict, fetch=None) -> bool:
    """The state GitHub has now for every pull request cited as open, draft or closed. False when GitHub could not be
    read for all of them: the rest keep the state they had. The states are read first and given to the cells
    together (apply_pulls)."""
    todo, fetch, got, read = cited(dash), fetch or get_pull, {}, True
    for n, (repo_key, number) in enumerate(todo):
        full = dash.repos[repo_key]
        try:
            pull = fetch(full, number)
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                state["notes"].append("`%s#%d` is not on GitHub any more (HTTP %d): its cells keep it as it was." % (full, number, e.code))
                continue
            state["notes"].append("GitHub could not be read (HTTP %d) for %d of the %d pull requests the dashboard cites as not "
                                  "merged: their cells show them as of %s." % (e.code, len(todo) - n, len(todo),
                                                                               spoken(dash.as_of["pulls"])))
            read = False
            break
        except GITHUB_ERRORS as e:
            state["notes"].append("GitHub could not be read (%s) for %d of the %d pull requests the dashboard cites as not "
                                  "merged: their cells show them as of %s." % (one_line(e) or type(e).__name__, len(todo) - n, len(todo),
                                                                               spoken(dash.as_of["pulls"])))
            read = False
            break
        state["pulls"]["%s#%d" % (full, number)] = got[(repo_key, number)] = pull
    apply_pulls(dash, state, got)
    return read


def git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace",
                          env={**os.environ, "TZ": "UTC"})  # a commit's day is its UTC day, as the report's times are


def lacks(repo_dir: str, commit: str) -> bool:
    """Whether a shallow checkout does not go back to a commit: read since a time instead, it has not every commit
    since, and nothing says which it lacks."""
    return bool(commit) and git(repo_dir, "merge-base", "--is-ancestor", commit, "HEAD").returncode != 0 \
        and git(repo_dir, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"


def commits_since(repo_dir: str, commit: str, since: str) -> list | None:
    """The commits of the checkout's HEAD that the dashboard has not read, newest first, each with the files it
    touches: those after `commit` when HEAD has it, else those since the time. None when the checkout cannot be read."""
    known = bool(commit) and git(repo_dir, "merge-base", "--is-ancestor", commit, "HEAD").returncode == 0
    rev = ["%s..HEAD" % commit] if known else ["--since=%s" % since]
    log = git(repo_dir, "log", "--no-merges", "--name-only", "--date=format-local:%Y-%m-%d", "--format=%x1e%H%x1f%cd%x1f%s", *rev)
    if log.returncode != 0:
        return None
    out = []
    for rec in log.stdout.split("\x1e"):
        head, _, files = rec.partition("\n")
        parts = head.split("\x1f")
        if len(parts) >= 3:
            out.append({"sha": parts[0], "date": parts[1], "subject": "\x1f".join(parts[2:]).strip(),
                        "files": [f for f in files.splitlines() if f.strip()]})
    return out


def opened_since(repo: str, since: str, fetch=None) -> tuple:
    """The pull requests of a repository opened since a time, in whatever state they are now, newest first, each as
    the repository's issues list it (its number, title, state, whether it is a draft, and under `pull_request` when
    it merged), and whether the listing reached that time within MAX_PAGES pages. One opened and merged since is
    among them: merged into another branch than main, no commit of main has it. Read from the repository's issues,
    which list its pull requests at a quarter of the size the pull requests' own listing has; what that leaves out,
    the base branch, is read for the few that become leads."""
    out, fetch = [], fetch or gh.request
    for page in range(1, MAX_PAGES + 1):
        batch = fetch("%s/repos/%s/issues?state=all&sort=created&direction=desc&per_page=100&page=%d" % (gh.API, repo, page), retries=2)
        if not isinstance(batch, list) or not all(isinstance(p, dict) and isinstance(p.get("number"), int) for p in batch):
            raise ValueError("GitHub listed no pull requests for %s" % repo)
        out += [p for p in batch if "pull_request" in p and (p.get("created_at") or "") >= since]
        if len(batch) < 100 or any((p.get("created_at") or "") < since for p in batch):
            return out, True
    return out, False


def said(patterns: dict, ids: list, title: str, files=(), but=None) -> tuple:
    """Of these models, features or platforms, those a title names, and those it or a file's path names. `but`: the
    words that name another thing (a model's sibling of almost the same name). They are taken out of the text
    first: a title that names the sibling alone names nothing here, and one that names both names the model."""
    def found(i, text):
        if but and but.get(i):
            text = but[i].sub(" ", text)
        return bool(patterns[i]) and bool(patterns[i].search(text))

    in_title = [i for i in ids if found(i, title)]
    return in_title, [i for i in ids if i in in_title or any(found(i, f) for f in files)]


def model_mentions(dash: Dashboard, text: str) -> set:
    """Resolve a family prefix qualified later in the same title or path, without borrowing a sibling's
    qualifier. Remove only the resolved family mention before looking for the other rows' aliases."""
    found, spans = set(), []
    for model, (names, qualifiers, boundary) in dash.model_scopes.items():
        for name in names.finditer(text):
            end = boundary.search(text, name.end())
            if qualifiers.search(text, name.end(), end.start() if end else len(text)):
                found.add(model)
                spans.append(name.span())
    if spans:
        rest = list(text)
        for a, b in spans:
            rest[a:b] = " " * (b - a)
        text = "".join(rest)
    found.update(said(dash.model_re, list(dash.model_re), text, but=dash.model_not)[0])
    return found


def elsewhere(dash: Dashboard, title: str) -> bool:
    """Whether a title is tagged for a platform the dashboard has no row for ([NPU], [XPU])."""
    tags = _TAGS.match(title)
    return bool(tags) and bool({t.strip().lower() for t in re.findall(r"\[([^\]]+)\]", tags.group(1))} & set(dash.other_platforms))


def names(dash: Dashboard, title: str, files=(), repo_key: str = "") -> dict:
    """The cells a title, and with it the files of its commit, may be about: the models and the features it names,
    of which the title itself names one at least, and the platforms: those its words name, else the first, and with
    it any other whose words a file's path has. A feature kept in another repository is named by every title there,
    on every platform. A title tagged for a platform the dashboard has no row for is about none."""
    if elsewhere(dash, title):
        return {}
    features = [f["id"] for f in dash.features if f.get("repo", "") == repo_key]
    models = model_mentions(dash, title)
    said_f, any_f = said(dash.feature_re, features, title, files)
    if repo_key:
        said_f = any_f = features
    if models and any_f:
        features = any_f
    elif said_f:
        models = {m for f in files for m in model_mentions(dash, f)}
        features = said_f
    else:
        return {}
    if not models:
        return {}
    # In a title the owner in a known checkpoint ID (amd/...) is not a hardware tag. Repository paths,
    # e.g. test/registered/amd/, are real platform evidence and are still read as written.
    platform_title = dash.checkpoint_re.sub(lambda m: m[0].partition("/")[2], title) if dash.checkpoint_re else title
    said_p, any_p = said(dash.platform_re, [p["id"] for p in dash.platforms[1:]], platform_title, files)
    platforms = [p["id"] for p in dash.platforms] if repo_key else said_p or [dash.platforms[0]["id"]] + any_p
    return {"models": [m for m in dash.model_re if m in models], "features": features, "platforms": platforms}


def cell_of(dash: Dashboard, key) -> dict:
    return {"model": key[0], "platform": key[1], "feature": key[2], "cell": cell_text(dash.cell(key))}


def still_open(dash: Dashboard, keys, entry: dict | None = None) -> list:
    """Of these cells, those a pull request or commit could still change: not supported yet, and not citing it. A
    cell that cites a pull request as open, or as merged into another branch, does not cite its commit on main:
    the same number in a commit of main is news for that cell."""
    out = []
    for key in keys:
        cell = dash.cell(key)
        cites = entry is not None and any(e["kind"] not in ("refused", "na") and ref(e) == ref(entry)
                                          and (on_main(e) or not on_main(entry)) for e in cell)
        if status(cell) not in ("supported", "na") and not cites:
            out.append(cell_of(dash, key))
    return out


def open_cells(dash: Dashboard, hit: dict, entry: dict) -> list:
    """The cells a title names (names) that its pull request or commit could still change."""
    return still_open(dash, [k for k in dash.keys() if k[0] in hit.get("models", ()) and k[1] in hit.get("platforms", ())
                             and k[2] in hit.get("features", ())], entry)


def refused_cells(dash: Dashboard, feature: str) -> list:
    return [cell_of(dash, k) for k in dash.keys() if k[2] == feature and any(e["kind"] == "refused" for e in dash.cell(k))]


def lead(dash: Dashboard, kind: str, entry: dict, title: str, date: str, cells: list, landed: bool = False) -> dict:
    """A lead: `ref` names its pull request or commit, `as` gives it with its state, `cells` are what it may change.
    `landed`: it was found as a commit of main, in the checkout. That is the one evidence which stands against
    the base GitHub gives its pull request: a listing that says a pull request merged does not say into what."""
    return {"kind": kind, "ref": ref(entry), "as": entry_text(entry), "title": title, "date": date, "url": dash.url(entry), "cells": cells,
            **({"landed": True} if landed else {})}


def check_lead(dash: Dashboard, feature: dict, title: str, date: str = "", commits=(), models=None) -> dict:
    """A lead for the cells of a feature that main refuses, on every platform, and of `models` alone when given:
    `title` says what became of its startup checks, `files` where they are, `commits` what changed them (each with
    its hash, its subject and the files of those it touched)."""
    return {"kind": "check", "ref": "check:%s" % feature["id"], "as": "the startup checks of %s" % feature["name"], "title": title,
            "date": date, "url": "", "files": list(feature.get("checks", [])), "commits": list(commits),
            "cells": [c for c in refused_cells(dash, feature["id"]) if models is None or c["model"] in models]}


def revert_lead(dash: Dashboard, number: int, title: str, date: str = "", commits=()) -> dict:
    """A lead for the cells that cite a pull request of the framework as merged on main, which a commit of main
    reverts: the one lead a supported cell gets, since nothing else reads such a cell again. `commits`: what
    reverts it, each with its hash and its subject."""
    cells = [cell_of(dash, k) for k in dash.keys()
             if any(e.get("number") == number and not e.get("repo") and on_main(e) for e in dash.cell(k))]
    return {"kind": "revert", "ref": "revert:#%d" % number, "as": "the revert of #%d" % number, "title": title, "date": date,
            "url": "", "files": [], "commits": list(commits), "cells": cells}


def pinned(repo_dir: str, pin: dict) -> str:
    """The commit of another repository that the framework's checkout pins at its head: what the pin's `match` finds
    in its `file`; '' when it cannot be read there."""
    shown = git(repo_dir, "show", "HEAD:%s" % pin["file"])
    found = re.search(pin["match"], shown.stdout) if shown.returncode == 0 else None
    return found.group(1) if found else ""


PIN_STEPS = 6  # commits of a pinned repository a lead keeps: the one the dashboard was read at, and the last pins


def pin_lead(dash: Dashboard, key: str, pins: list, date: str = "", earlier: bool = False) -> dict:
    """A lead for every cell of the features kept in another repository, the supported ones too: the framework pins
    another commit of it than the dashboard was read at, and what that repository got or lost in between is in no
    commit of the framework's. `range`: the commit it was read at, then each commit pinned since, the last one now.
    Each step is kept, PIN_STEPS commits at most: a pin that goes back where it was has taken back what a reader
    took from the step before, and from the first commit to the last there would be nothing to compare."""
    full, features = dash.repos[key], {f["id"] for f in dash.features if f.get("repo", "") == key}
    pins = [pins[0]] + pins[1:][-(PIN_STEPS - 1):]
    steps = [(a, b) for a, b in zip(pins, pins[1:]) if a and a != b]
    return {"kind": "pin", "ref": "pin:%s" % key, "as": "the commit of %s that %s pins" % (full, dash.repos[""]),
            "title": "%s %s, where the dashboard was read at %s%s" % (
                "pinned before this scan, and no scan has read it since:" if earlier else "now", pins[-1][:10], pins[0][:10] or "none",
                ", by way of %s" % ", ".join(c[:10] for c in pins[1:-1]) if len(pins) > 2 else ""),
            "date": date, "url": "%s/%s/compare/%s...%s" % (LINKS, full, steps[-1][0][:10], steps[-1][1][:10]) if steps else "",
            "compare": ["https://github.com/%s/compare/%s...%s" % (full, a[:10], b[:10]) for a, b in steps],
            "files": [dash.pins[key]["file"]], "range": pins,
            "cells": [cell_of(dash, k) for k in dash.keys() if k[2] in features and status(dash.cell(k)) != "na"]}


def commit_leads(dash: Dashboard, commits: list) -> list:
    """The leads among merged commits. `merged`: a commit whose subject and files name a model and a feature of a
    cell that is not supported yet. `check`: the commits to a file that holds a feature's startup checks whose
    subject names the feature, for the cells of the feature that main refuses, on every platform: those of the
    models the subject names, and every model's when it names none. Such a file changes for other reasons every
    day. A check is every platform's: the `merged` lead of the same commit goes by its title and files, and lists
    the first platform's cell alone unless they name another, and none where that cell is supported already. A
    model that only a file's name suggests does not count as named: the hook of one model holds every row's checks.
    `revert`: the commits whose subject begins with Revert and names a pull request that a cell cites as merged on
    main, for those cells: main may not have what the cell says it has."""
    leads, checks, reverts = [], {}, {}
    for c in commits:
        pr = _PR.search(c["subject"])
        entry = {"kind": "merged", "repo": "", "number": int(pr.group(1))} if pr else {"kind": "merged", "repo": "", "sha": c["sha"][:10]}
        cells = open_cells(dash, names(dash, c["subject"], c["files"]), entry)
        if cells:
            leads.append(lead(dash, "merged", entry, c["subject"], c["date"], cells, landed=True))
        if _REVERT.match(c["subject"]):  # the pull requests its subject quotes; the one at its end is its own
            for n in dict.fromkeys(int(n) for n in re.findall(r"#(\d+)", c["subject"][:pr.start()] if pr else c["subject"])):
                reverts.setdefault(n, []).append(c)
        if elsewhere(dash, c["subject"]):
            continue
        about = model_mentions(dash, c["subject"])
        for f in dash.features:
            if set(c["files"]) & set(f.get("checks", [])) and said(dash.feature_re, [f["id"]], c["subject"])[0]:
                checks.setdefault(f["id"], []).append((c, about))
    for f in dash.features:
        touched = checks.get(f["id"], [])
        if not touched:
            continue
        about = None if any(not ms for _c, ms in touched) else {m for _c, ms in touched for m in ms}
        found = check_lead(dash, f, "changed since the dashboard was last read", touched[0][0]["date"], [
            {"sha": c["sha"][:10], "subject": c["subject"], "files": sorted(set(c["files"]) & set(f["checks"]))} for c, _ms in touched],
            about)
        if found["cells"]:
            leads.append(found)
    for number, by in reverts.items():
        found = revert_lead(dash, number, by[0]["subject"], by[0]["date"],
                            [{"sha": c["sha"][:10], "subject": c["subject"], "files": []} for c in by])
        if found["cells"]:
            leads.append(found)
    return leads


def opened_leads(dash: Dashboard, state: dict, listing=None, pull_of=None) -> tuple:
    """The leads among the pull requests opened since the dashboard was read, in each of its repositories: those
    still open, and those merged since, into main or into another branch. Whether GitHub listed them all."""
    leads, read, pull_of = [], True, pull_of or get_pull
    for repo_key, full in dash.repos.items():
        try:
            pulls, whole = opened_since(full, dash.as_of["pulls"], listing)
        except GITHUB_ERRORS as e:
            state["notes"].append("GitHub could not be read (%s) for the pull requests opened in %s since %s: none of them was "
                                  "looked at for the dashboard." % (one_line(e) or type(e).__name__, full, spoken(dash.as_of["pulls"])))
            read = False
            continue
        if not whole:  # the older ones were not listed: the time the dashboard was read at must not pass them by
            state["notes"].append("%s lists more than %d issues and pull requests opened since %s, and only the newest were "
                                  "looked at for the dashboard: it keeps that time as the one it was read at, and the next scan "
                                  "lists them again." % (full, MAX_PAGES * 100, spoken(dash.as_of["pulls"])))
            read = False
        for p in pulls:
            merged = bool((p.get("pull_request") or {}).get("merged_at"))
            if p.get("state") == "closed" and not merged:
                continue  # opened and closed without merging since: it brings nothing
            entry = {"kind": "merged" if merged else "draft" if p.get("draft") else "open", "repo": repo_key, "number": p["number"]}
            hit = names(dash, p.get("title", ""), (), repo_key)
            if not open_cells(dash, hit, entry):
                continue
            # As the listing has it, which does not give its base branch (`partial`): good for its title, and no
            # state to give an entry.
            pull = {"number": p["number"], "title": p.get("title", ""), "state": entry["kind"], "base": "",
                    "at": (p.get("created_at") or "")[:10], "partial": True}
            try:  # the pull request itself, for its base; without it the lead still stands
                if pull_of:
                    pull = pull_of(full, p["number"])
                    # (as open, whatever the listing said: no reader has said that a pinned commit has it)
                    entry = as_github_has_it({**entry, "kind": "open"}, pull, repo_key in dash.pins)
            except GITHUB_ERRORS:
                pull_of = None  # GitHub does not answer: the others are not asked for, each would wait in turn
            # The cells with its base known: the listing gives a merged one as if on main, and one that merged into
            # another branch is no news for a cell that cites it there already.
            cells = open_cells(dash, hit, entry)
            if not cells:
                continue
            state["pulls"]["%s#%d" % (full, p["number"])] = pull
            leads.append(lead(dash, "opened", entry, pull["title"], (p.get("created_at") or "")[:10], cells))
    return leads, read


def carried_leads(dash: Dashboard, state: dict, carried: dict, github: bool = True, pull_of=None) -> list:
    """The leads an earlier scan listed and did not decide, which its report carried here, for the cells of theirs
    that are still open. A pull request among them takes the state GitHub has now; one that closed is no lead.
    A changed check and a revert come with the cells they were carried for, where the report gives them (one from
    before does not: all the cells they have now)."""
    out, pull_of, known = [], pull_of or get_pull, set(dash.keys())
    earlier = "listed by an earlier scan, which did not decide it"

    def kept(found: dict, keys: list) -> dict:
        if keys:
            found["cells"] = [c for c in found["cells"] if (c["model"], c["platform"], c["feature"]) in set(keys)]
        return found

    for name, keys in carried.items():
        if name.startswith("check:"):  # check:<feature>, or check:<feature>@<commit>,<commit> with what changed it
            ident, _, shas = name[len("check:"):].partition("@")
            feature = [f for f in dash.features if f["id"] == ident]
            found = kept(check_lead(dash, feature[0], "changed before this scan, and no scan has read them since", "", [
                {"sha": s, "subject": earlier, "files": list(feature[0].get("checks", []))}
                for s in shas.split(",") if _SHA.fullmatch(s)]), keys) if feature else None
            if found and found["cells"]:
                out.append(found)
            continue
        if name.startswith("revert:"):  # revert:#<n>@<commit>,<commit>: the cells that still cite #n as merged on main
            ident, _, shas = name[len("revert:"):].partition("@")
            found = kept(revert_lead(dash, int(ident[1:]), "reverted before this scan, and no scan has read main for it since", "", [
                {"sha": s, "subject": earlier, "files": []} for s in shas.split(",") if _SHA.fullmatch(s)]), keys) \
                if re.fullmatch(r"#\d+", ident) else None
            if found and found["cells"]:
                out.append(found)
            continue
        if name.startswith("pin:"):  # pin:<repository>@<commit it was read at>,<commit pinned>[,<commit pinned after it> ...]
            key, _, shas = name[len("pin:"):].partition("@")
            pins = shas.split(",")
            found = kept(pin_lead(dash, key, pins, "", earlier=True), keys) \
                if key in dash.pins and len(pins) > 1 and all(_SHA.fullmatch(c) for c in pins[1:]) and (not pins[0] or _SHA.fullmatch(pins[0])) \
                else None
            if found and found["cells"]:
                out.append(found)
            continue
        # main:<entry>: found as a commit of main, in a checkout. It stays on main: GitHub gives the branch the pull
        # request itself merged into, which for one that reached main with its side branch is that branch for good,
        # and a cell that cites it there would else pass for one that has seen the commit. Any other entry takes
        # GitHub's word, base included: a listing that said it merged did not say into what.
        landed = name.startswith("main:")
        try:
            entry = parse_entry(name[len("main:"):] if landed else name, dash.repos)
        except Unreadable:
            continue
        landed = landed and on_main(entry)
        title, date = "", ""
        if "number" in entry and github:
            try:
                pull = pull_of(dash.repo_of(entry), entry["number"])
                state["pulls"]["%s#%d" % (dash.repo_of(entry), entry["number"])] = pull
                title, date = pull["title"], pull["at"]
                if not landed:
                    entry = as_github_has_it(entry, pull, entry.get("repo", "") in dash.pins)
            except GITHUB_ERRORS:
                github = False  # the others keep the state the report gave them: each would wait in turn
        cells = still_open(dash, [k for k in keys if k in known], entry)
        if cells and entry["kind"] != "closed":
            out.append(lead(dash, "carried", entry, title or earlier, date, cells, landed))
    return out


def find_leads(dash: Dashboard, state: dict, repo_dir: str = "", github: bool = True, listing=None, pull_of=None,
               at: str = "") -> bool:
    """What only a reader can decide (state["leads"]): pull requests opened and commits merged since the dashboard
    was read whose title names a model and a feature of a cell that is not supported yet, features with a refused
    cell whose startup checks changed, pull requests a cell cites as merged that a commit reverts, and the leads an
    earlier scan left undecided. A scan is given MAX_LEADS of them, the rest stay for the next (`later`), and a
    dashboard keeps KEPT_LEADS. False when GitHub could not be read for the pull requests opened since, or did not
    list them all. `at`: the time this reading began, which the commits are as of once the checkout was read: a
    checkout that lacks the commit the dashboard was read up to is read since that time, and not since the pull
    requests', which a scan without a checkout moves on alone. A shallow one that lacks it moves nothing on."""
    leads, by_ref, read = [], {}, True

    def add(found: list) -> None:
        """A lead once for a pull request, a commit, a check or a revert. Found again, it lists the cells of both: a
        lead the report carried for one platform's cell is not lost because its pull request, merged since under a
        title that names another platform's, is found again for that one alone."""
        for l in found:
            known = by_ref.setdefault(l["ref"], l)
            if known is l:
                leads.append(l)
                continue
            have = {(c["model"], c["platform"], c["feature"]) for c in known["cells"]}
            known["cells"] += [c for c in l["cells"] if (c["model"], c["platform"], c["feature"]) not in have]
            if l.get("landed") and not known.get("landed"):  # found on main as well: it is on main
                known.update(landed=True, url=l["url"], **{"as": l["as"]})
            if l.get("commits"):  # a check that changed, or a revert, before and again: the commits of both, the newer first
                known.setdefault("commits", []).extend(
                    c for c in l["commits"] if c["sha"] not in {k["sha"] for k in known.get("commits", [])})
            if l.get("range") and known.get("range"):  # a pin that moved before and again: each step, from the first
                earlier, later = l["range"], known["range"]
                again = pin_lead(dash, known["ref"][len("pin:"):], earlier + later[earlier[-1] == later[0]:], known["date"])
                known.update({k: again[k] for k in ("title", "url", "compare", "range")})

    main = dash.repos[""]
    commits, partial = None, False
    if repo_dir:
        since, upto = dash.as_of.get("commits_at") or dash.as_of["pulls"], dash.as_of["commits"].get(main, "")
        commits = commits_since(repo_dir, upto, since)
        head = git(repo_dir, "log", "-1", "--format=%H")
        if commits is None or head.returncode != 0:
            state["notes"].append("The framework's checkout could not be read: no commit merged since %s was looked at for the "
                                  "dashboard." % spoken(since))
            commits = None
        elif lacks(repo_dir, upto):
            # Read since the time, then, and a shallow checkout does not go back to any time: what it lacks is not
            # seen. The dashboard stays as of the commit it was read up to, so that a scan with the history reads
            # them all; this one gives the commits it has, and the next one here gives them again.
            partial = True
            state["notes"].append("The framework's checkout is shallow and lacks the commit the dashboard was read up to (%s): of "
                                  "the commits merged since %s, only those it has were looked at, and the dashboard stays as of "
                                  "that commit until a scan reads them all (`git fetch --unshallow` in the framework's checkout)."
                                  % (upto[:10], spoken(since)))
    add(commit_leads(dash, commits or []))
    # The commit of each other repository that the framework pins, where the checkout was read: another one than
    # the dashboard was read at is a lead for the features kept there, and the dashboard is as of the new one.
    pins, unpinned = {}, False
    for key, pin in (dash.pins.items() if commits is not None else ()):
        full, new = dash.repos[key], pinned(repo_dir, pin)
        if not new:  # the file moved, or pins it in other words: not the same as a pin that did not move
            # Nor is the checkout then read for all the dashboard needs: what the features kept in that repository
            # got or lost is not looked at. The time the commits were read at stays, which refresh ends with exit 4 for.
            unpinned = True
            state["notes"].append("Where main pins %s could not be read (%s, as `pins` in the table has it): the cells of the "
                                  "features kept there are as of %s, and whether main still pins that commit is to check."
                                  % (full, pin["file"], dash.as_of["commits"].get(full, "")[:10] or "no commit"))
        elif new != dash.as_of["commits"].get(full, ""):
            add([pin_lead(dash, key, [dash.as_of["commits"].get(full, ""), new], (at or now())[:10])])
            pins[full] = new
    if github:
        opened, read = opened_leads(dash, state, listing, pull_of)
        add(opened)
    grown = state.pop("grown", None)
    if grown:
        # The rows and columns the table has got since the report was written (start): the same reading again from
        # the time the table was read at, for their cells alone. The others were read then by the report's scan.
        keys, since = {tuple(k) for k in grown["keys"]}, grown["as_of"]
        whole, now_as_of, more = True, dash.as_of, []
        dash.as_of = since
        try:
            older = commits_since(repo_dir, since["commits"].get(main, ""), since["commits_at"]) if commits is not None else None
            whole = older is not None and not lacks(repo_dir, since["commits"].get(main, ""))
            more = commit_leads(dash, older or [])
            if github:
                opened, listed = opened_leads(dash, state, listing, pull_of)
                whole, more = whole and listed, more + opened
            else:
                whole = False
        finally:
            dash.as_of = now_as_of
        for l in more:
            l["cells"] = [c for c in l["cells"] if (c["model"], c["platform"], c["feature"]) in keys]
        add([l for l in more if l["cells"]])
        if not whole:  # they stay to read: the report carries them, and the scan after it reads again from that time
            state["grown"] = grown
            state["notes"].append("The table has rows or columns that the report before did not, %d cells: what happened to them "
                                  "between %s, when the table was read, and that report could not all be read. Their cells are the "
                                  "table's, and the next scan reads it again." % (len(keys), spoken(since["pulls"])))
    add(carried_leads(dash, state, state.pop("carried", {}), github, pull_of))
    # The rows after the first are what the dashboard is kept for: their leads first, then the newest.
    first = dash.platforms[0]["id"]
    leads.sort(key=lambda l: l["date"], reverse=True)
    leads.sort(key=lambda l: all(c["platform"] == first for c in l["cells"]))
    state.pop("dropped", None)
    if len(leads) > KEPT_LEADS:
        # What no scan decides must not grow with every report, which an issue's length bounds: the oldest leads of
        # the first platform go, and the report names them, so that a reader can still take them up.
        more = len(leads) - KEPT_LEADS
        state["dropped"] = more  # nobody decided them: the table is not written as read past them (table_from)
        state["notes"].append("%d lead%s beyond the %d a dashboard keeps %s dropped, the oldest: %s%s." % (
            more, "" if more == 1 else "s", KEPT_LEADS, "was" if more == 1 else "were",
            ", ".join(l["ref"] for l in leads[KEPT_LEADS:KEPT_LEADS + 60]), " and %d more" % (more - 60) if more > 60 else ""))
    state["leads"] = [{"id": "L%d" % (n + 1), **l, **({"later": True} if n >= MAX_LEADS else {})} for n, l in enumerate(leads[:KEPT_LEADS])]
    dash.as_of["commits"].update(pins)
    if commits is not None and not partial and not unpinned:
        dash.as_of["commits"][main] = head.stdout.strip()
        dash.as_of["commits_at"] = at or now()
    return read


def undecided(state: dict) -> list:
    """The leads no reader has decided: carried, by the report, to the next scan."""
    return [l for l in state.get("leads", []) if not l.get("decided")]


def start(store: Dashboard, previous="", at: str = "") -> tuple:
    """The dashboard a scan starts from and its state. `previous`: the previous report, or the reports a scan may go
    on from, the previous one first: after it, in any order, the reports of earlier scans in this container and the
    last ones shared. It starts from the newest dashboard among them, by the time its pull requests were read: one
    that reads, is not older than the repository's and not from a time that has not come (`at`: now), with the
    repository's cells for what that report does not have and with the leads it left undecided; from the
    repository's when none is. A previous report that is partial (a scan whose Dispatch failed leaves one) or from
    before the dashboard does not send a scan back to the repository's table while another report has the
    dashboard. One written with a newer table than this checkout has stops it (Outdated): what it has more would
    be lost with the report this scan shares."""
    dash = copy.deepcopy(store)
    state = {"base_from": "the repository's table", "log": [], "leads": [], "pulls": {}, "notes": [], "carried": {}}
    reports = [previous] if isinstance(previous, str) else list(previous)
    unread, found = "", []  # why the previous report's dashboard, which it has, is not gone on from; those that read
    for n, report in enumerate(reports):
        try:
            got = read_report(report, store, strict=False) if report else None
            # When the scan made it, which is when its pull requests were read unless the report says otherwise.
            made = got and (got["as_of"].get("at") or got["as_of"]["pulls"])
            if got and max(made, got["as_of"]["pulls"]) > (at or now()):
                raise Unreadable("its %s says it was read at %s, a time that has not come" % (
                    NAME, spoken(max(made, got["as_of"]["pulls"]))))
        except Unreadable as e:
            if n == 0 and BLOCK.search(report):
                unread = one_line(e)
            continue
        # Not older than the repository's table, by when its scan made it: a scan that could not read GitHub keeps
        # an older time for its pull requests, and its cells and leads were decided after the table was read.
        if got and made >= store.as_of["pulls"]:
            found.append((made, bool(got["unknown"]), -n, got))
    if found:
        # The newest one, by when its scan made it: a scan that could not read GitHub leaves the time of its pull
        # requests where it was, and has decided cells and leads all the same. Of two of one time, one a newer
        # table wrote (which stops the scan: it may be the newer), then the one given first.
        _made, _newer, n, got = max(found, key=lambda f: f[:3])
        n = -n
        if got["unknown"]:
            raise Outdated("%s report's dashboard has what this checkout's table does not define (%s): a newer table wrote it, "
                           "and a scan that went on without it would share a smaller dashboard. Update the InferPilot checkout, "
                           "then scan again. A row, a column or a repository that was taken out of the table or renamed on "
                           "purpose is listed under `retired` in knowledge/model_support.json." % (
                               "The previous" if n == 0 else "An earlier", ", ".join(got["unknown"])))
        for key in got["seen"]:
            dash.put(key, got["cells"].get(key, []))
        # The rows and columns the table has got since: their cells are the table's, as of when the table was read,
        # which is before the report was. What happened to them in between is looked at as well (find_leads).
        grown = [list(k) for k in store.keys() if k not in got["seen"]]
        if grown and store.as_of["pulls"] < got["as_of"]["pulls"]:
            state["grown"] = {"keys": grown, "as_of": {**copy.deepcopy(store.as_of), "commits_at": store.as_of.get(
                "commits_at") or store.as_of["pulls"]}}
        # And those a scan before could not read from the table's time: the report carries them with that time and
        # commit (grown:<time>@<commit>=<cells>), among its leads. With cells this report does not have either, the
        # earlier time stands for all of them.
        for name in [n for n in got["leads"] if n.startswith("grown:")]:
            stamp, _, commit = name[len("grown:"):].partition("@")
            keys = [list(k) for k in got["leads"].pop(name) if tuple(k) in set(store.keys())]
            if keys and _STAMP.fullmatch(stamp) and (not commit or _SHA.fullmatch(commit)):
                older = state.get("grown")
                if not older or stamp <= older["as_of"]["pulls"]:
                    state["grown"] = {"keys": keys + [k for k in (older or {}).get("keys", []) if k not in keys], "as_of": {
                        "pulls": stamp, "commits": {store.repos[""]: commit} if commit else {}, "commits_at": stamp}}
                else:
                    older["keys"] += [k for k in keys if k not in older["keys"]]
        dash.as_of = {"pulls": got["as_of"]["pulls"], "commits": {**store.as_of["commits"], **got["as_of"]["commits"]},
                      "commits_at": got["as_of"].get("commits_at") or got["as_of"]["pulls"],
                      **({"at": got["as_of"]["at"]} if got["as_of"].get("at") else {})}
        state["base_from"], state["carried"] = "the previous report" if n == 0 else "an earlier report", got["leads"]
        if n:
            state["notes"].append("The previous report %s: this one goes on from the newest dashboard among the other reports "
                                  "it was given, read %s." % (
                                      "carries no dashboard that reads (%s)" % unread if unread
                                      else "carries no dashboard" if not BLOCK.search(reports[0] or "")
                                      else "has an older dashboard than another report", spoken(dash.as_of["pulls"])))
        if got["skipped"]:
            state["notes"].append("The %s's dashboard has what the table has retired since, left out here: %s."
                                  % (state["base_from"][state["base_from"].index(" ") + 1:], ", ".join(got["skipped"])))
    elif unread:
        state["notes"].append("The previous report's dashboard could not be read (%s): this one starts from the "
                              "repository's table." % unread)
    # The commits were read when the pull requests were, unless the dashboard says otherwise (commits_at).
    dash.as_of.setdefault("commits_at", dash.as_of["pulls"])
    state["base"] = dash.cells_json()
    state["base_as_of"] = copy.deepcopy(dash.as_of)
    return dash, state


def refresh(store: Dashboard, previous="", repo_dir: str = "", github: bool = True) -> tuple:
    """A scan's dashboard and its state: started, its pull requests as GitHub has them now, its leads listed. The time
    it was read moves on only when GitHub was read for everything."""
    stamp = now()
    dash, state = start(store, previous, stamp)
    read = refresh_pulls(dash, state) if github else False
    if github and not read:  # GitHub does not answer: nothing more is asked of it, each request would wait in turn
        state["notes"].append("Nor were the pull requests opened since then looked at for the dashboard.")
    read = find_leads(dash, state, repo_dir, github and read, at=stamp) and read
    dash.as_of["at"] = stamp  # this dashboard is this scan's, whatever it could read
    if read:
        dash.as_of["pulls"] = stamp
    elif not github:
        state["notes"].append("GitHub was not read: the cells show their pull requests as of %s." % spoken(dash.as_of["pulls"]))
    return dash, state


def checkpoint(as_of: dict) -> dict:
    """Up to when a dashboard was read, as two of them are compared: the time of its pull requests, the commits it
    was read up to, and when those were read (the time of the pull requests, where it gives no other)."""
    return {"pulls": as_of.get("pulls", ""), "commits": dict(as_of.get("commits") or {}),
            "commits_at": as_of.get("commits_at") or as_of.get("pulls", "")}


def scan_base(dash: Dashboard, state: dict) -> Dashboard:
    """The table a scan started from, as its own dashboard has it: its rows and columns, its cells then, and the time
    it was read at."""
    return Dashboard({**dash.definition(), "as_of": state.get("base_as_of") or {}, "cells": state.get("base") or {}},
                     "the table the scan started from")


def table_from(store: Dashboard, dash: Dashboard, state: dict) -> tuple:
    """The repository's table as a scan gives it, for the pull request that proposes it (scripts/propose_knowledge.py
    --table, which calls this with main's table): the scan's cells, and the time and the commits it read at. With
    it, why the scan gives none (the table is then None), and the cells for which the table keeps the time it was
    read at.

    Only a scan that read everything gives a table: the table says up to when all was read, and what a later scan
    lists begins there. So the scan started from this table (`store`) as it is now, GitHub and the framework's
    checkout were read for all the dashboard needs, every lead is decided and none was dropped, every merge a cell
    moved with is confirmed on main by a reader, and every pull request a reader wrote into a cell was read on
    GitHub. A scan that changed no cell gives none either: the table would move for its time alone.

    One thing such a scan may still not have read. A cell that counted as supported when the leads were listed,
    in the table or by a merge the scan took for support, took no lead but a revert's or a pin's. Where a reader
    then set it to something else, the other pull requests and commits for that cell since the table was read
    were shown to nobody. The cells go in, and the table keeps the time and the commits it was read at: the next
    scan lists the leads of that cell, and those this scan decided once more. Such a table says when its scan made
    it (`at`), so that the line with its times is another one in every table a scan gives: of two that started
    from the same table, the second does not merge into the first without a human, whatever cells each changed."""
    same = lambda a, b: json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)  # noqa: E731
    if (state.get("base_from") != "the repository's table" or not same(state.get("base"), store.cells_json())
            or not same({**dash.definition(), "as_of": None}, {**store.definition(), "as_of": None})
            or not same(checkpoint(state.get("base_as_of") or {}), checkpoint(store.as_of))):
        return None, ["%s is not the table this scan started from (it started from %s, read %s): the scan's cells would put "
                      "out what that table has got since" % (store.where, state.get("base_from") or "no table", spoken(
                          (state.get("base_as_of") or {}).get("pulls", "")))], []
    done, at, why = changes(state, dash), dash.as_of.get("at"), []
    if not at or dash.as_of["pulls"] != at:
        why.append("GitHub was not read for all the dashboard needs")
    if not at or dash.as_of.get("commits_at") != at:
        why.append("the framework's checkout was not read for all the dashboard needs")
    left, dropped = undecided(state), state.get("dropped", 0)
    if left or dropped:
        why.append("%d lead%s undecided%s%s" % (
            len(left) + dropped, " is" if len(left) + dropped == 1 else "s are", ": " + ", ".join(l["id"] for l in left) if left else "",
            " (%d of them beyond those a dashboard keeps)" % dropped if dropped else ""))
    waiting = [cell_name(dash, c["key"]) for c in done if c["unconfirmed"]]
    if waiting:
        why.append("no reader confirmed on main what the merge of a pull request was taken to mean for %s" % "; ".join(waiting))
    unread = state.get("unread") or {}
    if unread:
        why.append("GitHub was not read for %s: a reader wrote them, and they are as written" % "; ".join(
            "%s of %s" % (", ".join(refs), cell_name(dash, name.split("/"))) for name, refs in sorted(unread.items())))
    if not why and not done:
        why.append("no cell differs from the table")
    if why:
        return None, why, []
    table = copy.deepcopy(store)
    for c in done:
        table.put(c["key"], c["now"])
    base = dash.cells_from(state.get("base", {}))

    def listed(key) -> list:
        """The cell as it was when the leads were listed: with the states of its pull requests, before any reader."""
        moved = [e["now"] for e in state.get("log", []) if e.get("by") == "refresh" and (e["model"], e["platform"], e["feature"]) == key]
        return parse_cell(moved[-1], dash.repos) if moved else base.get(key, [])
    # (still_open: a cell that is supported, or to which the feature does not apply, takes no lead of a pull request)
    kept = [k for k in dash.keys() if status(listed(k)) in ("supported", "na") and status(dash.cell(k)) not in ("supported", "na")]
    table.as_of = ({"pulls": store.as_of["pulls"], "commits": dict(store.as_of["commits"]),
                    **({"commits_at": store.as_of["commits_at"]} if store.as_of.get("commits_at") else {}), "at": at} if kept
                   else {"pulls": dash.as_of["pulls"], "commits": dict(dash.as_of["commits"])})
    return table, [], [cell_name(dash, k) for k in kept]


def table_words(dash: Dashboard, state: dict, kept: list, room: int = BLOCK_MAX) -> str:
    """The table a scan gives, as the pull request that proposes it describes it, in `room` characters at most: the
    cells that changed, each with what it was, what it is and the pull requests that moved; where there is no
    room for that, their names; then their number alone. '' where not even that fits. It carries no words from
    outside, neither a pull request's title nor a reader's reason: section 5 of the scan's log has those, checked
    where the scan ran, and a description must not depend on where it is written. Like that section it is for
    InferPilot's repository: every pull request is a link through the redirect, and no #n is a reference of that
    repository or a mention upstream."""
    done = changes(state, dash)
    head = ["### `knowledge/model_support.json`: the model support dashboard's table", "",
            "The table as the scan gives it: %d cell%s changed since the table was read (%s)%s. What shows each change is in "
            "section 5 of that scan's log." % (
                len(done), "" if len(done) == 1 else "s", spoken((state.get("base_as_of") or {}).get("pulls", "")),
                "" if kept else ", and it is now as read %s" % spoken(dash.as_of["pulls"]))]
    tail = ["", "The table keeps the time and the commits it was read at. %s counted as supported when the scan listed its leads, so "
            "no lead was listed for it, and a reader then set it otherwise: the next scan lists the leads since that "
            "time, those of this scan among them." % "; ".join(kept)] if kept else []
    for rows in ([""] + changed_rows(done, state, dash, whole=False),
                 ["", "Changed: %s." % "; ".join(cell_name(dash, c["key"]) for c in done)], []):
        # A branch may be named GH-123, which GitHub reads as #123 of the repository it is posted in: marked as
        # `public` marks it. (Not so in the scan log's tables, which a scan reads back.)
        text = _GH.sub(lambda m: m.group(0) + ZWSP, "\n".join(head + rows + tail) + "\n")
        if len(text) <= room:
            return text
    return ""


def to_json(dash: Dashboard, state: dict) -> dict:
    return {**dash.definition(), "cells": dash.cells_json(), "generated_at": state.get("generated_at") or now(), **state}


def read_state(path: str) -> tuple:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Unreadable("%s cannot be read: %s" % (path, e))
    dash = Dashboard(d, str(path))
    return dash, {k: d[k] for k in ("base", "base_as_of", "base_from", "log", "leads", "pulls", "notes", "grown", "dropped",
                                    "unread", "generated_at") if k in d}


def write_state(path: str, dash: Dashboard, state: dict) -> None:
    """The scan's dashboard, whole or as it was: written beside the file and put in its place."""
    beside = "%s.%d.tmp" % (path, os.getpid())
    Path(beside).write_text(json.dumps(to_json(dash, state), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(beside, path)


@contextlib.contextmanager
def held(path: str):
    """One command at a time on a scan's dashboard. A command reads the file, changes what it read and writes it
    whole: two that ran together, as a scout does that sends its decisions at once, would each write what the
    other had not read yet, and the cells and leads of one would be gone without a word. The lock is a file of its
    own beside the dashboard's (<file>.lock), since the dashboard's is replaced with every write."""
    if fcntl is None:
        yield
        return
    with open("%s.lock" % path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def set_cell(dash: Dashboard, state: dict, model: str, platform: str, feature: str, text: str, why: str,
             github: bool = True, fetch=None, leads=()) -> dict:
    """One cell as a reader decided it, with what shows it: a line the scan log gives as it is, so it has a
    length. Its pull requests take the state GitHub has for them; with github false each is kept as written, whatever
    was read of it before. Of each lead it is given, and of each whose pull request the cell now cites, it decides
    this cell: a lead is decided with the last of the cells it lists, and whole only by skip_leads, so that the
    cells nobody looked at go to the next scan. Another lead for the same cell is another pull request to read."""
    key = (dash.named("model", model)["id"], dash.named("platform", platform)["id"], dash.named("feature", feature)["id"])
    listed = {l["id"]: l for l in state.get("leads", [])}
    if [i for i in leads if i not in listed]:
        raise Unreadable("the scan's dashboard has no lead %s; it has: %s" % (
            ", ".join(i for i in leads if i not in listed), ", ".join(listed) or "none"))
    why = one_line(why)
    if not why or len(why) > WHY_MAX:
        raise Unreadable("a cell is set with what shows it, one line of %d characters at most, which the scan log gives as it "
                         "is: this reason %s" % (WHY_MAX, "has %d" % len(why) if why else "is empty"))
    entries, notes, was = parse_cell(text, dash.repos), [], dash.cell(key)
    # The pull requests a lead found on main, as a commit of main in a checkout: main has them, whatever branch GitHub
    # says the pull request itself merged into (one that reached main with its side branch keeps that base). No
    # other lead says so: what a listing gives as merged may have merged into any branch. And those the cell has on
    # main already: a scan found them there once, and the lead that said so is decided and gone.
    # (Not those the cell has as a reader wrote them, GitHub not read, unless the table the scan started from had them
    # on main: a reader's word that no one read is what GitHub is now asked about.)
    as_written = (state.get("unread") or {}).get("/".join(key), [])
    landed = ({l["ref"] for l in listed.values() if l.get("landed")} | {ref(e) for e in was if on_main(e) and ref(e) not in as_written}
              | {ref(e) for e in dash.cells_from(state.get("base", {})).get(key, []) if on_main(e)})
    unread = [] if github else [ref(e) for e in entries if "number" in e]  # kept as written: GitHub was not read for them
    for n, e in enumerate(entries if github else []):
        if "number" not in e:
            continue
        name = "%s#%d" % (dash.repo_of(e), e["number"])
        pull = state.setdefault("pulls", {}).get(name)
        if pull is None or pull.get("partial"):  # not read, or read from a listing, which does not give its base
            try:
                pull = state["pulls"][name] = (fetch or get_pull)(dash.repo_of(e), e["number"])
            except urllib.error.HTTPError as err:
                if err.code in (404, 410):  # an issue's number, or a slip of the hand: nothing reads a merged entry again
                    raise Unreadable("%s is no pull request on GitHub (HTTP %d): check the number; --no-github keeps a cell as "
                                     "written" % (name, err.code))
                notes.append("GitHub could not be read for %s (HTTP %d): it is kept as written" % (name, err.code))
                unread.append(ref(e))
                continue
            except GITHUB_ERRORS as err:
                notes.append("GitHub could not be read for %s (%s): it is kept as written" % (name, one_line(err) or type(err).__name__))
                unread.append(ref(e))
                continue
        entries[n] = as_github_has_it(e, pull, e.get("repo", "") in dash.pins)
        if on_main(e) and entries[n]["kind"] == "merged" and not on_main(entries[n]) and ref(e) in landed:
            entries[n] = e
        if entry_text(entries[n]) != entry_text(e):
            notes.append("%s is %s on GitHub: written as `%s`" % (ref(e), pull["state"], entry_text(entries[n])))
    entries = normalize(entries)
    dash.put(key, entries)
    # The pull requests this cell holds as a reader wrote them, as of this setting of it: nothing reads a merged
    # entry again, so a scan with one of them gives the repository no table (table_from). Set again with GitHub
    # read, the cell has none.
    kept_so = state.setdefault("unread", {})
    kept_so.pop("/".join(key), None)
    unread = [r for r in unread if r in {ref(e) for e in entries if "number" in e}]
    if unread:
        kept_so["/".join(key)] = unread
    if not kept_so:
        del state["unread"]
    # Recorded also where the cell stays as it was: a reader has confirmed it.
    state.setdefault("log", []).append({"model": key[0], "platform": key[1], "feature": key[2], "was": cell_text(was),
                                        "now": cell_text(entries), "why": why, "by": "set"})
    cites = {ref(e) for e in entries if e["kind"] not in ("refused", "na")}
    for l in listed.values():
        if l.get("decided") or not (l["id"] in leads or l["ref"] in cites):
            continue
        mine = [c for c in l["cells"] if (c["model"], c["platform"], c["feature"]) == key]
        for c in mine:
            c["decided"] = True
        left = [c for c in l["cells"] if not c.get("decided")]
        if not left:
            l["decided"] = "set"
        elif mine or l["id"] in leads:
            notes.append("%s still lists %s: set each with --lead %s, or skip the lead to leave them as they are" % (
                l["id"], ", ".join(" · ".join((dash.name("feature", c["feature"]), dash.name("model", c["model"]),
                                               dash.name("platform", c["platform"]))) for c in left), l["id"]))
    # What is printed is the cell as the report will give it, against the dashboard the scan started from: a cell that
    # refresh had moved with its pull request, and that a reader now confirms as it is, is a changed cell all the same.
    began = cell_text(dash.cells_from(state.get("base", {})).get(key, []))
    return {"cell": cell_text(entries), "was": began, "status": status(entries), "changed": began != cell_text(entries),
            "undecided": [l["id"] for l in undecided(state)], "notes": notes}


def skip_leads(state: dict, ids: list, why: str) -> list:
    """Leads a reader decided change no cell, with why."""
    known = {l["id"]: l for l in state.get("leads", [])}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise Unreadable("the scan's dashboard has no lead %s; it has: %s" % (", ".join(unknown), ", ".join(known) or "none"))
    for i in ids:
        known[i]["decided"] = "skipped: %s" % one_line(why)
    return [l["id"] for l in undecided(state)]


def worklist(dash: Dashboard, state: dict) -> str:
    """What refresh did and what it leaves to a reader, in a few lines."""
    cell = lambda k: " · ".join((dash.name("feature", k[2]), dash.name("model", k[0]), dash.name("platform", k[1])))  # noqa: E731
    done = changes(state, dash)
    now_, later = [l for l in state["leads"] if not l.get("later")], [l for l in state["leads"] if l.get("later")]
    lines = ["%s: from %s (pull requests as of %s); %d cell%s changed with their pull requests, %d lead%s to decide" % (
        NAME, state["base_from"], spoken(state["base_as_of"]["pulls"]), len(done), "" if len(done) == 1 else "s",
        len(now_), "" if len(now_) == 1 else "s")]
    for c in done:
        lines.append("  changed  %s: %s -> %s (%s)%s" % (
            cell(c["key"]), cell_text(c["was"]) or "empty", cell_text(c["now"]) or "empty",
            "; ".join("%s %s" % kv for kv in c["moved"].items()), "; to confirm on main" if c["unconfirmed"] else ""))
    for l in now_:
        lines.append("  %-4s %s: %s  %s" % (l["id"], l["kind"], l["as"], one_line(l["title"])))
        if l["kind"] == "pin":  # what to read: what the other repository got or lost with each step of the pin
            lines += ["         compare %s" % url for url in l.get("compare", [])] or ["         its history, up to %s" % l["range"][-1][:10]]
            lines.append("         pinned in %s" % ", ".join(l["files"]))
        if l["kind"] in ("check", "revert"):  # what to read: the commits that changed the checks, else the files they are in
            commits, more = l.get("commits", []), len(l.get("commits", [])) - 5
            lines += ["         commit %s %s%s" % (c["sha"], one_line(c["subject"]), ": " + ", ".join(c["files"]) if c["files"] else "")
                      for c in commits[:5]]
            if more > 0:
                lines.append("         and %d more commit%s%s" % (more, "" if more == 1 else "s",
                                                                  " to " + ", ".join(l["files"]) if l.get("files") else ""))
            elif not commits and l.get("files"):
                lines.append("         in %s" % ", ".join(l["files"]))
        for c in l["cells"]:
            lines.append("         %s (now: %s)" % (cell((c["model"], c["platform"], c["feature"])), c["cell"] or "empty"))
    if later:
        lines.append("  and %d more, which stay for the next scan: %s" % (len(later), ", ".join(l["ref"] for l in later[:20])))
    return "\n".join(lines + ["  note     %s" % n for n in state["notes"]])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The model support dashboard of a scan and of its scan log.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("refresh", help="a scan's dashboard: the newest one, its pull requests as GitHub has them, the leads")
    r.add_argument("--previous", nargs="*", default=[], metavar="REPORT",
                   help="reports to go on from in place of the repository's table: the newest dashboard among them that "
                        "reads. No scan gives any: every scan starts from the table")
    r.add_argument("--repo-dir", default="", help="a checkout of the framework at its current main, for the commits merged since")
    r.add_argument("--store", default=str(STORE), help="the repository's dashboard (default: knowledge/model_support.json)")
    r.add_argument("--no-github", action="store_true", help="read no pull request: the cells keep the states they have")
    r.add_argument("--out", required=True, help="the scan's dashboard, RUN_DIR/model_support.json")
    s = sub.add_parser("set", help="one cell, as a reader decided it")
    s.add_argument("--state", required=True)
    s.add_argument("--model", required=True)
    s.add_argument("--platform", required=True)
    s.add_argument("--feature", required=True)
    s.add_argument("--cell", required=True, help='the cell in the dashboard\'s notation, entries apart by ";" ("" for an empty one)')
    s.add_argument("--why", required=True, help="one line of %d characters at most: what shows it" % WHY_MAX)
    s.add_argument("--lead", nargs="*", default=[], help="the leads this cell is decided for (one whose pull request the cell "
                                                          "cites needs no naming); a lead is decided with the last cell it lists")
    s.add_argument("--no-github", action="store_true", help="keep each pull request as written")
    k = sub.add_parser("skip", help="leads that change no cell, or no other cell: each is decided whole")
    k.add_argument("--state", required=True)
    k.add_argument("--lead", required=True, nargs="+", help="their ids, as refresh listed them (L1 L2)")
    k.add_argument("--why", required=True, help="one line: why they change nothing")
    w = sub.add_parser("render", help="the dashboard as section 5 of the scan log")
    w.add_argument("--state", required=True)
    w.add_argument("--into", default="", help="the scan log whose dashboard block it replaces")
    c = sub.add_parser("check", help="does a report carry a dashboard that reads back?")
    c.add_argument("file")
    c.add_argument("--store", default=str(STORE))
    v = sub.add_parser("save", help="after an edit by hand: write the repository's file again as it is kept, a cell on a line")
    v.add_argument("--store", default=str(STORE))
    a = ap.parse_args(argv)
    try:
        if a.cmd == "refresh":
            # A report that is not there keeps its place: the first one given is the previous report.
            previous = [Path(f).read_text(encoding="utf-8") if Path(f).is_file() else "" for f in a.previous]
            dash, state = refresh(load_store(a.store), previous, a.repo_dir, not a.no_github)
            with held(a.out):
                write_state(a.out, dash, state)
            print(worklist(dash, state))
            # Read whole: GitHub for every pull request the dashboard cites and for those opened since, and the
            # checkout, where one was given, for the commits merged since. The time each was read moves on only then
            # (refresh, find_leads). A dashboard that was not is written with what it has, and says what it lacks.
            at = dash.as_of.get("at")
            if not a.no_github and (dash.as_of.get("pulls") != at or (a.repo_dir and dash.as_of.get("commits_at") != at)):
                print("model_support: NOT COMPLETE: %s could not be read for all the dashboard needs; what it has is in %s. %s"
                      % ("GitHub" if dash.as_of.get("pulls") != at else "The framework's checkout", a.out,
                         " ".join(one_line(n) for n in state.get("notes", [])[-2:])), file=sys.stderr)
                return 4
            return 0
        if a.cmd == "check":
            text = Path(a.file).read_text(encoding="utf-8")
            why = problem(text, a.store)
            if why:
                print("model_support: %s: %s" % (a.file, why), file=sys.stderr)
                return 7
            got = read_report(text, load_store(a.store))
            print(json.dumps({"pulls": got["as_of"]["pulls"], "cells": len(got["seen"]), "leads": len(got["leads"])}))
            return 0
        if a.cmd == "save":  # after an edit by hand: the file as it is kept, a cell on a line. No scan writes it.
            dash = load_store(a.store)
            Path(a.store).write_text(store_text(dash), encoding="utf-8")
            print(json.dumps({"store": a.store, "cells": len(dash.cells)}))
            return 0
        with held(a.state):  # from the reading to the writing: see held
            dash, state = read_state(a.state)
            if a.cmd in ("set", "skip"):
                try:
                    got = (set_cell(dash, state, a.model, a.platform, a.feature, a.cell, a.why, not a.no_github, leads=a.lead)
                           if a.cmd == "set" else {"undecided": skip_leads(state, a.lead, a.why)})
                except Unreadable as e:
                    print("model_support: %s" % e, file=sys.stderr)
                    return 2
                write_state(a.state, dash, state)
                print(json.dumps(got, ensure_ascii=False))
                return 0
            block = render(state, dash)
            if not a.into:
                print(block)
                return 0
            Path(a.into).write_text(place(Path(a.into).read_text(encoding="utf-8"), block), encoding="utf-8")
            print(json.dumps({"into": a.into, "chars": len(block), **summary(state, dash)}, ensure_ascii=False))
            return 0
    except (Unreadable, OSError) as e:
        print("model_support: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
