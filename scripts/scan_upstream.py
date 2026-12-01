#!/usr/bin/env python3
"""List upstream changes that may need AMD follow-up (knowledge/dispatch.md).

Reads a local framework checkout (a full or blobless clone; a treeless clone fetches every blob on
demand and is slow). For each non-merge commit in the range it reports:

  new_cuda_gate       added lines that branch on CUDA (is_cuda(), device capability, "CUDA only" notes)
  cuda_first_feature  a [Feat]/[Perf] change, not AMD work, that adds a CUDA-only dependency (flashinfer,
                      DeepGEMM, FlashMLA, CUTLASS/CuTe, TRT-LLM, DeepEP, .cu/.cuh code) or a CUDA gate,
                      and touches no HIP/ROCm path
  new_model           a change that adds a model file (Day-0 support to check on AMD)

Changes tagged for another platform ([XPU], [NPU], [CPU], ...) are skipped.

  scan_upstream.py --repo-dir ~/sglang --days 7 [--fresh 5400] --out upstream.json [--md upstream.md]
  scan_upstream.py --repo-dir ~/sglang --since 2026-10-25 --out upstream.json
  scan_upstream.py --repo-dir ~/sglang --range b057d5b3f1..origin/main --out upstream.json

--days N is what a scan asks for: the commits the branch got in the last N days. That is not the commits made in
them, which --since gives: a commit's date says when it was made, and one made earlier that reached the branch in
those days as it was (a merge without a rewrite, a branch moved forward to it) is one the branch got. No date in
the history says when a commit reached a branch. GitHub keeps a record of the branch's updates (each push and
merge, with the commit before it and the time), so the range starts at the commit the branch was at before its
first update of those days, and has every commit that came after it, whenever it was made, up to the commit the
checkout is at. The repository is the checkout's origin, the branch its default one (--branch). What is listed is
what the checkout has, so the checkout has to be the branch: at a commit the record has the branch at after one of
those updates, which a checkout of another branch, or one from before those days, is not. The updates after that
commit reached the branch since the checkout was made: they are not in it, and the output counts them. --fresh S
says how old they may be (0, as without it: any age): a scan, which fetched the branch when it started and
collects for S seconds at most, gives that, and a checkout that lacks an update of more than S seconds ago is
then not the branch as the scan has to read it. Where the record cannot be read (GitHub out of reach, an origin that is not on GitHub, more updates
than are read), where the checkout is not at such a commit, is behind by more than --fresh, lacks the commit the
range starts at, or has a history cut short (a shallow clone has not every commit of a range, and nothing says
which it lacks), nothing is guessed: the script ends with exit 1 and says why. It reads GitHub through _github,
with GITHUB_TOKEN when set.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _github as gh  # noqa: E402

# `tensor.is_cuda` is True on ROCm too (PyTorch keeps the "cuda" device type), so only platform checks
# count: is_cuda() calls, _is_cuda flags, current_platform.is_cuda(), torch.version.cuda.
GATE_PATTERNS = [
    ("cuda_check", re.compile(r"(?<![.\w])_?is_cuda\b|\.is_cuda\(\)|torch\.version\.cuda")),
    ("nv_capability", re.compile(r"is_sm\d+_supported|is_blackwell|is_hopper|get_device_capability|"
                                 r"get_device_sm\(|\bsm_version\b")),
    ("unsupported_note", re.compile(r"cuda[- ]only|only (?:supported|available) on cuda|"
                                    r"not supported on (?:rocm|hip|amd)|rocm is not supported", re.I)),
    ("hip_excluded", re.compile(r"\bnot\s+_?is_hip\b|\bnot\s+is_hip\(\)")),
]
_AMD_WORDS = re.compile(r"\b(AMD|ROCm|HIP|aiter|gfx\d+|MI3\d\dX?|MI45\dX?|MoRI)\b", re.I)
_HIP_PATH = re.compile(r"(hip|rocm|aiter|amd|gfx)", re.I)
_HIP_LINE = re.compile(r"\b_?is_hip\b|is_hip\(\)|\baiter\b|rocm", re.I)
_CUDA_DEP = re.compile(r"\b(flashinfer|deep_gemm|deepgemm|flash_mla|cutlass|cute|cuda\.bindings|cuda-python|"
                       r"trtllm|tensorrt_llm|deep_ep|nvshmem|cublas\w*|cudnn)\b", re.I)
_CUDA_SRC = re.compile(r"\.(cu|cuh)$")
_MODEL_FILE = re.compile(r"/models?/[^/]+\.py$|/models/dits/[^/]+\.py$")
OTHER_PLATFORMS = {"xpu", "npu", "intel", "ascend", "musa", "cpu", "mps", "metal", "apple", "tpu", "hpu", "habana"}
_TAGS = re.compile(r"^((?:\[[^\]]+\]\s*)+)")
_PR = re.compile(r"\(#(\d+)\)\s*$")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
FEATURE_TAGS = {"feat", "feature", "perf"}


def parse_subject(subject: str) -> dict:
    m = _TAGS.match(subject)
    tags = re.findall(r"\[([^\]]+)\]", m.group(1)) if m else []
    pr = _PR.search(subject)
    lowered = [t.strip().lower() for t in tags]
    if tags:
        is_feature = any(t in FEATURE_TAGS for t in lowered)
    else:
        rest = re.sub(r"^[\w./\- ]+:\s*", "", subject)  # drop a leading "scope: "
        is_feature = bool(re.match(r"(support|add|enable)\b", rest, re.I))
    return {
        "tags": tags,
        "pr": int(pr.group(1)) if pr else None,
        "is_amd": any(t in ("amd", "rocm", "hip") for t in lowered) or bool(_AMD_WORDS.search(subject)),
        "other_platform": any(t in OTHER_PLATFORMS for t in lowered),
        "is_feature": is_feature,
    }


def parse_log(text: str) -> list[dict]:
    """Parse `git log -p --unified=0` output written with --format=%x1e%H%x1f%ad%x1f%an%x1f%s."""
    commits = []
    for rec in text.split("\x1e"):
        if not rec.strip():
            continue
        head, _, diff = rec.partition("\n")
        parts = head.split("\x1f")
        if len(parts) < 4:
            continue
        sha, date, author, subject = parts[0], parts[1], parts[2], "\x1f".join(parts[3:])
        files, new_files, gates, cuda_deps = [], [], [], []
        touches_hip = False
        cur, new_line, prev = None, 0, ""
        for line in diff.split("\n"):
            if line.startswith("+++ "):
                cur = line[6:] if line.startswith("+++ b/") else None
                if cur:
                    files.append(cur)
                    touches_hip = touches_hip or bool(_HIP_PATH.search(cur))
                    if prev.startswith("--- /dev/null"):
                        new_files.append(cur)
                    if _CUDA_SRC.search(cur) and not _HIP_PATH.search(cur):
                        cuda_deps.append(cur)
                prev = line
                continue
            prev = line
            h = _HUNK.match(line)
            if h:
                new_line = int(h.group(1))
                continue
            if line.startswith("+") and cur:
                added = line[1:]
                if _HIP_LINE.search(added):
                    touches_hip = True
                m = _CUDA_DEP.search(added)
                if m and not added.lstrip().startswith("#"):
                    cuda_deps.append(m.group(1).lower())
                for kind, pat in GATE_PATTERNS:
                    if pat.search(added):
                        gates.append({"kind": kind, "file": cur, "line": new_line, "text": added.strip()[:200]})
                        break
                new_line += 1
        info = parse_subject(subject)
        commits.append({"sha": sha, "date": date, "author": author, "subject": subject, "files": files,
                        "new_files": new_files, "touches_hip": touches_hip, "gates": gates,
                        "cuda_deps": sorted(set(cuda_deps))[:10], **info})
    return commits


def candidates(commits: list[dict]) -> list[dict]:
    out = []
    for c in commits:
        if c["is_amd"] or c["other_platform"]:
            continue
        kinds = []
        if c["gates"]:
            kinds.append("new_cuda_gate")
        if c["is_feature"] and not c["touches_hip"] and (c["cuda_deps"] or c["gates"]):
            kinds.append("cuda_first_feature")
        if any(_MODEL_FILE.search(f) for f in c["new_files"]):
            kinds.append("new_model")
        if kinds:
            out.append({"sha": c["sha"][:12], "date": c["date"], "pr": c["pr"], "subject": c["subject"],
                        "kinds": kinds, "cuda_deps": c["cuda_deps"], "gates": c["gates"][:10],
                        "new_files": c["new_files"][:10], "files": c["files"][:20]})
    return out


class NoRecord(Exception):
    """What the branch got in the last days cannot be established."""


# The periods GitHub lists a branch's updates for, in days: the shortest one that is longer than the days asked for
# is read, and the updates before those days are left out here. GitHub counts a period back from the moment it
# answers, which is after the days were counted here, a wait for its rate limit between the two at times: a period
# of just those days would lack the updates of their first moments, and the range would start after them.
PERIODS = ((1, "day"), (7, "week"), (30, "month"), (90, "quarter"), (365, "year"))
UPDATE_PAGES = 100  # pages of a hundred updates read at most


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace")


def github_repo(repo: Path) -> str:
    """owner/name of the checkout's origin when that is on GitHub, '' otherwise."""
    url = git(repo, "remote", "get-url", "origin").stdout.strip()
    m = re.match(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+/[^/]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else ""


def default_branch(repo: Path) -> str:
    """The branch origin/HEAD names (a scan reads the repository at origin/HEAD, or at origin/main), else main."""
    ref = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").stdout.strip()
    return ref.split("/", 1)[1] if "/" in ref else "main"


def when(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def landed_since(repo: Path, days: int, branch: str = "", now: dt.datetime | None = None, listing=None,
                 fresh: int | None = None) -> tuple[list[str], str]:
    """(the revisions for git log, what they are in words) of the commits the branch got in the last `days` days: those
    after the commit it was at before its first update of those days, by GitHub's record of its updates, up to the
    commit the checkout is at, which the record has the branch at after one of them. `fresh`: the seconds the
    checkout may be behind the branch, by the time of the first update it lacks; None for any. NoRecord when that
    cannot be established: nothing is guessed from the dates of the commits, or from where the checkout happens to be."""
    full = github_repo(repo)
    if not full:
        raise NoRecord("the checkout's origin is not a repository on GitHub, and nothing else records when its branch got a "
                       "commit: give --since (the commits made since a time) or --range")
    periods = [name for most, name in PERIODS if days < most]
    if not periods:
        raise NoRecord("GitHub lists a branch's updates for a year at most, and the period read has to be longer than the "
                       "days asked for: --days %d is too many" % days)
    branch = branch or default_branch(repo)
    if git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        raise NoRecord("the checkout's history is cut short (a shallow clone): it has not every commit of a range, and nothing says "
                       "which it lacks. Fetch it whole (git fetch --unshallow)")
    head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").stdout.strip()
    if not head:
        raise NoRecord("the checkout is at no commit")
    now = now or dt.datetime.now(dt.timezone.utc)
    then = now - dt.timedelta(days=days)
    said = then.strftime("%Y-%m-%dT%H:%M:%SZ")
    # The updates of those days come newest first. What is listed is what the checkout has, up to the commit it is
    # at: that is what the branch got only where the branch was at that commit after one of them (`here`). The
    # updates after that one (`later` of them, the first being `missed`) reached the branch since the checkout was
    # made, and are not in it. `first`: the first update of those days. `reached`: whether all of them were read.
    first, here, later, missed, reached = None, None, 0, None, False
    pages = (listing or gh.follow)(f"/repos/{full}/activity", {"ref": f"refs/heads/{branch}", "time_period": periods[0], "per_page": 100},
                                   UPDATE_PAGES)
    for page, more in pages:
        if not isinstance(page, list) or not all(isinstance(u, dict) and u.get("timestamp") and u.get("before") and u.get("after")
                                                 for u in page):
            raise NoRecord(f"GitHub gave no list of the updates of {branch} in {full}")
        for update in page:
            if when(update["timestamp"]) < then:
                reached = True
                break
            if here is None and update["after"] != head:
                later, missed = later + 1, update
                continue
            here = here or update
            first = update
        if reached or not more:
            reached = True
            break
    if not reached:
        raise NoRecord(f"{branch} of {full} has more updates in the last {days} days than the {UPDATE_PAGES * 100} that are read")
    if not later and first is None:
        return ["HEAD..HEAD"], f"the last {days} days: {branch} of {full} got nothing since {said}"
    if here is None:
        raise NoRecord(f"the checkout is at {head[:12]}, where {branch} of {full} was after none of its {later} "
                       f"update{'' if later == 1 else 's'} of the last {days} days: what it has is not what {branch} got in them. "
                       f"Check out {branch} as origin has it now (fetched), or name the branch the checkout is at (--branch)")
    lacks = f"{later} later update{'' if later == 1 else 's'} of the branch"
    if later and fresh is not None and now - when(missed["timestamp"]) > dt.timedelta(seconds=fresh):
        raise NoRecord(f"the checkout is at {head[:12]}, where {branch} of {full} was until {missed['timestamp']}: it lacks {lacks}, "
                       f"the first from more than {fresh} seconds ago (--fresh). Fetch origin, and check out {branch} as it is now")
    upto = f", up to {head[:12]}, where it has been since {here['timestamp']}" + (
        f" ({lacks} {'is' if later == 1 else 'are'} not in this checkout, the first of {missed['timestamp']})" if later else "")
    base = first["before"]
    if not base.strip("0"):  # the branch itself is of those days: all it has
        return ["HEAD"], f"the last {days} days: {branch} of {full} was created in them ({first['timestamp']}), with all it has{upto}"
    if git(repo, "cat-file", "-e", base + "^{commit}").returncode:
        raise NoRecord(f"this checkout lacks commit {base[:12]}, which {branch} of {full} was at before {first['timestamp']}: fetch origin")
    return [f"{base}..HEAD"], (f"the last {days} days: what {branch} of {full} got after {base[:12]}, where it was before its first "
                               f"update since {said}{upto}")


def git_log(repo: Path, rev: list[str], paths: list[str]) -> str:
    cmd = ["git", "-C", str(repo), "log", "--no-merges", "--date=iso-strict",
           "--format=%x1e%H%x1f%ad%x1f%an%x1f%s", "-p", "--unified=0", "--no-color", *rev, "--", *paths]
    return subprocess.run(cmd, check=True, capture_output=True, text=True, errors="replace").stdout


def to_markdown(res: dict) -> str:
    lines = [f"Range `{res['range']}`: {res['commits_scanned']} commits, {len(res['candidates'])} candidates.\n",
             "| Date | PR | Kinds | Subject |", "|---|---|---|---|"]
    for c in res["candidates"]:
        pr = f"#{c['pr']}" if c["pr"] else c["sha"]
        lines.append(f"| {c['date'][:10]} | {pr} | {', '.join(c['kinds'])} | {c['subject'].replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-dir", required=True, type=Path)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--days", type=int, help="the commits the branch got in the last N days, whenever they were made, by "
                   "GitHub's record of its updates (a scan: 7)")
    g.add_argument("--since", help="date (YYYY-MM-DD) or any git --since value: the commits made since")
    g.add_argument("--range", help="revision range, e.g. <last-scan-sha>..origin/main")
    ap.add_argument("--branch", default="", help="with --days: the branch whose updates are read (default: origin's HEAD, else main)")
    ap.add_argument("--fresh", type=int, metavar="SECONDS", help="with --days: the checkout may lack only what the branch got in the "
                    "last SECONDS seconds (a scan: the time its collection has; default, and 0: any, and the output counts the updates)")
    ap.add_argument("--paths", nargs="*", default=["python/"], help="pathspecs to scan (default python/)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--md")
    a = ap.parse_args()

    if a.days is not None and a.days < 1:
        ap.error("--days takes a number of days, 1 or more")
    if a.fresh is not None and (a.days is None or a.fresh < 0):
        ap.error("--fresh takes a number of seconds (0: any), and goes with --days")
    try:
        rev, said = ([a.range], a.range) if a.range else ([f"--since={a.since}"], f"since {a.since}") if a.since \
            else landed_since(a.repo_dir, a.days, a.branch, fresh=a.fresh or None)
    except (NoRecord, urllib.error.URLError, OSError, ValueError, KeyError) as e:
        # Not collected: what the branch got in those days is not known, and a list by the commits' dates would pass for it.
        print(f"[scan_upstream] what the branch got in the last {a.days} days cannot be established: {e}", file=sys.stderr)
        return 1
    commits = parse_log(git_log(a.repo_dir, rev, a.paths))
    res = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "repo_dir": str(a.repo_dir), "range": said,
           "commits_scanned": len(commits), "amd_commits": sum(c["is_amd"] for c in commits),
           "candidates": candidates(commits)}
    Path(a.out).write_text(json.dumps(res, indent=1, ensure_ascii=False))
    if a.md:
        Path(a.md).write_text(to_markdown(res))
    print(f"[scan_upstream] {len(commits)} commits, {len(res['candidates'])} candidates -> {a.out} ({said})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
