#!/usr/bin/env python3
"""Run one step of a scan's collection until it ends well, a few times at most.

    python3 scripts/retry.py --name issues --log RUN_DIR/collect.log -- \\
        python3 scripts/scan_issues.py --out RUN_DIR/issues.json

A scan's report is of everything the scan set out to collect, or there is none. So a step that does not end with
exit 0 (GitHub out of reach, a search it answered in part, a clone that cannot be fetched) is not passed over: it
is said, in --log and on stderr, and run again, --retries times (3) after the first, with a pause between that
grows (--wait seconds, times the attempt). One that ends well says so in --log, with the attempt it took.

A step that hangs has not ended well either: one that runs longer than --timeout seconds (1800; 0 for no limit) is
stopped, and counts as a failed attempt like any other.

A step that still fails ends with its last exit code, and the last line on stderr says which step, after how many
retries, and why: the last line the command wrote on stderr. The scout returns that line as the scan's error
(roles/scout.md), and the run ends there, with no report. Standard library only.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import subprocess
import sys
import threading
import time

TAIL = 20  # lines of the command's stderr kept, for the reason


def stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def note(log: str, line: str) -> None:
    """One line of the collection's log, with its time, and on stderr as well."""
    print("retry: %s" % line, file=sys.stderr, flush=True)
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (stamp(), line))


def run(command: list, timeout: float = 0) -> tuple:
    """(exit code, the last lines the command wrote on stderr). Its stdout is this one's; its stderr is passed on as
    it comes, and kept for the reason. A command that cannot be started has failed, with why, and so has one that
    is still running after `timeout` seconds (0: no limit): it is stopped, and the reason says so."""
    tail: collections.deque = collections.deque(maxlen=TAIL)
    try:
        proc = subprocess.Popen(command, stderr=subprocess.PIPE, text=True, errors="replace")
    except OSError as e:
        return 127, ["cannot be started: %s" % e]

    def pump() -> None:
        for line in proc.stderr:
            sys.stderr.write(line)
            sys.stderr.flush()
            if line.strip():
                tail.append(line.rstrip("\n"))

    # Read apart from the wait: a command that is stopped may leave a child of its own that holds the pipe open,
    # and the wait for the command must not hang on what that child may still write.
    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout if timeout > 0 else None)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        reader.join(5)
        return 124, list(tail) + ["stopped: still running after %g s" % timeout]
    reader.join(5)
    return code, list(tail)


def rest(seconds: float) -> None:
    """The pause before a retry (apart from the waiting a subprocess does, which sleeps as well)."""
    time.sleep(seconds)


def reason(code: int, tail: list) -> str:
    """Why an attempt failed, in a line: its exit code and the last thing it said."""
    last = " ".join(tail[-1].split())[:400] if tail else "it said nothing on stderr"
    return "exit %d: %s" % (code, last)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run a step of a scan's collection until it ends well, a few times at most.")
    ap.add_argument("--name", required=True, help="the step, as the log and the error name it (ci, issues, upstream, dashboard)")
    ap.add_argument("--log", default="", help="the collection's log, which gets a line for every attempt (RUN_DIR/collect.log)")
    ap.add_argument("--retries", type=int, default=3, help="times the step is run again after it failed (default: 3)")
    ap.add_argument("--wait", type=float, default=20, help="seconds before the first retry; the n-th waits n times that (default: 20)")
    ap.add_argument("--timeout", type=float, default=1800, help="seconds an attempt may run before it is stopped and counts as "
                    "failed (default: 1800; 0: no limit)")
    ap.add_argument("command", nargs=argparse.REMAINDER, help="after --: the command of the step")
    a = ap.parse_args(argv)
    command = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not command:
        ap.error("no command: give it after --")
    retries = max(0, a.retries)
    code, tail = 1, []
    for attempt in range(1, retries + 2):
        code, tail = run(command, a.timeout)
        if code == 0:
            note(a.log, "%s: collected%s" % (a.name, "" if attempt == 1 else " on retry %d" % (attempt - 1)))
            return 0
        if attempt <= retries:
            pause = max(0.0, a.wait) * attempt
            note(a.log, "%s: attempt %d failed (%s); retry %d of %d in %g s" % (
                a.name, attempt, reason(code, tail), attempt, retries, pause))
            rest(pause)
    note(a.log, "%s: not collected after %d retr%s (%s)" % (a.name, retries, "y" if retries == 1 else "ies", reason(code, tail)))
    return code if 0 < code < 256 else 1  # (a command a signal ended has a negative one)


if __name__ == "__main__":
    sys.exit(main())
