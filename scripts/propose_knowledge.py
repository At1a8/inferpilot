#!/usr/bin/env python3
"""Propose the curator's knowledge/ changes as a pull request to InferPilot's own repository.

    python3 scripts/propose_knowledge.py --run-dir RUN_DIR --body RUN_DIR/knowledge_pr.md
    python3 scripts/propose_knowledge.py --run-dir RUN_DIR --body RUN_DIR/knowledge_pr.md --dry-run
    python3 scripts/propose_knowledge.py --run-dir RUN_DIR --body RUN_DIR/knowledge_pr.md --patch RUN_DIR/knowledge.patch
    python3 scripts/propose_knowledge.py --run-dir RUN_DIR [--body RUN_DIR/knowledge_pr.md] --table RUN_DIR/model_support.json

Only changes under knowledge/ go in. They are applied as a patch onto the current origin/main in a
throwaway worktree, committed on inferpilot/knowledge/<run directory name> and pushed there, never to main;
the pull request targets main and a human merges it. Once it is open, those files are restored in the
checkout, so later runs read knowledge/ as merged, not as proposed; a re-run updates the same branch
and pull request. It pushes with GITHUB_TOKEN, the token every GitHub script of InferPilot uses, which needs
Contents and Pull requests: read and write on this repository (README step 1). The repository is public: added lines or a body that name a
local path, this machine or an internal site stop it, as in scripts/scan_log.py. Without the token,
or on any failure, the changes stay where they are. Standard library and git only.

Once the lines it adds and the paths it touches name nothing local, the patch is also written to
RUN_DIR/knowledge.patch, with the machine's name, the directories it mounts storage on and the files the
patch was made against ahead of it (git apply skips them): --patch proposes it later, from any checkout, a
shallow one too (the one that saved it, holding just those edits still, is restored as above), and holds the
patch and the description against the machine that made it, its name and its local paths, as well as its
own. --dry-run writes no patch; a change that is refused, or that no patch can be made of, moves an earlier
knowledge.patch, which lacks its edits, to knowledge.patch.earlier. It outlives the task's container only
where RUN_DIR does, on a host mount (an exp_root outside the container). A patch that makes a symbolic link
or holds a binary file or text that is not UTF-8 is refused, and so is one that edits known_issues.md when
neither it nor the checkout has the file it was made against (exit 4). Runs started from the same main give
their new known issues the same next KI- number: a number main has taken since is replaced, in the entry
and in every line the patch adds, by the next free one on main, and the pull request says which
("renumbered"); a file of the run named after the issue (spinoff/KI-007.md) keeps its name. New entries
main added are kept beside this run's; an existing entry that main and the patch both changed, on the same
lines or not, stops it (exit 4) for a human to reconcile.

--table, after a scan: the model support dashboard's table (knowledge/model_support.json) as the scan's dashboard
gives it (scripts/model_support.py, table_from) goes into the same pull request, with other changes or alone
(--body is for those: the table gets a section of its own in the description, the cells that changed with the
pull requests that moved, and no words from outside). The table is made in the throwaway worktree, on main's table
as it is then, and the checkout's file is neither read nor written for it: no scan, and no other run's curator,
reads a table that no human merged. Only a scan that read everything gives a table, and only one that started
from the table main has; a change under knowledge/ that edits the table itself is proposed as it is, and the scan
then gives none; nor does it where the table's new lines or its section would name something local. What became
of it is printed under `table`: `proposed` true with the cells that changed, the time the table is read as of and
the cells it keeps its time for, or false with `why`. A scan that gives no table, with no other change, proposes
nothing (`action: none`); so does a run without the token, whose next scan gives its table again. Run again with
nothing changed under knowledge/ while this run's pull request is open, it leaves that as it is and answers for
it (`action: kept`, with its `files`, and under `table` only whether the table is among them): an earlier attempt
of the run opened it, with what the curator had changed then.
"""
from __future__ import annotations

import argparse
import base64
import codecs
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model_support  # noqa: E402
from scan_log import ISSUE_LIMIT, default_repo, leaks, local_paths, mounted_roots, this_host  # noqa: E402

INFERPILOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKER = "<!-- inferpilot:knowledge -->"
AUTHOR = ["-c", "user.name=InferPilot curator", "-c", "user.email=inferpilot-curator@users.noreply.github.com"]
KNOWN = "knowledge/known_issues.md"
TABLE = "knowledge/model_support.json"  # the model support dashboard's table (scripts/model_support.py)
KI_HEADING = re.compile(r"^## (KI-(\d+))\b", re.M)
KI_REF = re.compile(r"\bKI-\d+\b")
# What a known issue is written together with: a path, a file's name, a list of issues.
WORD = re.compile(r"[\w./-]+")
KI_LIST = re.compile(r"KI-\d+(?:/KI-\d+)+")
ORIGIN = re.compile(r"\Aorigin (\S+)\n")
MOUNTS = re.compile(r"\Amounts (.*)\n")
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
BINARY = re.compile(r"^(?:GIT binary patch|Binary files .* differ)$", re.M)
PREIMAGE = re.compile(r"^preimage ([0-9a-f]{40,64}) ([A-Za-z0-9+/=]+)$", re.M)
SYMLINK = re.compile(r"^(?:(?:new file|new|old|deleted file) mode|index [0-9a-f]+\.\.[0-9a-f]+) 120000$", re.M)


def api(method: str, path: str, token: str, data: dict | None = None):
    req = urllib.request.Request("https://api.github.com" + path, method=method,
                                 data=json.dumps(data).encode() if data else None,
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "inferpilot-curator",
                                          "Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def git(repo: str, *args, check: bool = True, env: dict | None = None) -> str:
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                       env={**os.environ, **(env or {})})
    if check and p.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args[:2]), (p.stderr or p.stdout).strip()[:300]))
    return p.stdout


def changed(inferpilot: str) -> tuple[list, list]:
    """(tracked, untracked) paths under knowledge/ that differ from HEAD."""
    tracked, untracked = [], []
    entries = iter(git(inferpilot, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", "knowledge/").split("\0"))
    for e in entries:
        if len(e) <= 3:
            continue
        (untracked if e[:2] == "??" else tracked).append(e[3:])
        if e[0] in "RC":
            tracked.append(next(entries, ""))  # a rename's source: gone from the tree
    return [t for t in tracked if t], untracked


def patch(inferpilot: str, tracked: list, untracked: list) -> str:
    out = git(inferpilot, "diff", "HEAD", "--binary", "--full-index", "--", *tracked) if tracked else ""
    for f in untracked:
        out += git(inferpilot, "diff", "--no-index", "--binary", "--full-index", "--", "/dev/null", f, check=False)
    return with_preimages(inferpilot, out)


def with_preimages(inferpilot: str, diff: str) -> str:
    """The patch with the files it was made against ahead of it, where git apply skips what it reads: a
    three-way apply needs them, and a later checkout, a shallow one above all, may not have them."""
    head = []
    for sha in dict.fromkeys(re.findall(r"^index ([0-9a-f]+)\.\.", diff, re.M)):
        p = subprocess.run(["git", "-C", inferpilot, "cat-file", "blob", sha], capture_output=True)
        if set(sha) != {"0"} and p.returncode == 0:
            head.append("preimage %s %s\n" % (sha, base64.b64encode(zlib.compress(p.stdout, 9)).decode()))
    return "".join(head) + diff


def store_preimages(repo: str, diff: str) -> None:
    """Into the repository's objects, the files the patch was made against that it lacks."""
    for sha, data in PREIMAGE.findall(diff):
        if subprocess.run(["git", "-C", repo, "cat-file", "-e", sha + "^{blob}"], capture_output=True).returncode == 0:
            continue
        try:
            content = zlib.decompress(base64.b64decode(data))
        except (zlib.error, ValueError):
            content = None
        p = subprocess.run(["git", "-C", repo, "hash-object", "-w", "--stdin"], input=content or b"", capture_output=True)
        if content is None or p.returncode != 0 or p.stdout.decode().strip() != sha:
            raise RuntimeError("the patch's copy of the file it was made against (%s) is damaged" % sha[:12])


def hunk_lines(diff: str):
    """The patch's lines, each with what it is: "+", "-" or " " for a line of a hunk (added, removed, context),
    "" for any other. Read by the hunks' own counts: inside one, a line that begins with ++ or -- is an added
    or a removed line, not a file header."""
    old = new = 0
    for line in diff.split("\n"):
        kind = ""
        if old <= 0 and new <= 0:
            m = HUNK.match(line)
            if m:
                old, new = int(m.group(1) or 1), int(m.group(2) or 1)
        elif line.startswith("+"):
            kind, new = "+", new - 1
        elif line.startswith("-"):
            kind, old = "-", old - 1
        elif not line.startswith("\\"):  # not "\ No newline at end of file"
            kind, old, new = " ", old - 1, new - 1
        yield kind, line


def added(diff: str) -> str:
    """The lines the patch adds."""
    return "\n".join(line[1:] for kind, line in hunk_lines(diff) if kind == "+")


def outside_git(args: list, diff: str, files: dict | None = None) -> tuple[subprocess.CompletedProcess, dict]:
    """git apply on the patch in a directory no repository holds, with `files` in it: git's answer, and
    those of the files that are still regular files after it."""
    with tempfile.TemporaryDirectory() as d:
        for name, text in (files or {}).items():
            os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
            with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                f.write(text)
        p = subprocess.run(["git", "apply", *args, "-"], cwd=d, input=diff.encode("utf-8", "surrogateescape"),
                           capture_output=True, env={**os.environ, "GIT_CEILING_DIRECTORIES": os.path.dirname(d)})
        after = {}
        for name in files or {}:
            path = os.path.join(d, name)
            if os.path.isfile(path) and not os.path.islink(path):
                with open(path, encoding="utf-8") as f:
                    after[name] = f.read()
        return p, after


def unquote(name: str) -> str:
    """A path as a git header writes it: in C quotes when it has to be."""
    if len(name) > 1 and name[0] == name[-1] == '"':
        return codecs.escape_decode(name[1:-1].encode("utf-8", "surrogateescape"))[0].decode("utf-8", "surrogateescape")
    return name


def patched(diff: str) -> list:
    """The paths a patch touches, as git reads them (a quoted name, one with a space), a rename's source too."""
    p, _ = outside_git(["--numstat", "-z"], diff)
    names = [r.split("\t", 2)[2] for r in p.stdout.decode("utf-8", "surrogateescape").split("\0")
             if r.count("\t") >= 2] if p.returncode == 0 else []
    names += [unquote(n) for n in re.findall(r"^(?:rename|copy) from (.+)$", diff, re.M)]
    return sorted({n for n in names if n})


def entries(text: str) -> dict:
    """The known issues by number, each its lines without blank ones; the text before the first under ""."""
    out, key = {"": []}, ""
    for line in text.splitlines():
        m = KI_HEADING.match(line)
        if m:
            key = m.group(1)
            out[key] = []
        if line.strip():
            out[key].append(line.rstrip())
    return {k: "\n".join(v) for k, v in out.items()}


def changed_on_both(pre: str, main: str, post: str) -> list:
    """The entries of the file the patch was made against that main and the patch each changed their own way."""
    a, b, c = entries(pre), entries(main), entries(post)
    return [k or "the text before the first entry" for k in a if a[k] != b.get(k) and a[k] != c.get(k) and b.get(k) != c.get(k)]


def applied(diff: str, pre: str) -> str | None:
    """known_issues.md as the patch leaves the file it was made against; None when it does not apply there."""
    p, after = outside_git(["--include=" + KNOWN], diff, {KNOWN: pre})
    return after.get(KNOWN) if p.returncode == 0 else None


def renumber(diff: str, ours: str, main: str) -> tuple[str, dict]:
    """New known issues of the patch (headings it adds to known_issues.md that neither `ours`, the file it was
    made against, nor its own context and removed lines have) whose number `main` has taken: each gets the
    next free number on main, in every line the patch adds."""
    had, taken = {m[0] for m in KI_HEADING.findall(ours)}, {m[0] for m in KI_HEADING.findall(main)}
    adds, in_known = [], False
    for kind, line in hunk_lines(diff):
        if not kind and line.startswith("diff --git "):
            in_known = line.endswith(" b/" + KNOWN)
        elif kind and in_known:
            m = KI_HEADING.match(line[1:])
            if m:
                (adds.append if kind == "+" else had.add)(m.group(1))
    new = [ki for ki in dict.fromkeys(adds) if ki not in had]
    used = taken | had | set(new)
    nxt = max([int(k[3:]) for k in used] + [0]) + 1
    mapping = {}
    for ki in new:
        if ki in taken:
            mapping[ki] = "KI-%03d" % nxt
            nxt += 1
    if not mapping:
        return diff, {}
    return "\n".join("+" + renumbered(line[1:], mapping) if kind == "+" else line for kind, line in hunk_lines(diff)), mapping


def renumbered(text: str, mapping: dict) -> str:
    """The text with each known issue it names under its new number. A file or a directory of the run that is
    named after one keeps its name (spinoff/KI-007.md, KI-007-draft.md, logs/KI-007/x.log): what has an
    extension, or a slash that is not between two issues (KI-006/KI-007)."""
    def word(m: re.Match) -> str:
        name = m.group(0).rstrip(".")
        if "KI-" not in name or re.search(r"\.[A-Za-z0-9]+$", name) or "/" in name and not KI_LIST.fullmatch(name):
            return m.group(0)
        return KI_REF.sub(lambda ki: mapping.get(ki.group(0), ki.group(0)), m.group(0))
    return WORD.sub(word, text)


def preimage_sha(diff: str, path: str) -> str:
    """The blob the patch's index line names as the file it was made against; empty for a file it creates."""
    m = re.search(r"^diff --git a/%s b/%s\n(?:(?!diff --git ).*\n)*?index ([0-9a-f]+)\.\." % (re.escape(path), re.escape(path)),
                  diff, re.M)
    return m.group(1) if m and set(m.group(1)) != {"0"} else ""


def preimage(inferpilot: str, diff: str, path: str) -> str:
    """The file the patch was made against: its blob from the patch's index line (--binary writes it whole).
    Empty when this checkout lacks the blob: its HEAD may already hold main's entries under the same numbers."""
    sha = preimage_sha(diff, path)
    return git(inferpilot, "cat-file", "-p", sha, check=False) if sha else ""


def new_entries(extra: list, rest: str) -> bool:
    """Lines a side added after the base's that are whole new known issues: from a heading on, and up to
    where an entry ends (`rest`, the next line with text after the conflict, is a heading or nothing)."""
    filled = [l for l in extra if l.strip()]
    return not filled or bool(KI_HEADING.match(filled[0])) and (not rest or rest.startswith("## "))


def resolve_appends(text: str) -> str | None:
    """The known issues after a three-way apply with diff3 conflicts. A conflict where one side kept the base's
    lines and added only whole new entries after them, where an entry ends (or both added at the same such
    place), keeps both, main's first where it can; None otherwise: lines added inside an entry, or the base's
    lines changed on both sides."""
    lines = text.splitlines(keepends=True)
    out, block, part = [], None, ""
    for i, line in enumerate(lines):
        if block is None:
            if line.startswith("<<<<<<< "):
                block, part = {"ours": [], "base": [], "theirs": []}, "ours"
            else:
                out.append(line)
        elif part == "ours" and line.startswith("||||||| "):
            part = "base"
        elif part == "base" and line.rstrip("\n") == "=======":
            part = "theirs"
        elif part == "theirs" and line.startswith(">>>>>>> "):
            ours, base, theirs = block["ours"], block["base"], block["theirs"]
            rest = next((l for l in lines[i + 1:] if l.strip()), "")
            if theirs[:len(base)] == base and new_entries(theirs[len(base):], rest):
                out += ours + theirs[len(base):]
            elif ours[:len(base)] == base and new_entries(ours[len(base):], rest):
                out += theirs + ours[len(base):]
            else:
                return None
            block = None
        elif part == "ours" and line.rstrip("\n") == "=======":
            return None  # no base section: not diff3, so nothing tells an addition from an edit
        else:
            block[part].append(line)
    return None if block is not None else "".join(out)


def with_renumbering(body: str, mapping: dict) -> str:
    if not mapping:
        return body
    pairs = ", ".join("%s is %s here" % (k, v) for k, v in mapping.items())
    return renumbered(body, mapping).rstrip() + "\n\nNumbered against main when proposed: %s; the run's own files keep %s.\n" % (
        pairs, ", ".join(mapping))


def note_room(diff: str, body: str) -> int:
    """The most a description grows by where known issues of the patch are numbered against main (with_renumbering):
    the note that names them, and their numbers in the description's own words."""
    new = [m[0] for m in KI_HEADING.findall(added(diff))]
    return 80 + sum(3 * len(ki) + 21 for ki in new) + 2 * len(KI_REF.findall(body)) if new else 0


def roots_of(line: str) -> tuple:
    """The directories a saved patch says the machine that made it mounts storage on."""
    try:
        roots = json.loads(line)
    except ValueError:
        roots = None
    if not isinstance(roots, list) or not all(isinstance(r, str) for r in roots):
        raise ValueError("the patch's mounts line is not a list of directory names")
    return tuple(r for r in roots if r)


def not_utf8(inferpilot: str, files: list) -> list:
    """Those of the checkout's files that are there and are not UTF-8 text."""
    out = []
    for name in files:
        path = os.path.join(inferpilot, name)
        if os.path.isfile(path) and not os.path.islink(path):
            try:
                with open(path, encoding="utf-8") as f:
                    f.read()
            except UnicodeDecodeError:
                out.append(name)
            except OSError:
                pass
    return out


def auth_env(token: str) -> dict:
    """The token as an HTTP header in git's environment, never on a command line."""
    basic = base64.b64encode(("x-access-token:%s" % token).encode()).decode()
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic " + basic}


def commit_branch(inferpilot: str, branch: str, diff: str, title: str, run: str, push_url: str,
                  token: str, scan: tuple | None = None) -> tuple[str, dict, list]:
    """Apply the patch onto origin/main in a throwaway worktree, commit, push the branch; the commit, and the
    known issues renumbered against main. `scan`: a scan's dashboard and its state, whose table for the model
    support dashboard goes into the commit, made there on main's table; with it, why main's table takes none
    (empty when it is in the commit). No commit ('') where there is neither a patch nor a table."""
    git(inferpilot, "fetch", "-q", push_url, "+refs/heads/main:refs/remotes/origin/main", env=auth_env(token))
    store_preimages(inferpilot, diff)
    pre, main_known = preimage(inferpilot, diff, KNOWN), git(inferpilot, "show", "origin/main:" + KNOWN, check=False)
    diff, mapping = renumber(diff, pre, main_known)
    files = patched(diff)
    # Without the file the patch was made against, an entry that main changed as well cannot be told from
    # one only the patch changed, and git would apply both edits without a word.
    if KNOWN in files and not pre and preimage_sha(diff, KNOWN) and main_known:
        raise RuntimeError("git apply: %s: the file the patch was made against is neither in the patch nor in this "
                           "checkout, so an entry main changed as well cannot be told; propose it from a full clone, "
                           "or from the checkout that made it" % KNOWN)
    # Git merges changes to different lines of one entry without a word: the entries say what each side changed.
    post = applied(diff, pre) if pre and KNOWN in files else None
    both = changed_on_both(pre, main_known, post) if post is not None else []
    if both:
        raise RuntimeError("git apply: %s: %s changed on main as well; reconcile them by hand" % (KNOWN, ", ".join(both)))
    wt = tempfile.mkdtemp(prefix="inferpilot-knowledge-")
    os.rmdir(wt)
    git(inferpilot, "worktree", "add", "-q", "--detach", wt, "origin/main")
    tmp = tempfile.mkdtemp(prefix="inferpilot-knowledge-patch-")
    refused = []
    try:
        git(wt, "checkout", "-q", "-B", branch)
        patch_file = os.path.join(tmp, "knowledge.patch")
        with open(patch_file, "w") as f:
            f.write(diff)
        known = os.path.join(wt, KNOWN)
        # (No patch where a scan's table is all there is to propose: git takes an empty one for an error.)
        p = subprocess.run(["git", "-C", wt, "-c", "merge.conflictStyle=diff3", "apply", "--3way", "--index", patch_file],
                           capture_output=True, text=True) if files else subprocess.CompletedProcess([], 0, "", "")
        # Before anything below opens a file: through a symbolic link it would write outside the worktree.
        staged = git(wt, "ls-files", "-s", "-z", "--", *files).split("\0") if files else []
        links = {e.split("\t", 1)[1] for e in staged if e.startswith("120000 ")}
        links |= {f for f in files if os.path.islink(os.path.join(wt, f))}
        if links:
            raise RuntimeError("the patch makes a symbolic link: %s" % ", ".join(sorted(links)))
        if p.returncode != 0:
            # The known issues are a list: what main appended since this checkout and what this run appends
            # are both kept; an entry both changed stops here for a human.
            unmerged = [f for f in git(wt, "diff", "--name-only", "--diff-filter=U").splitlines() if f]
            resolved = None
            if unmerged == [KNOWN]:
                with open(known, encoding="utf-8") as f:
                    resolved = resolve_appends(f.read())
            if resolved is None:
                raise RuntimeError("git apply: %s" % ("%s: lines main changed as well; reconcile them by hand" % ", ".join(unmerged)
                                                      if unmerged else (p.stderr or p.stdout).strip()[:300]))
            with open(known, "w", encoding="utf-8") as f:
                f.write(resolved)
            git(wt, "add", KNOWN)
        if KNOWN in files and os.path.isfile(known) and not os.path.islink(known):
            with open(known, encoding="utf-8") as f:
                text = f.read()
            tidy = re.sub(r"([^\n])\n(## KI-)", r"\1\n\n\2", text)
            if tidy != text:
                with open(known, "w", encoding="utf-8") as f:
                    f.write(tidy)
                git(wt, "add", KNOWN)
        if scan:
            # The model support dashboard's table as the scan gives it, made here, on main's table as it is now. The
            # checkout's file is never written for it: a scan there, or another run's curator, would else read a table
            # that no human merged. A scan that did not start from the table main has gives none (its checkout is
            # behind main, or the table moved meanwhile): its cells would put out what that table has got since.
            try:
                made, refused, _kept = model_support.table_from(
                    model_support.load_store(os.path.join(wt, TABLE), "the table on main"), *scan)
            except model_support.Unreadable as e:
                made, refused = None, [str(e)]
            if made is not None:
                with open(os.path.join(wt, TABLE), "w", encoding="utf-8") as f:
                    f.write(model_support.store_text(made))
                git(wt, "add", TABLE)
        # What was staged, not what the patch's headers seemed to name (a quoted path, one with a space).
        staged = [f for f in git(wt, "diff", "--cached", "--name-only", "--no-renames", "-z").split("\0") if f]
        if not staged and not files:  # a scan's table alone, and main's table takes none
            return "", mapping, refused
        outside = [f for f in staged if not f.startswith("knowledge/")]
        if outside:
            raise RuntimeError("the patch changes more than knowledge/: %s" % ", ".join(outside))
        git(wt, *AUTHOR, "commit", "-q", "-m", title, "-m", "From the InferPilot run %s." % run)
        sha = git(wt, "rev-parse", "HEAD").strip()
        git(wt, "push", "-q", "--force", push_url, "HEAD:refs/heads/%s" % branch, env=auth_env(token))
        return sha, mapping, refused
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        git(inferpilot, "worktree", "remove", "--force", wt, check=False)
        git(inferpilot, "branch", "-D", branch, check=False)


def open_pull(repo: str, branch: str, token: str) -> dict | None:
    """The repository's open pull request from this branch, when there is one."""
    found = api("GET", "/repos/%s/pulls?state=open&head=%s:%s" % (repo, repo.split("/")[0], branch), token)
    return found[0] if found else None


def pull_files(repo: str, number: int, token: str) -> list:
    """The paths a pull request changes, all of them: GitHub gives a hundred at a time."""
    out, page = [], 1
    while True:
        got = api("GET", "/repos/%s/pulls/%d/files?per_page=100&page=%d" % (repo, number, page), token)
        out += [f.get("filename", "") for f in got]
        if len(got) < 100:
            return sorted(out)
        page += 1


def open_pr(repo: str, branch: str, title: str, body: str, token: str) -> dict:
    text = body.rstrip() + "\n\n" + MARKER + "\n"
    found = open_pull(repo, branch, token)
    if found:
        pr = api("PATCH", "/repos/%s/pulls/%d" % (repo, found["number"]), token, {"body": text})
        return {"action": "updated", "url": pr.get("html_url", ""), "number": pr["number"]}
    pr = api("POST", "/repos/%s/pulls" % repo, token, {"title": title, "head": branch, "base": "main", "body": text})
    return {"action": "created", "url": pr.get("html_url", ""), "number": pr["number"]}


def restore(inferpilot: str, tracked: list, untracked: list) -> None:
    """Put knowledge/ back as HEAD has it: the changes now live on the pull request's branch."""
    if tracked:
        git(inferpilot, "checkout", "HEAD", "--", *tracked)
    for f in untracked:
        path = os.path.join(inferpilot, f)
        if os.path.isfile(path) or os.path.islink(path):
            os.remove(path)
        d = os.path.dirname(path)
        while d.startswith(os.path.join(inferpilot, "knowledge") + os.sep) and os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            d = os.path.dirname(d)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Propose the curator's knowledge/ changes as a pull request.")
    ap.add_argument("--run-dir", required=True, help="the run whose curator made the changes")
    ap.add_argument("--body", default="", help="the pull request's description, e.g. RUN_DIR/knowledge_pr.md: needed for "
                                                "changes under knowledge/, not for a scan's table alone")
    ap.add_argument("--title", default="", help="default: knowledge: what <run> learned")
    ap.add_argument("--repo", default="", help="owner/name (default: the origin of this checkout)")
    ap.add_argument("--inferpilot-dir", default=INFERPILOT, help=argparse.SUPPRESS)
    ap.add_argument("--push-url", default="", help=argparse.SUPPRESS)
    ap.add_argument("--dry-run", action="store_true", help="show what would be proposed")
    ap.add_argument("--patch", default="", help="propose this patch of knowledge/ (a run's knowledge.patch), not the checkout's changes")
    ap.add_argument("--table", default="", help="after a scan: its dashboard, RUN_DIR/model_support.json, of which the model "
                                                 "support dashboard's table is made where the scan read everything")
    a = ap.parse_args(argv)
    run = os.path.basename(os.path.normpath(a.run_dir))
    branch, title = "inferpilot/knowledge/%s" % run, a.title or "knowledge: what %s learned" % run
    # What the change and its description are held against: this machine, its name and its local paths, and
    # for a saved patch the machine that made it.
    saved, places = a.patch, [(this_host(), None)]
    snapshot = os.path.join(a.run_dir, "knowledge.patch")
    tracked, untracked = [], []

    def retire() -> None:
        """A change that is refused leaves no earlier patch of the run to be taken for it."""
        if not a.patch and not a.dry_run and os.path.lexists(snapshot):
            os.replace(snapshot, snapshot + ".earlier")
            print("propose_knowledge: %s held an earlier change, without these edits: it is %s.earlier now" % (
                snapshot, snapshot), file=sys.stderr)
    try:
        if a.patch:
            diff = open(a.patch, encoding="utf-8").read()
            # Where it was made: what named that machine there, or a path that is local there, does so here too.
            origin, diff = ORIGIN.match(diff), ORIGIN.sub("", diff)
            mounts, diff = MOUNTS.match(diff), MOUNTS.sub("", diff)
            if origin or mounts:
                places.append((origin.group(1) if origin else "", local_paths(roots_of(mounts.group(1))) if mounts else None))
            # The checkout that saved it, holding just these edits still, reads main again once they are
            # proposed; any other checkout, or one with more edits, is left as it is.
            mine = changed(a.inferpilot_dir)
            tracked, untracked = mine if (mine[0] or mine[1]) and patch(a.inferpilot_dir, *mine) == diff else ([], [])
            files = patched(diff)
            outside = [f for f in files if not f.startswith("knowledge/")]
            if not files or outside:
                print("propose_knowledge: %s is not a patch of knowledge/%s" % (
                    a.patch, ": it touches " + ", ".join(outside) if outside else ""), file=sys.stderr)
                return 1
        else:
            try:
                tracked, untracked = changed(a.inferpilot_dir)
                if not tracked and not untracked and not a.table:
                    print(json.dumps({"action": "none", "reason": "no changes under knowledge/"}))
                    return 0
                diff = patch(a.inferpilot_dir, tracked, untracked)
            except (RuntimeError, OSError, ValueError) as e:
                # No patch can be made of this change: an earlier one is not left to be taken for it.
                retire()
                if not isinstance(e, UnicodeDecodeError):
                    raise
                odd = not_utf8(a.inferpilot_dir, tracked + untracked)
                print("propose_knowledge: %s not UTF-8 text, so the change cannot be checked or proposed; knowledge/ is UTF-8 "
                      "text" % (", ".join(odd) + (" is" if len(odd) == 1 else " are") if odd else "a file of the change, or "
                                "its name, is"), file=sys.stderr)
                return 1
            files = tracked + untracked
        if files and not a.body:
            print("propose_knowledge: --body is needed: the description of the changes under knowledge/ (%s)" % ", ".join(files),
                  file=sys.stderr)
            return 1
        if SYMLINK.search(diff):
            print("propose_knowledge: %s makes a symbolic link, which nothing under knowledge/ is" % (a.patch or "the change"),
                  file=sys.stderr)
            retire()
            return 1
        if BINARY.search(diff):
            print("propose_knowledge: %s holds a binary file, whose contents cannot be checked; knowledge/ is text" % (
                a.patch or "the change"), file=sys.stderr)
            retire()
            return 1

        def named(text: str) -> list:
            return list(dict.fromkeys(line for host, local in places for line in leaks(text, host, local)))
        # The names of the files it adds or renames are published as its lines are.
        bad = named(added(diff)) + ["path %s" % line for line in named("\n".join(files))]
        # Saved only when it names nothing of this machine, with the machine's name and the directories it
        # mounts storage on ahead of it (git apply skips the lines): --patch, elsewhere, checks the description
        # against this machine too. A dry run writes nothing.
        if bad:
            retire()
        elif files and not a.patch and not a.dry_run and os.path.isdir(a.run_dir):
            saved = snapshot
            with open(saved, "w", encoding="utf-8") as f:
                f.write(("origin %s\n" % this_host() if this_host() else "")
                        + "mounts %s\n" % json.dumps(list(mounted_roots())) + diff)
        body = open(a.body, encoding="utf-8").read() if a.body else ""
        bad += named(body)
        if bad:
            print("propose_knowledge: not proposed; it names something local or internal:\n  " + "\n  ".join(bad), file=sys.stderr)
            return 3
        token = os.environ.get("GITHUB_TOKEN", "")
        repo = a.repo or default_repo()
        # After a scan: what its dashboard gives for the model support dashboard's table (--table). Here by the scan's
        # own word of the table it started from, which takes no request and reads no file of this checkout: whether
        # it read everything, and whether the lines the table gets and its section of the description name anything
        # local. Whether main still has the table it started from is asked once main is fetched (commit_branch),
        # where the table is made.
        scan, table, words = None, None, ""
        if a.table:
            try:
                if TABLE in files:
                    raise model_support.Unreadable("the change under knowledge/ edits the table itself, and is proposed as it is")
                if not a.dry_run and not (token and repo):
                    raise model_support.Unreadable("%s: no pull request can be opened, and the next scan gives its table again" % (
                        "GITHUB_TOKEN is not set" if not token else "no GitHub repository"))
                scan = model_support.read_state(a.table)
                base = model_support.scan_base(*scan)
                given, why, kept = model_support.table_from(base, *scan)
                if given is not None:
                    # A description has a length (GitHub's, for an issue and for a pull request): the section takes
                    # what the curator's words leave of it, with the mark and the most a note on renumbered known
                    # issues can come to, so that nothing is pushed for a description GitHub then refuses.
                    words = model_support.table_words(*scan, kept, min(
                        model_support.BLOCK_MAX, ISSUE_LIMIT - len(body) - len(MARKER) - 8 - note_room(diff, body)))
                    adds = set(model_support.store_text(given).splitlines()) - set(model_support.store_text(base).splitlines())
                    local = named("\n".join(sorted(adds)) + "\n" + words)
                    if not words:
                        why = ["the description leaves no room for the table's section"]
                    elif local:
                        why = ["the table, or its section of the description, names something local or internal: %s" % "; ".join(local)]
            except model_support.Unreadable as e:
                why = [str(e)]
            if why:
                scan, table = None, {"proposed": False, "why": why}
            else:
                table = {"proposed": True, "cells": [model_support.cell_name(scan[0], c["key"]) for c in model_support.changes(scan[1], scan[0])],
                         "read": given.as_of["pulls"], "time_kept_for": kept}
        if a.table and not files and not a.dry_run and token and repo:
            # Nothing changed under knowledge/, and this run's pull request is open: an earlier attempt of the run
            # opened it (the curator's call is tried again when its answer fails), and what the curator had changed
            # then has been put back in the checkout since. It is left as it is and answered for, with what it has:
            # a table pushed alone over its branch would take those changes out of it, and an answer of `none`
            # would lose the pull request for the run's result. Of the table it says whether the pull request has
            # it, and no more: what that table holds was not read again, and may be an edit by hand.
            found = open_pull(repo, branch, token)
            if found:
                had = pull_files(repo, found["number"], token)
                print(json.dumps({"action": "kept", "url": found.get("html_url", ""), "number": found["number"], "branch": branch,
                                  "files": had, "table": {"proposed": True} if TABLE in had else {
                                      "proposed": False, "why": table.get("why") or ["this run's pull request is open without "
                                                                                     "the table, and is left as it is"]}}, indent=1))
                return 0
        if not files and not scan:  # nothing under knowledge/, and a scan that gives no table
            print(json.dumps({"action": "none", "reason": "no changes under knowledge/", "table": table}))
            return 0
        if a.dry_run:
            print(json.dumps({"dry_run": True, "branch": branch, "title": title, "files": files, "patch": saved,
                              **({"table": table} if table else {})}, indent=1))
            return 0
        if not token or not repo:
            where = saved if a.patch else "%s/knowledge%s" % (a.inferpilot_dir, " and in %s" % saved if saved else "")
            later = " --patch %s" % shlex.quote(saved) if saved else ""
            # As it is typed in an InferPilot checkout: the one this ran in may be gone with its container.
            print("propose_knowledge: %s; the changes stay in %s. Propose them later%s with:\n  python3 "
                  "scripts/propose_knowledge.py --run-dir %s --body %s%s" % (
                      "GITHUB_TOKEN is not set" if not token else "no GitHub repository", where,
                      ", from any InferPilot checkout," if saved else ", from this checkout,", shlex.quote(a.run_dir),
                      shlex.quote(a.body), later), file=sys.stderr)
            return 2
        sha, mapping, refused = commit_branch(a.inferpilot_dir, branch, diff, title, run,
                                              a.push_url or "https://github.com/%s.git" % repo, token, scan)
        if refused:
            table = {"proposed": False, "why": refused}
        if not sha:
            print(json.dumps({"action": "none", "reason": "no changes under knowledge/", "table": table}))
            return 0
        proposed = bool(table and table["proposed"])
        text = with_renumbering(body, mapping)
        pr = open_pr(repo, branch, title, (text.rstrip() + "\n\n" if text.strip() else "") + words if proposed else text, token)
        restore(a.inferpilot_dir, tracked, untracked)
        print(json.dumps({**pr, "branch": branch, "commit": sha, "files": files + ([TABLE] if proposed else []),
                          **({"renumbered": mapping} if mapping else {}), **({"table": table} if table else {})}, indent=1))
        return 0
    except urllib.error.HTTPError as e:
        print("propose_knowledge: HTTP %d from GitHub%s; the changes stay where they are" % (
            e.code, " (GITHUB_TOKEN cannot write to the repository; README step 1)" if e.code in (401, 403) else ""),
            file=sys.stderr)
        return 2 if e.code in (401, 403) else 1
    except RuntimeError as e:
        denied = any(k in str(e) for k in ("403", "401", "Authentication failed", "Permission to"))
        print("propose_knowledge: %s; the changes stay where they are%s" % (
            e, " (GITHUB_TOKEN cannot push; README step 1)" if denied else ""), file=sys.stderr)
        return 4 if "apply" in str(e) else 2 if denied else 1
    except (urllib.error.URLError, OSError, ValueError) as e:
        print("propose_knowledge: %s; the changes stay where they are" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
