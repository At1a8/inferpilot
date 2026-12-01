#!/usr/bin/env python3
"""Share a scan's daily report as an issue in InferPilot's own repository.

    python3 scripts/share_daily_report.py RUN_DIR/daily_report.md
    python3 scripts/share_daily_report.py RUN_DIR/daily_report.md --dry-run

The report is read once, and what was read is what scripts/daily_report.py checks (its exit codes 3, 4, 5, 7 and 9
come back as they are: 7 for a report without its model support dashboard, 9 for one whose header does not say
when its scan started) and what is posted. It must carry the report's marker and its date in the heading: the
issue is titled "InferPilot daily report <date>" with the whole file as its body, which is how a later scan of the
day, in any container, finds that day's issue (daily_report.py latest).

A day has one report, the one of its latest scan, and every scan shares its own:
where that day's issue is not there, the script opens it (action "created"); where it is, the report takes its
place, the issue's text being replaced (action "updated"; GitHub keeps what it said before in the issue's edit
history). Three cases leave the issue as it is. It says what this report says already ("exists"). It holds the
report of a scan that started later than this one's, by the two reports' own headers ("newer": two containers
scanned that day, and the one that started first finished last). Or its model support dashboard has a row, a
column or a repository that this checkout's table does not define (exit 8): a newer checkout wrote it, this
report would put a smaller dashboard in its place, and the checkout is to be updated. A shared report of a later
day leaves this older one unposted (exit 1).

GitHub has no write that is refused when an issue changed since it was read. So the issue is read again just
before it is written to, and again after: where another scan's report came in between, the same rules decide
once more, a few times at most. Each read asks as well whether the issue is that day's report still: one that
was retitled for another day since the reports were looked through, or whose text lost the report's marker, is
not written to. Two scans that write in the same instant can still leave the earlier one's report there; the
next scan of the day puts its own in its place.

An issue is a report only when the account that opened it can write to the repository: one of any other account,
titled and marked like a report, is neither taken for that day's nor replaced. So the script opens no issue with
an account that cannot write there (exit 2): no later scan of the day would find it to put its report there, nor
would this script find it again. It reads and posts with GITHUB_TOKEN, the token every GitHub script of InferPilot uses, which opens and
edits issues here with Issues: read and write on this repository (README step 1). Without the token, or with one
that cannot write issues (exit 2), or on any other failure (exit 1), nothing is posted and the report stays a file
for a human to share. A post or an update GitHub did not answer (a timeout, a dropped connection, a 5xx, a
truncated answer) may have reached the issue all the same: the script reads that day's issue again and prints it
as created or updated when it says what this report says; when it cannot tell (exit 6: the issues cannot be
read, after a write that was answered too, or the issue says something else, or the day has no issue yet, and
what was sent may be on its way), a human looks at the repository's issues after a few minutes, and runs the
command again where the report is not there. Run again at once after a post GitHub did not answer, it could
open a second issue for the day.

By hand, a human does only what --dry-run says. It writes nothing, checks the report and takes the same look at
the issues, and says what the command would do (`would`: the issue it would open, or the one whose text it would
replace), or what leaves the issues as they are: exists, newer, exit 8, exit 1. It only reads: a token that
cannot write is enough for it, and none where GitHub answers without one, which it does for a few requests an
hour.

In an organization's repository GitHub says what a member or a collaborator may do only to a token whose account
can write there. Without that answer the script cannot tell which issues are reports, and the day's may be one it
did not count: it says so and decides nothing on such a look, the dry run (exit 1) naming no issue to open or to
replace, and the command that shares (exit 2) writing nothing. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import os
import re
import shlex
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import daily_report  # noqa: E402
import model_support  # noqa: E402

HEADING = daily_report.HEADING
TRIES = 3  # times a report is written to that day's issue while another scan's keeps coming after it
GITHUB_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, AttributeError)


def send(path: str, method: str, payload: dict, token: str) -> dict:
    req = urllib.request.Request("https://api.github.com" + path, method=method, data=json.dumps(payload).encode(),
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "inferpilot",
                                          "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def post(repo: str, title: str, body: str, token: str) -> dict:
    """A new issue with the report as its body."""
    return send("/repos/%s/issues" % repo, "POST", {"title": title, "body": body}, token)


def can_write(repo: str) -> bool:
    """Whether the account of GITHUB_TOKEN can write to the repository, as GitHub says of the repository when it
    is read with the token. An issue such an account opens is a report (daily_report.WRITERS): GitHub lets any
    account open one in a public repository, and one of an account that cannot write is none."""
    return (daily_report.get("/repos/%s" % repo).get("permissions") or {}).get("push") is True


def update(repo: str, number: int, body: str, token: str) -> dict:
    """The report in the place of the text of an issue: its title, state and comments stay."""
    return send("/repos/%s/issues/%d" % (repo, number), "PATCH", {"body": body}, token)


def same(shared: str, body: str) -> bool:
    """Whether an issue says what a report says: GitHub gives a body back with its line ends as it keeps them."""
    return shared.replace("\r\n", "\n").strip() == body.replace("\r\n", "\n").strip()


def newer_table(theirs: str) -> str:
    """What the model support dashboard of a shared report has that this checkout's table does not define, '' when
    nothing: a newer checkout wrote that report, and one of this checkout in its place would be a smaller
    dashboard. A report without a dashboard, or with one that does not read, has nothing that a whole one would
    take away."""
    try:
        return ", ".join(model_support.read_report(theirs, model_support.load_store(), strict=False)["unknown"])
    except model_support.Unreadable:
        return ""


def kept(theirs: str, body: str, date: str) -> dict:
    """Why that day's shared report (`theirs`, the issue's text) keeps its place before this one, {} when it does
    not. `exists`: it says the same already. `newer`: its scan started later than this one's, as the two headers
    say (of two containers that scan on a day, the one that started first may finish last). This report says when
    its scan started, or it is not shared (daily_report.py check, exit 9); where the shared one does not, as one
    from before the header gave the time, or put there by hand, this report takes the place. `outdated`: a newer
    table of the model support dashboard wrote it, with what this checkout's table does not define."""
    if same(theirs, body):
        return {"action": "exists"}
    mine_at, theirs_at = daily_report.scan_time(body, date), daily_report.scan_time(theirs, date)
    if mine_at and theirs_at and theirs_at > mine_at:
        return {"action": "newer", "scan_at": theirs_at, "this_scan_at": mine_at}
    more = newer_table(theirs)
    return {"action": "outdated", "undefined": more} if more else {}


def the_days(issue: dict, date: str) -> bool:
    """Whether an issue read by its number is that day's report still: titled as the day's report, that title and
    no other one with the day in it, and its text marked as a report. Whoever can write to the repository can
    retitle it, for another day or for another use, or put another text there: it is then not the place of this
    report, whatever it was when the reports were looked through."""
    return daily_report.report_date(issue) == date and daily_report.MARKER in (issue.get("body") or "")


def no_longer(url: str, date: str) -> str:
    return ("%s is no longer the report of %s: it was retitled, or its text has lost the report's marker, since the "
            "reports were looked through" % (url or "that day's issue", date))


def day_after(date: str) -> str:
    """The day after a day (YYYY-MM-DD), '' for a text that is no day."""
    try:
        return (dt.date.fromisoformat(date) + dt.timedelta(days=1)).isoformat()
    except ValueError:
        return ""


def leave(why: dict, url: str, number, title: str) -> int:
    """Say what became of the day's issue, which this report did not write to (or wrote to, and has its text now):
    0, or 8 for one a newer table wrote, which this checkout's report is not to take the place of."""
    if why["action"] == "outdated":
        print("share_daily_report: not shared; that day's report (%s) carries a model support dashboard with what this "
              "checkout's table does not define (%s): a newer table wrote it, and this report would put a smaller dashboard "
              "in its place. Update the InferPilot checkout, then scan again." % (url, why["undefined"]), file=sys.stderr)
        return 8
    print(json.dumps({"action": why["action"], "url": url, "number": number, "title": title,
                      **{k: v for k, v in why.items() if k != "action"}}))
    return 0


def put(repo: str, number: int, body: str, date: str, title: str, token: str, later: str, again: str) -> int:
    """The report in the place of that day's issue, as surely as GitHub lets a writer be: it has no write that is
    refused when the issue changed since it was read. The issue is read just before each write, and again after
    it. Where it then says what the report says, it is updated. Where another scan's report came in between, the
    same rules decide once more: a later scan's keeps the place, an earlier one's is written over, TRIES times at
    most. Each read asks as well whether the issue is that day's report still (the_days): one that was retitled
    for another day, or whose text is no report any more, is not written to. Exit 6 when the report is written
    over every time, or the issue cannot be read again after a write, or is no longer the day's report then:
    which report is there cannot be told. A read that fails before anything was written is a failure (1), and so
    are an issue that is no longer the day's and a write GitHub refuses (2 for a token that may not edit issues:
    one that has not written there yet); a write it does not answer is looked up (reconcile)."""
    wrote = 0
    while True:
        try:
            issue = daily_report.get("/repos/%s/issues/%d" % (repo, number))
        except GITHUB_ERRORS as e:
            if not wrote:
                print("share_daily_report: that day's issue cannot be read (%s), and nothing was written to it; %s" % (e, later),
                      file=sys.stderr)
                return 1
            print("share_daily_report: written to that day's issue, which cannot be read again to tell whether the report is "
                  "there (%s). Look at the issue in a few minutes, and run the command again where it does not say what this "
                  "report says: %s" % (e, again), file=sys.stderr)
            return 6
        url = issue.get("html_url", "")
        if not the_days(issue, date):
            changed = no_longer(url, date)
            if not wrote:
                print("share_daily_report: not shared; %s, and nothing was written to it. Run the command again, which "
                      "looks for that day's report anew: %s" % (changed, again), file=sys.stderr)
                return 1
            print("share_daily_report: written to that day's issue, and %s: whether this report is shared cannot be told. "
                  "Look at the issue, and run the command again where that day has no report: %s" % (changed, again),
                  file=sys.stderr)
            return 6
        why = kept(issue.get("body") or "", body, date)
        if why:
            return leave({"action": "updated"} if why["action"] == "exists" and wrote else why, url, number, title)
        if wrote == TRIES:
            print("share_daily_report: written to %s %d times, and each time another report came after it: which one stays "
                  "there cannot be told. Look at the issue in a few minutes, and run the command again where it does not say "
                  "what this report says: %s" % (url or "that day's issue", wrote, again), file=sys.stderr)
            return 6
        try:
            update(repo, number, body, token)
        except urllib.error.HTTPError as e:
            if e.code < 500:
                # Refused: nothing of this write is there. A token that wrote there a moment ago can edit issues, so
                # a refusal after that is GitHub's own (a limit it sets), and the report that came in between stays.
                denied = e.code in (401, 403) and not wrote
                print("share_daily_report: HTTP %d from GitHub%s; %s" % (
                    e.code, " (GITHUB_TOKEN cannot edit issues in the repository; README step 1)" if denied
                    else ", after another report was written over this one there" if wrote else "", later), file=sys.stderr)
                return 2 if denied else 1
            return reconcile(repo, date, title, body, "HTTP %d from GitHub" % e.code, again, number)
        except GITHUB_ERRORS as e:
            return reconcile(repo, date, title, body, str(e) or type(e).__name__, again, number)
        wrote += 1


def reconcile(repo: str, date: str, title: str, body: str, failure: str, again: str, replaced: int | None = None) -> int:
    """After a post or an update GitHub did not answer: 0, with the issue printed, when the report is there now; 6
    when that cannot be told, which is every other case: what was sent may still arrive. A post: that day's issue
    (the newest report of no later day: the latest one shared may be the day after's by then, from another
    container) says what the report says. That the day has no issue yet is no word that the post failed, and
    the same command run at once would open a second one. An update (`replaced`: the issue's number): that
    issue, read by its number, is the day's report still and says what the report says. An issue that says
    something else is no answer either: what was sent may be on its way, or another scan's report has come in
    its place, which is not to be written over by hand."""
    try:
        if replaced is None:
            shared = daily_report.latest(repo, before=day_after(date))
            found, ours = shared.get("date") == date, same(shared.get("body") or "", body)
        else:
            issue = daily_report.get("/repos/%s/issues/%d" % (repo, replaced))
            shared, found = {"url": issue.get("html_url", ""), "number": issue.get("number")}, True
            ours = the_days(issue, date) and same(issue.get("body") or "", body)
            if not the_days(issue, date):
                print("share_daily_report: %s, and %s: whether this report is shared cannot be told. Look at the issue, and "
                      "run the command again where that day has no report: %s"
                      % (failure, no_longer(shared["url"], date), again), file=sys.stderr)
                return 6
    except GITHUB_ERRORS as e:
        print("share_daily_report: %s, and the issues of %s cannot be read to tell whether it was %s (%s). Write nothing "
              "by hand for now: in a few minutes the same command with --dry-run says whether \"%s\" is there, and what is "
              "left to do: %s --dry-run" % (failure, repo, "opened" if replaced is None else "updated", e, title, again),
              file=sys.stderr)
        return 6
    if found and ours:
        print(json.dumps({"action": "created" if replaced is None else "updated", "url": shared.get("url", ""),
                          "number": shared.get("number"), "title": title}))
        return 0
    if found:
        # Not this report: the text it had, while what was sent is on its way, or the report of another scan, which
        # has come there since. Nothing is to be written over it by hand; the command looks before it writes.
        print("share_daily_report: %s, and %s does not say what this report says: what was sent may be on its way, or "
              "another scan's report has come in its place. Look at the issue again in a few minutes; where it does not "
              "say what this report says then, run the command again, which leaves the report of a later scan where it "
              "is: %s" % (failure, shared.get("url", "") or "that day's issue", again), file=sys.stderr)
        return 6
    # No issue of the day in sight. That is not a post that failed: GitHub may have taken it and not said so, and
    # it shows among the issues a little later. Run again now, the command would open a second issue for the day.
    print("share_daily_report: %s, and \"%s\" is not among the issues of %s now: what was sent may still arrive. Write "
          "nothing by hand, and do not run the command again right away: in a few minutes the same command with --dry-run "
          "says whether the issue is there, and the command then opens it only where it is not: %s --dry-run"
          % (failure, title, repo, again), file=sys.stderr)
    return 6


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Share a scan's daily report as an issue in InferPilot's repository.")
    ap.add_argument("file", help="the scan's daily report, RUN_DIR/daily_report.md")
    ap.add_argument("--repo", default="", help="owner/name (default: the origin of this checkout)")
    ap.add_argument("--dry-run", action="store_true",
                    help="write nothing: check it, and say what would be done (`would`: the issue it would open, or the one "
                         "it would replace; exists, newer, or a failure where nothing is to be written)")
    a = ap.parse_args(argv)
    # The command that shares it later, with what this one was given: run without --repo it would share to the
    # checkout's origin, and put the report in the place of that repository's.
    again = "python3 %s %s%s" % (sys.argv[0], shlex.quote(a.file), " --repo %s" % shlex.quote(a.repo) if a.repo else "")
    # By hand, only what this command would do: with --dry-run it writes nothing, looks at the issues and says so
    # (`would`: the issue it would open or replace; exists, newer, or a failure for what is to be left as it is).
    later = "share it by hand as the same command with --dry-run then says it would (README step 5), or later with: %s" % again
    try:
        body = open(a.file, encoding="utf-8").read()
    except OSError as e:
        print("share_daily_report: %s" % e, file=sys.stderr)
        return 1
    rc = daily_report.verdict(daily_report.check(body, daily_report.this_host()))
    if rc:
        print("share_daily_report: not shared; fix what daily_report.py check lists, then run it again", file=sys.stderr)
        return rc
    heading = HEADING.search(body)
    if not heading or daily_report.MARKER not in body:
        print("share_daily_report: not shared; %s lacks the report's %s" % (
            a.file, "marker" if heading else "heading, # InferPilot daily report <YYYY-MM-DD>"), file=sys.stderr)
        return 1
    date = heading.group(1)
    title = daily_report.title(date)
    repo = a.repo or daily_report.default_repo()
    if not repo:
        print("share_daily_report: no GitHub repository (set --repo owner/name); %s" % later, file=sys.stderr)
        return 2
    asked = {}  # what GitHub said of the accounts whose issues carry the marker (daily_report.writes)
    try:
        shared = daily_report.latest(repo, asked=asked)
    except GITHUB_ERRORS as e:
        # Without a token GitHub answers an address a few requests an hour, and none once those are spent: for the
        # look at the issues, which is all a dry run does, a token that can only read is enough.
        unsigned = ("" if os.environ.get("GITHUB_TOKEN") else
                    ". GitHub answers only a few requests an hour without a GITHUB_TOKEN; one that can only read is enough "
                    "for the look at the issues, and so for --dry-run")
        print("share_daily_report: cannot read the reports shared in %s (%s)%s; %s" % (repo, e, unsigned, later), file=sys.stderr)
        return 1
    # Where GitHub did not say what a member or a collaborator may do in the repository, their issues were not
    # counted (daily_report.writes): the day's report may be one of them. An issue found on such a look, as the one
    # to replace, as the one that has this report already or a later scan's, may be the wrong one, and a new issue
    # a second one for the day. Nothing is decided on it: a dry run says nothing that somebody would then do by
    # hand, and the command that shares writes nothing, whatever its token may write.
    if asked.get("said"):
        told = ("which issues of %s are reports cannot be told: GitHub does not say what a member or a collaborator may do "
                "there without a GITHUB_TOKEN whose account can write to it (README step 1)" % repo)
        if a.dry_run:
            print("share_daily_report: %s. Write nothing by hand on this answer; with such a token: %s --dry-run"
                  % (told, again), file=sys.stderr)
            return 1
        print("share_daily_report: not shared; %s, and that day's report may be an issue of one of them. Nothing was "
              "written; with such a token: %s" % (told, again), file=sys.stderr)
        return 2
    replace = None  # the issue this report takes the place of: that day's, where a scan of the day shared one before
    if shared.get("date") == date:
        if not isinstance(shared.get("number"), int):  # nothing to write to
            print(json.dumps({"action": "exists", "url": shared.get("url", ""), "number": shared.get("number"), "title": title}))
            return 0
        # A day has one report, its latest scan's: what keeps this one out of its place (kept).
        why = kept(shared.get("body") or "", body, date)
        if why:
            return leave(why, shared.get("url", ""), shared["number"], title)
        replace = shared["number"]
        later = ("put it in the place of the text of %s by hand only where the same command with --dry-run then says it "
                 "replaces that issue (README step 5), or later with: %s" % (shared.get("url", ""), again))
    elif shared.get("date", "") > date:
        print("share_daily_report: not shared; the report of %s is shared already (%s), newer than this one of %s"
              % (shared["date"], shared.get("url", ""), date), file=sys.stderr)
        return 1
    if a.dry_run:
        if replace:
            # The look the command takes at the issue just before it writes to it (put): the reports were looked
            # through a moment ago, and the issue may have a later scan's report since, or be no report of the day
            # any more. Nothing is said to be replaced by hand that the command would leave as it is.
            try:
                issue = daily_report.get("/repos/%s/issues/%d" % (repo, replace))
            except GITHUB_ERRORS as e:
                print("share_daily_report: that day's issue cannot be read (%s). Write nothing by hand on this answer; ask "
                      "again: %s --dry-run" % (e, again), file=sys.stderr)
                return 1
            if not the_days(issue, date):
                print("share_daily_report: %s. Write nothing to it by hand; ask again, which looks for that day's report "
                      "anew: %s --dry-run" % (no_longer(shared.get("url", ""), date), again), file=sys.stderr)
                return 1
            why = kept(issue.get("body") or "", body, date)
            if why:
                return leave(why, shared.get("url", ""), replace, title)
        print(json.dumps({"dry_run": True, "repo": repo, "title": title, "chars": len(body),
                          "would": "put the report in the place of the text of %s" % shared.get("url", "") if replace
                          else "open a new issue with this title and the report as its text",
                          **({"replaces": shared.get("url", "")} if replace else {})}, indent=1))
        return 0
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("share_daily_report: GITHUB_TOKEN is not set; %s" % later, file=sys.stderr)
        return 2
    # A new issue is a report only when its account can write to the repository (an issue that is replaced is one
    # already). Asked before anything is opened: an issue that is not taken for the day's report would be opened
    # again by the next scan of the day, and by this script after a post GitHub did not answer.
    try:
        if not replace and not can_write(repo):
            print("share_daily_report: not shared; the account of GITHUB_TOKEN cannot write to %s, and only an issue of an "
                  "account that can is taken for a day's report (README step 1). Have someone who can %s"
                  % (repo, later), file=sys.stderr)
            return 2
    except GITHUB_ERRORS as e:
        print("share_daily_report: cannot read %s with GITHUB_TOKEN (%s); %s" % (repo, e, later), file=sys.stderr)
        return 2 if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403) else 1
    if replace:
        return put(repo, replace, body, date, title, token, later, again)
    try:
        issue = post(repo, title, body, token)
        print(json.dumps({"action": "created", "url": issue.get("html_url", ""), "number": issue.get("number"), "title": title}))
        return 0
    except urllib.error.HTTPError as e:
        if e.code < 500:
            denied = e.code in (401, 403)
            print("share_daily_report: HTTP %d from GitHub%s; %s" % (
                e.code, " (GITHUB_TOKEN cannot open issues in the repository; README step 1)" if denied else "", later),
                file=sys.stderr)
            return 2 if denied else 1
        failure = "HTTP %d from GitHub" % e.code
    except GITHUB_ERRORS as e:
        failure = str(e) or type(e).__name__
    return reconcile(repo, date, title, body, failure, again)


if __name__ == "__main__":
    sys.exit(main())
