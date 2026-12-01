#!/usr/bin/env python3
"""Share a scan's log as an issue in InferPilot's own repository.

    python3 scripts/share_scan_log.py RUN_DIR/scan_log.md
    python3 scripts/share_scan_log.py RUN_DIR/scan_log.md --dry-run

The log is read once, and what was read is what scripts/scan_log.py checks (its exit codes 3, 4, 5 and 7 come back
as they are: 7 for a log without its model support dashboard) and what is posted. Every scan's log is an issue of
its own: the script opens one titled as the log's heading, "InferPilot scan log <YYYY-MM-DD HH:MM:SS> UTC" (when
the scan started), with the whole file as its body. It looks at no issue that is there already: a scan run again,
on the same day or at any other time, opens another.

One issue for one scan's log, all the same: what the script opened for a file it writes beside it
(<file>.issue.json), and run again for that file it prints that issue and posts nothing. The director's phase is
tried again when an attempt of it fails, and the attempt that failed may have shared the log already. One run at a
time works on a log, from reading that record to writing it (a lock on the log itself), so two that overlap do not
both post. A record that is there and cannot be read, or names no issue, is no leave to post: the script stops
(exit 1) and says to look at the repository's issues.

It posts with GITHUB_TOKEN, the token every GitHub script of InferPilot uses, which opens issues here with Issues:
read and write on this repository (README step 1). Without the token, or with one that cannot open issues (exit
2), or on any other failure (exit 1), the log stays a file for a human to share. Where GitHub did not answer (a
timeout, a dropped connection, a 5xx), the issue may have been opened all the same: the script says so, and
whoever runs it again looks at the repository's issues first. --dry-run checks the log and prints the issue it
would open, and posts nothing. Standard library only.
"""
from __future__ import annotations

import argparse
import fcntl
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scan_log  # noqa: E402

# The log's heading is the issue's title: # InferPilot scan log 2026-11-30 09:17:06 UTC — sglang main `<sha>`
HEADING = re.compile(r"^# (InferPilot scan log \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC)\b", re.M)


def post(repo: str, title: str, body: str, token: str) -> dict:
    req = urllib.request.Request("https://api.github.com/repos/%s/issues" % repo, method="POST",
                                 data=json.dumps({"title": title, "body": body}).encode(),
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "inferpilot",
                                          "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Share a scan's log as an issue in InferPilot's repository.")
    ap.add_argument("file", help="the scan's log, RUN_DIR/scan_log.md")
    ap.add_argument("--repo", default="", help="owner/name (default: the origin of this checkout)")
    ap.add_argument("--dry-run", action="store_true", help="check it and show the issue it would open")
    a = ap.parse_args(argv)
    try:
        log = open(a.file, encoding="utf-8")
    except OSError as e:
        print("share_scan_log: %s" % e, file=sys.stderr)
        return 1
    with log:
        # One run at a time for a log, from reading its record to writing it: two that overlap would both find no
        # record, and both post. The lock is on the log itself, and goes when it is closed, or with the process.
        try:
            fcntl.flock(log, fcntl.LOCK_EX)
        except OSError as e:  # a file system that locks no file open for reading (NFS): the log is shared all the same
            print("share_scan_log: no lock on %s (%s): going on without one" % (a.file, e), file=sys.stderr)
        return share(a, log.read())


def share(a, body: str) -> int:
    later = "share it by hand (README step 5), or later with: python3 %s %s" % (sys.argv[0], a.file)
    # What an earlier run of this script opened for this file: it is the file's issue, and no second one is opened.
    # Only a record that is not there says that none was: one that cannot be read may be of an issue that is open.
    record = a.file + ".issue.json"
    try:
        with open(record, encoding="utf-8") as f:
            before = json.load(f)
        if not (isinstance(before, dict) and before.get("url")):
            raise ValueError("it names no issue")
    except FileNotFoundError:
        before = None
    except (OSError, ValueError) as e:
        print("share_scan_log: not shared; %s is there and cannot be read (%s), so the log may be shared already. Look for it "
              "among the issues of the repository; where it is not there, remove that file and run this again" % (record, e),
              file=sys.stderr)
        return 1
    if before:
        print("share_scan_log: this log is shared already, %s (%s): nothing is posted again" % (before["url"], record), file=sys.stderr)
        print(json.dumps(before))
        return 0
    rc = scan_log.verdict(scan_log.check(body, scan_log.this_host()))
    if rc:
        print("share_scan_log: not shared; fix what scan_log.py check lists, then run it again", file=sys.stderr)
        return rc
    heading = HEADING.search(body)
    if not heading:
        print("share_scan_log: not shared; %s lacks the log's heading, # InferPilot scan log <YYYY-MM-DD HH:MM:SS> UTC"
              % a.file, file=sys.stderr)
        return 1
    title = heading.group(1)
    repo = a.repo or scan_log.default_repo()
    if not repo:
        print("share_scan_log: no GitHub repository (set --repo owner/name); %s" % later, file=sys.stderr)
        return 2
    if a.dry_run:
        print(json.dumps({"dry_run": True, "repo": repo, "title": title, "chars": len(body)}, indent=1))
        return 0
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print("share_scan_log: GITHUB_TOKEN is not set; %s" % later, file=sys.stderr)
        return 2
    try:
        issue = post(repo, title, body, token)
    except urllib.error.HTTPError as e:
        if e.code < 500:
            denied = e.code in (401, 403)
            print("share_scan_log: HTTP %d from GitHub%s; %s" % (
                e.code, " (GITHUB_TOKEN cannot open issues in the repository; README step 1)" if denied else "", later),
                file=sys.stderr)
            return 2 if denied else 1
        failure = "HTTP %d from GitHub" % e.code
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
        failure = str(e) or type(e).__name__
    else:
        opened = {"url": issue.get("html_url", ""), "number": issue.get("number"), "title": title}
        try:
            with open(record, "w", encoding="utf-8") as f:
                json.dump(opened, f)
        except OSError as e:
            print("share_scan_log: the issue is open, but %s could not be written (%s): look at the repository's issues "
                  "before this is run again for the file" % (record, e), file=sys.stderr)
        print(json.dumps(opened))
        return 0
    print("share_scan_log: %s: GitHub did not answer, and the issue may have been opened all the same. Look for \"%s\" among "
          "the issues of %s before running this again, which opens another" % (failure, title, repo), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
