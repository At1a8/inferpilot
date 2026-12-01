#!/usr/bin/env python3
"""Run one step of a scan's collection until it ends well, a few times at most.

    python3 scripts/retry.py --name issues --log RUN_DIR/collect.log -- \\
        python3 scripts/scan_issues.py --out RUN_DIR/issues.json

A scan's report is of everything the scan set out to collect, or there is none. So a step that does not end with
exit 0 (GitHub out of reach, a search it answered in part, a clone that cannot be fetched) is not passed over: it
is said, in --log and on stderr, and run again, --retries times (3) after the first, with a pause between that
grows (--wait seconds, times the attempt). One that ends well says so in --log, with the attempt it took.

A step that hangs has not ended well either: one that runs longer than --timeout seconds (1800; 0 for no limit) is
stopped, and counts as a failed attempt like any other. Each attempt runs as a process group of its own, and what
is stopped is the group: a command that failed, or ran out of time, leaves no process of its own holding a lock or
writing to the checkout beside the next attempt. Nor does one outlive this script: stopped by a signal, it stops
the group first, and where it is killed outright the group's leader, which runs the command and looks every half
second whether this script is still there, ends the group itself.

--deadline <YYYY-MM-DDTHH:MM:SSZ> is one limit for all the steps of a collection, given to each of them: no attempt
is begun at or after it, none is begun again when the pause before it would reach it, and one that is running then
is stopped. Whoever runs the steps (the scout, which has a time of its own to answer in) so has the time left to
say which step gave out, and why.

A step that still fails ends with its last exit code, and the last line on stderr says which step, after how many
retries, and why: the last line the command wrote on stderr. The scout returns that line as the scan's error
(roles/scout.md), and the run ends there, with no report. Standard library only.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import os
import signal
import subprocess
import sys
import threading
import time

TAIL = 20   # lines of the command's stderr kept, for the reason
LOOK = 0.5  # seconds between two looks of an attempt's leader at whether this script is still there


def stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def note(log: str, line: str) -> None:
    """One line of the collection's log, with its time, and on stderr as well."""
    print("retry: %s" % line, file=sys.stderr, flush=True)
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (stamp(), line))


def stop(proc: subprocess.Popen) -> None:
    """End an attempt: its leader, the command and every process that started, which are one process group."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:  # none of them is left
        pass
    try:
        proc.kill()
    except OSError:
        pass


def lead(parent: int, command: list) -> int:
    """An attempt, from within: this process is the leader of the attempt's process group (run starts it so), runs
    the command in it and ends with the command's exit code; for one a signal ended, which has none, with 128 and
    the signal's number, and says which.
    The script that started the attempt stops the group when it has to (stop). Where that script is gone without
    having done so, killed outright, nobody would: this leader looks for it while the command runs, and ends the
    group, itself with it."""
    try:
        proc = subprocess.Popen(command)
    except OSError as e:
        print("cannot be started: %s" % e, file=sys.stderr)
        return 127
    while True:
        try:
            code = proc.wait(timeout=LOOK)
            if code >= 0:
                return code
            names = {s.value: s.name for s in signal.Signals}
            print("ended by signal %d%s" % (-code, " (%s)" % names[-code] if -code in names else ""), file=sys.stderr)
            return 128 - code
        except subprocess.TimeoutExpired:
            if os.getppid() != parent:  # (a process whose parent is gone gets another one)
                os.killpg(0, signal.SIGKILL)


def run(command: list, timeout: float = 0) -> tuple:
    """(exit code, the last lines the command wrote on stderr). Its stdout is this one's; its stderr is passed on as
    it comes, and kept for the reason. A command that cannot be started has failed, with why, and so has one that
    is still running after `timeout` seconds (0: no limit): it is stopped, and the reason says so. A command that
    did not end well leaves nothing running: the processes it started are stopped with it."""
    tail: collections.deque = collections.deque(maxlen=TAIL)
    # The attempt is a process group, and a session, of its own, led by this script in another role (lead).
    attempt = [sys.executable, os.path.abspath(__file__), "--lead-for", str(os.getpid()), "--", *command]
    try:
        proc = subprocess.Popen(attempt, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace",
                                start_new_session=True)  # (nothing to ask of anybody: a step that would wait for an answer fails)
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
        stop(proc)
        proc.wait()
        reader.join(5)
        return 124, list(tail) + ["stopped: still running after %g s" % timeout]
    except BaseException:  # this script is being stopped: its command, and what that started, go with it
        stop(proc)
        raise
    if code != 0:
        stop(proc)  # what a command that failed left running does not run on beside the next attempt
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
    args = sys.argv[1:] if argv is None else list(argv)
    if len(args) > 3 and args[0] == "--lead-for" and args[1].isdigit() and args[2] == "--":
        return lead(int(args[1]), args[3:])  # an attempt's leader, as run starts it: this script's own use
    ap = argparse.ArgumentParser(description="Run a step of a scan's collection until it ends well, a few times at most.")
    ap.add_argument("--name", required=True, help="the step, as the log and the error name it (ci, issues, upstream, dashboard)")
    ap.add_argument("--log", default="", help="the collection's log, which gets a line for every attempt (RUN_DIR/collect.log)")
    ap.add_argument("--retries", type=int, default=3, help="times the step is run again after it failed (default: 3)")
    ap.add_argument("--wait", type=float, default=20, help="seconds before the first retry; the n-th waits n times that (default: 20)")
    ap.add_argument("--timeout", type=float, default=1800, help="seconds an attempt may run before it is stopped and counts as "
                    "failed (default: 1800; 0: no limit)")
    ap.add_argument("--deadline", default="", metavar="YYYY-MM-DDTHH:MM:SSZ",
                    help="the time (UTC) no attempt is begun at or runs past: one limit for all the steps of a collection")
    ap.add_argument("command", nargs=argparse.REMAINDER, help="after --: the command of the step")
    a = ap.parse_args(args)
    command = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not command:
        ap.error("no command: give it after --")
    retries = max(0, a.retries)
    try:
        deadline = dt.datetime.strptime(a.deadline, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc) if a.deadline else None
    except ValueError:
        ap.error("--deadline takes a time as YYYY-MM-DDTHH:MM:SSZ (UTC), not %r" % a.deadline)

    def left() -> float:
        """Seconds to the deadline; without one, more than any attempt takes."""
        return (deadline - dt.datetime.now(dt.timezone.utc)).total_seconds() if deadline else float("inf")

    # Stopped by a signal, this script ends as by an exception, so that the command it runs is stopped with it (run).
    def ended(signum, frame):
        raise SystemExit(128 + signum)

    caught = {}
    if threading.current_thread() is threading.main_thread():
        caught = {s: signal.signal(s, ended) for s in (signal.SIGTERM, signal.SIGHUP)}
    try:
        code, tail, attempt, late = 1, [], 0, ""
        over = "out of time: the collection's deadline, %s, has passed" % a.deadline
        while attempt <= retries:
            if left() <= 0:
                late = over
                break
            attempt += 1
            limits = [s for s in (a.timeout, left()) if 0 < s < float("inf")]
            code, tail = run(command, min(limits) if limits else 0)
            if code == 0:
                note(a.log, "%s: collected%s" % (a.name, "" if attempt == 1 else " on retry %d" % (attempt - 1)))
                return 0
            if attempt <= retries:
                pause = max(0.0, a.wait) * attempt
                if left() <= pause:  # the next attempt could not be begun in time: none is announced, or waited for
                    late = over
                    break
                note(a.log, "%s: attempt %d failed (%s); retry %d of %d in %g s" % (
                    a.name, attempt, reason(code, tail), attempt, retries, pause))
                rest(pause)
        if not attempt:  # the deadline had passed before the step was begun
            note(a.log, "%s: not collected: not begun (%s)" % (a.name, late))
            return 124
        tried = attempt - 1
        note(a.log, "%s: not collected after %d retr%s (%s)%s" % (
            a.name, tried, "y" if tried == 1 else "ies", reason(code, tail), "; " + late if late else ""))
        return code if 0 < code < 256 else 1
    finally:
        for s, handler in caught.items():
            signal.signal(s, handler)


if __name__ == "__main__":
    sys.exit(main())
