"""What the code reads and what the docs say stay in step: every environment variable that setup, the
container script and the runner read is in the READMEs, every other script names the ones it reads in
its own header, every variable the READMEs' tables list is read by something, the command-line flags
the READMEs and AGENTS.md give exist, the branch bundle the roles write is the one a retry or a
resume takes the task's commits from, with commands that do it, and the detached launcher of
knowledge/env_hygiene.md leaves the run's PID and exit status. Offline.

The roles and the doctrine also agree on G0: it runs only where a change has a switch, and each role that
reports it says what it reports without one.

    python3 -m unittest discover -s tests
"""
import ast
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from test_readme import EN, ROOT, ZH, table_names

# Set by the system or the shell, not by a user of InferPilot.
STANDARD = {"HOME", "PATH", "PWD", "SHELL", "USER", "SUDO_USER", "LOGNAME", "TMPDIR", "LANG", "TERM", "TZ"}
BASH = {"SECONDS", "RANDOM", "LINENO", "BASH_SOURCE", "BASH_REMATCH", "PIPESTATUS", "FUNCNAME", "OPTARG",
        "OPTIND", "IFS", "PPID", "UID", "EUID", "HOSTNAME", "BASHPID", "REPLY"}
# Their variables are the READMEs' to document; any other script documents its own.
USER_FACING = ["inferpilot/bootstrap.py", "setup.py", "scripts/run_docker.sh", "runtime/*.mjs"]
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
HEREDOC = re.compile(r"<<-?\s*(\\?)(['\"]?)([A-Za-z_]\w*)\2")
FUNCTION = re.compile(r"^[ \t]*(?:function[ \t]+)?([A-Za-z_][\w-]*)[ \t]*\(\)[ \t]*\{", re.M)


def shell_code(text):
    """What bash expands: comments, single-quoted and $'...' strings and quoted heredocs left out. A $(...)
    inside double quotes is code again, with quotes of its own."""
    out, i, n, stack = [], 0, len(text), []  # '"': inside double quotes; a number: inside such a $( ), its depth
    while i < n:
        c = text[i]
        dq = bool(stack) and stack[-1] == '"'
        if not dq:
            line = text[text.rfind("\n", 0, i) + 1:i]
            heredoc = HEREDOC.match(text, i) if c == "<" and text[i - 1:i] != "<" and not text.startswith("<<<", i) \
                and line.count("((") <= line.count("))") else None
            if heredoc:
                body = text.find("\n", i)
                end = re.compile(r"^\s*%s$" % heredoc.group(3), re.M).search(text, body + 1) if body >= 0 else None
                stop = end.end() if end else n
                if not (heredoc.group(1) or heredoc.group(2)):
                    out.append(text[body:stop] if body >= 0 else "")
                i = stop
                continue
            if c == "'" or text.startswith("$'", i):
                j = i + (2 if c == "$" else 1)
                while j < n and text[j] != "'":
                    j += 2 if c == "$" and text[j] == "\\" else 1
                i = j + 1
                continue
            if c == "#" and (i == 0 or text[i - 1] in " \t\n;("):
                j = text.find("\n", i)
                i = n if j < 0 else j
                continue
        if c == "\\" and i + 1 < n:
            out.append(text[i:i + 2])
            i += 2
            continue
        if c == '"':
            stack.pop() if dq else stack.append('"')
        elif dq and text.startswith("$(", i) and not text.startswith("$((", i):
            stack.append(0)
            out.append("$(")
            i += 2
            continue
        elif stack and not dq and c in "()":
            if c == "(":
                stack[-1] += 1
            elif stack[-1] == 0:
                stack.pop()
            else:
                stack[-1] -= 1
        out.append(c)
        i += 1
    return "".join(out)


def runs_at(code):
    """Where each position of a script runs: in a function's body, where the function is first called (from
    the top level, or from a function called there); elsewhere, where it stands."""
    bodies = {}
    for m in FUNCTION.finditer(code):
        depth, j = 1, m.end()
        while j < len(code) and depth:
            depth += {"{": 1, "}": -1}.get(code[j], 0)
            j += 1
        bodies[m.group(1)] = (m.start(), m.end(), j)

    def inside(pos):
        names = [f for f, (_, a, b) in bodies.items() if a <= pos < b]
        return max(names, key=lambda f: bodies[f][1]) if names else None

    called = {}

    def first_call(name, seen=()):
        if name not in called:
            if name in seen:
                return len(code)
            start, _, _ = bodies[name]
            sites = [m.start() for m in re.finditer(r"(?<![\w-])%s(?![\w-])" % re.escape(name), code) if m.start() != code.find(name, start)]
            called[name] = min([s if inside(s) is None else first_call(inside(s), seen + (name,)) for s in sites] or [len(code)])
        return called[name]

    return lambda pos: pos if inside(pos) is None else first_call(inside(pos))


def shell_inputs(text):
    """Variables a script takes from its environment: read before it first sets them (when it runs), or never
    set, or set from themselves with a default (X=${X:-...})."""
    code = shell_code(text)
    when = runs_at(code)
    reads, sets = {}, {}
    for m in re.finditer(r"\$\{?[#!]?([A-Z][A-Z0-9_]*)|\bprintenv\s+([A-Z][A-Z0-9_]*)", code):
        name = m.group(1) or m.group(2)
        reads[name] = min(reads.get(name, len(code)), when(m.start()))
    for m in re.finditer(r"\(\((.*?)\)\)", code, re.S):  # (( X > 0 )) reads X without a $
        for name in re.findall(r"(?<![\w$])([A-Z][A-Z0-9_]*)(?!\w)", m.group(1)):
            reads[name] = min(reads.get(name, len(code)), when(m.start()))
    for m in re.finditer(r"(?<![\w$.{/-])([A-Z][A-Z0-9_]*)(?:\[[^\]]*\])?\+?=|"
                         r"\b(?:local|declare|typeset|readonly|for|mapfile|printf -v)\s+(?:-\w+\s+)*([A-Z][A-Z0-9_]*)\b|"
                         r"\bread\s+(?:-\w+\s+(?:\S+\s+)?)*([A-Z][A-Z0-9_ ]*)", code):
        for name in (m.group(3) or "").split() or [m.group(1) or m.group(2)]:
            sets[name] = min(sets.get(name, len(code)), when(m.start()))
    defaulted = set(re.findall(r"\b([A-Z][A-Z0-9_]*)=\"?\$\{\1:?[-=]", code))
    return {v for v, at in reads.items() if v not in sets or at < sets[v] or v in defaulted} - STANDARD - BASH


def python_inputs(text):
    """Keys the environment is read with: env.get/setdefault/pop(...), environ[...], getenv(...) and
    "X" in environ, under any name environ or getenv is imported or bound as. A key is a string, a module
    constant holding one, or the loop variable over a module's tuple of them (for v in IDENTITY_VARS);
    setting a variable for a child (environ["X"] = ...) is not reading it."""
    tree = ast.parse(text)
    strings, consts = {}, {}
    envs, getenvs = {"env", "environ"}, {"getenv"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            envs |= {a.asname for a in node.names if a.name == "environ" and a.asname}
            getenvs |= {a.asname for a in node.names if a.name == "getenv" and a.asname}
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Attribute) and node.value.attr == "environ":
            envs |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in [t for t in node.targets if isinstance(t, ast.Name)]:
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    strings[target.id] = node.value.value
                elif isinstance(node.value, (ast.Tuple, ast.List, ast.Set)):
                    consts[target.id] = [e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    looped = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.For, ast.comprehension)) and isinstance(node.iter, ast.Name) \
                and isinstance(node.target, ast.Name):
            looped.setdefault(node.target.id, []).extend(consts.get(node.iter.id, []))

    def is_env(n):
        return isinstance(n, ast.Name) and n.id in envs or isinstance(n, ast.Attribute) and n.attr == "environ"

    out = set()
    for node in ast.walk(tree):
        key = None
        if isinstance(node, ast.Call) and node.args:
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in ("get", "setdefault", "pop") and is_env(f.value) \
                    or isinstance(f, ast.Attribute) and f.attr == "getenv" or isinstance(f, ast.Name) and f.id in getenvs:
                key = node.args[0]
        elif isinstance(node, ast.Subscript) and is_env(node.value) and isinstance(node.ctx, ast.Load):
            key = node.slice
        elif isinstance(node, ast.Compare) and any(isinstance(o, (ast.In, ast.NotIn)) for o in node.ops) \
                and any(is_env(c) for c in node.comparators):
            key = node.left
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            out.add(key.value)
        elif isinstance(key, ast.Name):
            out.update(looped.get(key.id, []) + ([strings[key.id]] if key.id in strings else []))
    return {n for n in out if ENV_NAME.match(n)} - STANDARD


def js_inputs(text):
    names = {a or b or c for a, b, c in re.findall(
        r"process\.env\.([A-Z][A-Z0-9_]*)|process\.env\[['\"]([A-Z][A-Z0-9_]*)|binEnv: '([A-Z][A-Z0-9_]*)'", text)}
    for group in re.findall(r"\{([^{}]*)\}\s*=\s*process\.env\b", text):  # const { A, B: b } = process.env
        names |= {part.split(":")[0].strip() for part in group.split(",")} - {""}
    return {n for n in names if ENV_NAME.match(n)} - STANDARD


def argparse_flags(path):
    """Every --flag an add_argument(...) call of the file declares, in any of its names."""
    return {a.value for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument"
            for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value.startswith("--")}


def inputs(path):
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".sh":
        return shell_inputs(text)
    if path.suffix == ".py":
        return python_inputs(text)
    return js_inputs(text)


def code_files():
    return sorted(p for pattern in ("inferpilot/*.py", "setup.py", "scripts/*.py", "scripts/*.sh", "templates/harness/*.sh",
                                    "runtime/*.mjs")
                  for p in ROOT.glob(pattern) if not p.name.startswith("test_"))


def header(path):
    """A script's own documentation: its docstring, or the comments it opens with."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        return ast.get_docstring(ast.parse(text)) or ""
    mark = "//" if path.suffix == ".mjs" else "#"
    lines = text.splitlines()
    top = []
    for line in lines[1:] if lines and lines[0].startswith("#!") else lines:
        if not line.startswith(mark):
            break
        top.append(line)
    return "\n".join(top)


def mentions(name, text):
    return re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(name), text) is not None


def flags_in(text, command):
    """The --flags given to command: from where it is named to the end of its code span or command."""
    text = text.replace("\\\n", " ")
    out = set()
    for m in re.finditer(re.escape(command), text):
        rest = re.split(r"`|\n|&&|;|\|", text[m.end():], maxsplit=1)[0]
        out |= set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", rest))
    return out


class TokenComparisonTest(unittest.TestCase):
    """G2 compares scores, not tokens: a token comparison is a diagnosis aid or the subject of a determinism
    task (knowledge/validation_doctrine.md). No other document asks a gate for outputs equal to another
    run's, which a bf16 baseline does not give twice."""

    ASKS = re.compile(r"output\s+parity|match(?:es)?\s+greedy\s+output|greedy\s+outputs?\s+(?:equal|identical|match\w*)", re.I)

    def test_no_gate_asks_for_output_parity(self):
        doctrine = " ".join((ROOT / "knowledge" / "validation_doctrine.md").read_text(encoding="utf-8").split())
        self.assertIn("never the accuracy gate", doctrine)
        found = ["%s: %s" % (path.relative_to(ROOT), " ".join(m.group(0).split()))
                 for pattern in ("knowledge/*.md", "roles/*.md", "templates/*.md") for path in sorted(ROOT.glob(pattern))
                 for m in self.ASKS.finditer(path.read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "these ask for outputs equal to another run's; G2 compares scores")


class CiExistingFixTest(unittest.TestCase):
    """A CI failure that an open pull request already fixes is verified, not fixed a second time
    (knowledge/ci_triage.md §2), as an issue with an open fix PR is: the classification names the pull request,
    the run applies it without a bisect, the failing test is its gate, and the PR phase drafts a verification
    comment for it. A pull request runs its author's code on this machine: the run applies one only on the
    user's word, whoever wrote it, and only one the classification found open, at the commit its branch is at."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_run_applies_one_pull_request_on_the_users_word_without_a_bisect(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        body = re.search(r"\nconst CLASSIFY = S\(\{(.*?)\n\}, \[", src, re.S).group(1)
        self.assertIn("existing_prs: arr(S({ pr: str, repo: str, author: str, association: str, head: str, state: str, fixes: bool }, ['pr'])),", body,
                      "the classification cannot say who wrote an open fix, which repository and commit it is at, or whether it is still open")
        for said, why in (
                # the user's word is what the caller gave: the field or, where it is blank, the answer; not the Intake's reading
                ("const field = prWords(RAW.apply_prs);\n  const said = field.length ? field : prWords(asObject(RAW.answers).apply_prs);\n"
                 "  return { said, read: said.length ? [] : prWords(A.apply_prs) };", "what the Intake read into a request passes for the user's word"),
                ("const isPr = (p) => /^#\\d+$/.test(p);", "a pull request of another repository is applied to this tree"),
                ("const bare = /^(?:pr\\s*|pull request\\s*)?#?(\\d+)$/i.exec(p);", "an answer that gives the bare number is dropped"),
                # a word that names its repository keeps it: its number alone names another pull request in the framework's
                ("return m ? `${m[1]}#${m[2]}` : '';", "a URL is cut down to its number, which names another pull request in the framework's repository"),
                ("return p.pr === ref.slice(at) && (!repo || p.repo === repo);", "a word for another repository's pull request runs the framework's"),
                # the word decides when it names a pull request or says none, and one of the two only
                ("const none = said.some((w) => /^\"?none\"?$/i.test(w));", "the word none is not read as the user's refusal"),
                ("const worded = none ? !byUser.length : byUser.length > 0;", "an answer that names nothing is taken for none"),
                ("const decided = worded && !unplaced.length;", "a word that could not be placed decides"),
                # a word that names its repository is not held against a pull request the triage gave by its number alone
                ("const unplaced = byUser.filter((ref) => ref.lastIndexOf('#') > 0 && !usable.some((p) => samePr(ref, p))\n"
                 "    && usable.some((p) => !p.repo && p.pr === numberOf(ref)));",
                 "a URL of the pull request that came back without its repository is recorded as one that was not found"),
                ("filter((ref) => !unplaced.includes(ref) && !usable.some((p) => samePr(ref, p)))",
                 "the pull request the run asks about is also recorded as refused"),
                ("const usable = here.filter((p) => p.state === 'open' && (p.head || !needHead));",
                 "a closed or a merged pull request is applied, or a ci run applies one at no known commit"),
                # an issue's triage may give a pull request by its number alone: it lists the open ones, and the implementer records the head
                ("function existingFix(found, needHead = true) {", "a ci run takes a pull request without the commit its branch is at"),
                ("const apply = decided ? byUser.map((ref) => usable.find((p) => samePr(ref, p))).find(Boolean) || null : null;",
                 "a pull request the user did not name is applied, or several are applied together"),
                ("if (!decided && candidates.length) {", "the user is not asked, is asked again after deciding, or is not asked again after an "
                                                         "answer that decides nothing"),
                ("named_prs: MODE === 'ci' || MODE === 'issue' ? [...namedPrs().said, ...namedPrs().read].map((p) => prRef(p)).filter(Boolean) : [],",
                 "Classify or Triage is not told which pull requests the task names, with their repositories, to look them up"),
                ("out.rerun_with = { apply_prs: '', answers: { apply_prs: null } };", "a field the task left blank wins over the answer, and the run asks again"),
                ("const offered = (def) => Object.fromEntries(Object.entries(pick(def, TASK_KEYS))\n"
                 "      .filter(([k]) => k !== 'text_model' && !(k === 'apply_prs' && ['ci', 'issue'].includes(String(def.mode).trim().toLowerCase()))));",
                 "a scan offers a ci task with a pull request to apply, as a field or as an answer a model wrote"),
                # an issue's existing fix: the same word, asked for before the reproduction by a run that can reach its fix
                ("const theirs = tri.action === 'push_existing_pr' || worded.said.length || worded.read.length ? existingFix(tri.existing_prs, false) : null;",
                 "an issue's open fix is applied on the triage's action, without the user's word, or a pull request the task names is not looked at"),
                ("if (theirs && theirs.ask && stopAt !== 'now' && !BEFORE_A_FIX.issue.includes(stopAt)) return askWhich('Triage');",
                 "an issue is asked after the reproduction, which the answer then costs again, or a run that stops before its fix is asked"),
                ("    if (theirs.ask) return askWhich('Reproduce');", "a stop the control file lifted lets an issue's pull request be applied without the word"),
                ("const { pr: prs, head } = theirs.apply;\n    C.existing_prs = [prs];", "an issue's verification ends in a push command, or applies several"),
                # a follow-up on another problem of the report asks for itself
                ("!['stop_after', 'resume_from', 'run_dir', 'apply_prs'].includes(k)", "the word given for one problem is handed to the run on another")):
            self.assertIn(said, src, why)
        self.assertNotIn("MAINTAINERS", src, "the run still applies a pull request on what a model says of its author")
        ci = src[src.index("async function runCi() {"):src.index("async function runPerf() {")]
        for said, why in (
                ("const fix = existingFix(cl.existing_prs);", "the open fix is applied without the user's word"),
                ("if (stopHere('Bisect')) {", "a stop named for the phase an existing fix skips does not hold"),
                ("R.questions = [fix.ask.question];", "the run does not ask before it runs another author's code"),
                ("const lacking = askForFix('Classify');", "an existing fix is applied without the model and the client its gates need"),
                ("C.existing_prs = [pr];", "the roles after Classify do not know which pull request is under verification"),
                ("kind: 'apply_pr', goal: `apply the existing fix ${pr} at ${head} and complete what verification needs`",
                 "the pull request is not applied as a work package, or not at the commit the classification read"),
                ("const tried = await deliver([wp], gates, ciClaim, perfFailure ? true : 'fix', pr);",
                 "the existing fix is not held to the failing test and the fix's gates, or is not verified as someone else's")):
            self.assertIn(said, ci, why)
        self.assertLess(ci.index("const fix = existingFix(cl.existing_prs);"), ci.index("enter('Bisect');"), "the culprit is searched for although a fix is open")
        self.assertLess(ci.index("if (handOver) return finish('handed_off', 'Classify');"), ci.index("const fix = existingFix(cl.existing_prs);"),
                        "a failure that is handed over is fixed all the same")
        self.assertLess(ci.index("if (fix.ask) {"), ci.index("if (fix.apply) {"), "the question comes after the pull request is applied")
        # The run ends in a comment for the pull request, and the user is told to post it, not to push a branch.
        for said in ("...((C.existing_prs || []).length ? { comment_for: C.existing_prs } : {}) };",
                     "if (verified) user.push(`post the verification comment on ${verified}, once you have re-run what it cites: ${R.pr.pr_body_path}`);"):
            self.assertIn(said, src)

    def test_the_documents_say_it(self):
        for path, said in (
                ("knowledge/ci_triage.md", "**A failure an open pull request already fixes is verified, not fixed again.**"),
                ("knowledge/ci_triage.md", "a pull request that cites a failure does not always fix it"),
                ("knowledge/ci_triage.md", "the failing test is its gate, on every lane it failed on, and its accuracy and speed are measured by what it changes"),
                ("knowledge/ci_triage.md", "It ends in a verification comment for that pull request, drafted for a human to post"),
                ("knowledge/ci_triage.md", "at which commit of the pull request"),
                ("knowledge/ci_triage.md", "No second pull request is opened for a failure that one fixes"),
                ("knowledge/ci_triage.md", "A fix that has merged needs none of this: main has it"),
                # whose code the run executes
                ("knowledge/ci_triage.md", "Verifying a pull request runs its author's code and tests on this machine, next to the keys the agents hold"),
                ("knowledge/ci_triage.md", "The run applies one only on the user's word, whoever wrote it: it stops after Classify and asks which one "
                                           "to verify, or none"),
                ("knowledge/ci_triage.md", "What the classification says of the author is no proof that the author can put code on main"),
                ("knowledge/ci_triage.md", "the run has no way of its own to look the permission up"),
                ("knowledge/ci_triage.md", "What the Intake read into a request in plain words is a reading too, and is asked about: only a field or "
                                           "an answer the caller gave counts"),
                ("knowledge/ci_triage.md", "A task a scan offers names no pull request to apply"),
                ("knowledge/ci_triage.md", "the run applies only a pull request found open, with the commit its branch is at"),
                ("knowledge/ci_triage.md", "One that is closed, merged or not found is not applied, the triage record says why, and the run goes on "
                                           "to a fix of its own"),
                ("knowledge/ci_triage.md", "One pull request is verified in a run: several applied together would show nothing of each"),
                ("roles/ci_guardian.md", "4. Look for a fix someone has already opened"),
                ("roles/ci_guardian.md", "Read the diff of each, and run nothing of it"),
                ("roles/ci_guardian.md", "the fix a tracker names can be wrong"),
                ("roles/ci_guardian.md", "the author's association with the repository as the API gives it (`author_association`), its head commit "
                                         "and its `state` (`open`)"),
                ("roles/ci_guardian.md", "the repository it is in (`repo`: `<owner>/<repo>`, as the API gives it)"),
                # a name that carries its repository is looked up there, never by its number in the framework's
                ("roles/ci_guardian.md", "A name that carries its repository (`<owner>/<repo>#<n>`, from a URL the user gave) is looked up in that "
                                         "repository, never by its number in the framework's"),
                ("roles/ci_guardian.md", "Return it as `#<n>` only when that repository is the framework's, and always with its `repo`"),
                ("knowledge/ci_triage.md", "A word that names its repository (a URL, `<owner>/<repo>#<n>`) keeps it"),
                ("knowledge/ci_triage.md", "never for the framework's pull request of the same number"),
                ("knowledge/ci_triage.md", "it is taken by the fields of a task definition, and an answer or a request a model wrote next to them "
                                           "goes no further"),
                ("knowledge/ci_triage.md", "The word has to decide: it names a pull request, or it says `none`"),
                ("knowledge/ci_triage.md", "Any other answer, or both at once, is asked about again"),
                ("roles/ci_guardian.md", "It applies one only on the user's word, whoever the author is: the association is for the user to read, "
                                         "and proves no right to put code on main"),
                ("roles/ci_guardian.md", "The pull requests in `named_prs` are the ones the task or the request names for verification: look each "
                                         "of them up"),
                ("roles/ci_guardian.md", "with its `state` as the API gives it now (`open`, `closed`, `merged`, or `not_found`)"),
                ("roles/ci_guardian.md", "One that is a pull request of another repository goes under its full name (`<owner>/<repo>#<n>`), never "
                                         "as this repository's `#<n>`"),
                ("roles/ci_guardian.md", "The run applies only one returned `open` with its head"),
                ("roles/ci_guardian.md", "One that has merged is not listed"),
                ("roles/ci_guardian.md", "One in another repository (a component's) is not listed either"),
                ("roles/ci_guardian.md", '"existing_prs": [{"pr": "#<n>", "repo": "<owner>/<repo>", "author": "<login>", '
                                         '"association": "<author_association>", "head": "<sha>", "state": "open | closed | merged | not_found"}],'),
                ("roles/implementer.md", "Write the head you fetched in the ledger (`git rev-parse FETCH_HEAD`), with the PR's number and the "
                                         "repository you fetched it from"),
                ("roles/implementer.md", "What you add (a missing test, a fix on top) is commits of your own after the author's"),
                # a conflict resolved in a cherry-pick is part of that commit: said, not hidden
                ("roles/implementer.md", "a conflict resolved during a cherry-pick is staged before `git cherry-pick --continue`, and so is part of "
                                         "that commit"),
                ("roles/implementer.md", "the verification comment says that this commit is not the author's as pushed"),
                ("roles/implementer.md", 'write that tip in the ledger as well (`git rev-parse HEAD`, "the PR as applied")'),
                # a retry that takes the package from the restored ref records this attempt's tip between the author's commits and its own
                ("roles/implementer.md", "An `apply_pr` package is taken from the ref in two parts"),
                ("roles/implementer.md", 'first the commits up to that one, the author\'s; then write this attempt\'s tip in the ledger (`git '
                                         'rev-parse HEAD`, "the PR as applied"); then the commits after it, the run\'s additions'),
                ("roles/implementer.md", "take nothing from the ref for this package: apply the PR from step 3, which records the tip"),
                ("roles/test_engineer.md", "the commit the package was made on: the last commit of `verified_work_packages`, or `<base>` for the first package"),
                # the feature-off comparison takes the same tree before the package as the control does
                ("roles/test_engineer.md", "The parent is the tree before the package, here as in step 3"),
                ("roles/test_engineer.md", "where a test an earlier commit of the package broke fails already and would pass for unchanged"),
                # the PR engineer rewrites nothing of the author's, and exports the run's additions apart
                ("roles/pr_engineer.md", "A run that verified an existing PR (`existing_prs`) rewrites nothing of it"),
                ("roles/pr_engineer.md", "Only what the run added after that tip is tidied, in commits of its own that stay after it"),
                ("roles/pr_engineer.md", "A commit of the PR whose conflict the implementer resolved while applying it (the ledger names each) is "
                                         "not the author's as pushed"),
                ("roles/pr_engineer.md", "format-patch <that tip>..inferpilot/<slug> -o RUN_DIR/patches_additions"),
                ("roles/pr_engineer.md", "a series that carried the PR's own commits would apply them a second time"),
                ("roles/pr_engineer.md", "that is the whole of what was verified, to replay it, not what the comment offers"),
                ("knowledge/pr_playbook.md", "It is for one PR: a run verifies one, the one the user names, for an issue and for a CI failure alike"),
                ("knowledge/pr_playbook.md", "The comment is written for the pull request under verification (`existing_prs`), not for one a triage "
                                             "found open"),
                ("knowledge/pr_playbook.md", "The run's result says to post the comment, and gives no push command"),
                ("roles/pr_engineer.md", "When the run verified someone else's pull request (`existing_prs` in your inputs names it"),
                ("roles/pr_engineer.md", "Go by that input and by nothing else: without it the branch holds the run's own fix, whatever the "
                                         "triage or the classification found open, and its pull request is yours to write, as any other"),
                ("roles/pr_engineer.md", "With it, the comment is for that pull request and no other"),
                ("roles/pr_engineer.md", "It names the commit of the PR that was verified"),
                ("roles/pr_engineer.md", "lists apart what the run added on top of it, commit by commit and why"),
                ("roles/pr_engineer.md", "None for an existing PR's verification (`push_command` empty)"),
                ("templates/ci_triage.md", "| open fix PRs |"),
                ("templates/task_definition.md", "`issue`, `ci`: the open fix PR the run may verify (`#<n>`), or `none`"),
                ("README.md", "An issue or a CI failure that an open pull request already fixes skips Diagnose or Bisect"),
                ("README.md", "Where the pull request does not pass, the comment says so, and the run goes on to Diagnose or Bisect and fixes "
                              "the failure itself"),
                ("README.md", "It runs that pull request's code only on your word (`apply_prs`), and asks when the task does not say"),
                ("README.md", "so the run applies one only when it is named here, whoever wrote it; without it the run asks"),
                ("README.zh-CN.md", "那个 PR 的代码只有在你点名（`apply_prs`）之后才会在本机运行，任务里没说时运行会先问"),
                ("README.zh-CN.md", "所以不论作者是谁，只有在这里点名的 PR 才会应用；没给时运行会先问"),
                ("templates/task_definition.md", "so the run applies one only when it is named here, whoever wrote it"),
                ("README.md", "`issue`, `ci`: the open fix PR the run may verify (`#<n>`), or `none`"),
                ("README.zh-CN.md", "issue 或 CI failure 已经有人提了修复 PR 且还开着时，跳过 Diagnose 或 Bisect"),
                ("README.zh-CN.md", "那个 PR 没通过验证时，评论里会写明，运行接着走 Diagnose 或 Bisect，自己修这个 failure"),
                ("README.zh-CN.md", "`issue`、`ci`：允许运行去验证的那个已有修复 PR（`#<n>`），或 `none`")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        self.assertIn("args.apply_prs (perf: candidate PRs to apply; issue, ci: the open fix PR the run may verify, or none",
                      (ROOT / "inferpilot.js").read_text(encoding="utf-8").split("\n")[3], "whenToUse does not tell the caller of it")
        # The steps of the classification are numbered through: the new one did not leave two fourth steps.
        role = (ROOT / "roles" / "ci_guardian.md").read_text(encoding="utf-8")
        classify = role[role.index("## PHASE=classify"):role.index("## PHASE=bisect")]
        self.assertEqual(re.findall(r"^(\d+)\. ", classify, re.M), ["1", "2", "3", "4", "5"])


class EnvironmentTest(unittest.TestCase):
    def test_setup_container_and_runner_variables_are_in_both_readmes(self):
        missing = ["%s reads %s; %s does not say what it does" % (path.relative_to(ROOT), name, readme)
                   for pattern in USER_FACING for path in sorted(ROOT.glob(pattern)) for name in sorted(inputs(path))
                   for readme, text in (("README.md", EN), ("README.zh-CN.md", ZH)) if not mentions(name, text)]
        self.assertEqual([], missing)

    def test_every_other_script_names_the_variables_it_reads(self):
        facing = {p for pattern in USER_FACING for p in ROOT.glob(pattern)}
        missing = ["%s reads %s; neither its header nor the README says what it does" % (path.relative_to(ROOT), name)
                   for path in code_files() if path not in facing for name in sorted(inputs(path))
                   if not mentions(name, header(path)) and not mentions(name, EN)]
        self.assertEqual([], missing)

    def test_every_variable_the_readme_tables_list_is_read(self):
        read = set().union(*(inputs(p) for p in code_files()))
        self.assertEqual([], ["README.md lists %s, which nothing reads" % name
                              for name in sorted(table_names(EN)) if ENV_NAME.match(name) and name not in read])


class ExistingFixFailsTest(unittest.TestCase):
    """An existing fix PR is verified, not repaired (knowledge/issue_triage.md §4). Where it does not pass, the
    run drafts the comment that says so for that pull request, takes it off the task branch and fixes the
    failure itself; the comment is written whatever comes of that fix."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_run_falls_back_to_a_fix_of_its_own(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for said, why in (
                ("const PR_COMMENT = S({ comment_path: str, summary: str, branch_findings: str }, ['comment_path']);",
                 "the comment has no answer to give, or cannot say what the leak scan found on the pull request's branch"),
                ("async function existingFailed(prs, at, why) {", "nothing happens when an existing fix does not pass"),
                # what the PR phase prepared from the discarded branch is not the run's output
                ("  delete R.pr;\n  Object.assign(C, { pr_body_path: '', pr_work_packages: [], leak_scan_findings: [] });",
                 "a pull request prepared before the fall-back is still reported as the run's"),
                # what the comment phase says besides the path is kept with the result
                ("if (summary) C.existing_pr_result.comment_summary = summary.slice(0, 600);", "what the comment says is dropped"),
                ("C.existing_pr_result.branch_findings = found;", "what the leak scan found on the pull request's branch never reaches the report"),
                ("const cm = await call('pr_engineer', 'comment', inputs({ failed_at: at, failure: why }), PR_COMMENT);", "no comment is drafted for the pull request"),
                ("ROLLBACK, 'implementer:rollback:existing');", "the pull request stays on the branch the run's own fix is made on"),
                ("R.done.length = 0;", "the pull request's package still counts as a verified one"),
                ("async function verifyLoop(extraGates, existing) {", "the verify loop does not know that the fix is someone else's"),
                # only what is shown to be the pull request's counts against it
                ("if (existing && inv.in_additions !== true\n"
                 "      && (inv.verdict === 'fix_needed' || (inv.verdict === 'inconclusive' && inv.attributed === true))) {",
                 "what the pull request lacks is repaired on top of it, a comparison that decided nothing counts against it, or a failure "
                 "in what the run added does"),
                ("attributed: bool,", "the investigator cannot say that the controls attribute a failure it cannot explain"),
                ("in_additions: bool,", "the investigator cannot say that what fails is what the run added on top of the pull request"),
                # what the run added on top is the run's to repair, and its failure is never the pull request's
                ("failed_in: { type: 'string', enum: ['pr', 'additions', ''] },", "the unit gate cannot say whose failure it is"),
                ("        if (existing && ut.failed_in === 'pr') {\n          theirs = true;\n          break;\n        }",
                 "a gate the pull request failed is repaired in a later round, or a failure of the run's own test is held against it"),
                ("        if (existing && ut.failed_in !== 'additions') {", "a gate that does not say whose failure it is goes on to a repair round"),
                ("time_limit_min: exactMinutes(timeoutFor('test_engineer')), ...(existing ? { verify_only: true } : {}),\n"
                 "        ...(over ? { added_to: over } : {}) };", "the test engineer is not told that the package is someone else's pull request, "
                                                                    "or added on top of one"),
                # the run's own packages on top of the pull request: repaired like any, and only what their gate places in the pull request is its
                ("async function implementAll(wps, existing, over) {", "a package added on top of the pull request is not known for one"),
                ("        if (over && ut.failed_in === 'pr') {\n          theirs = true;\n          break;\n        }",
                 "a defect of the pull request that an addition's gate shows is repaired on the author's commits, or ends the run without its comment"),
                ("const fix = await implementAll(wps, undefined, existing);\n"
                 "    if (!fix.ok) return { ok: false, at: 'Implement', ...(fix.theirs ? { theirs: true, reason: fix.reason } : {}) };",
                 "the unit gate of a review addition forgets the pull request"),
                ("const fix = await implementAll(pr.wps, undefined, existing);\n"
                 "    if (!fix.ok) return fix.theirs ? failed({ theirs: true, reason: fix.reason }, 'Implement') : finish('blocked', 'Implement');",
                 "the unit gate of a PR-phase addition forgets the pull request"),
                ("const fix = await implementAll(inv.work_packages, undefined, existing);\n", "the unit gate of a repair to the additions "
                                                                                             "forgets the pull request"),
                # such a failure was found in Implement: the fall-back is recorded there, and a stop named for Implement holds there
                ("      if (!fix.ok) return fix.theirs ? { ...theirs(fix.reason), at: 'Implement' } : { ok: false, reason: `fix ${fix.failed_wp || ''} "
                 "failed: ${fix.reason}` };", "a defect of the pull request that a repair's gate shows is recorded as a Verify failure"),
                # the pull request stays on the branch until its comment is drafted
                ("    if (!passed && theirs) {\n", "the pull request's package is rolled back before the comment for it reads the branch"),
                ("return existing && inv.in_additions === true ? { ok: false, reason } : theirs(reason);",
                 "a failure of the fix's own gate that is the additions' is held against the pull request"),
                ("integrated_kernels: integratedKernels, ...(existing ? { verify_only: true } : {}) }),",
                 "the investigator is not told that the change is someone else's pull request"),
                # a failure of the pull request found in a repair round is still the pull request's
                ("async function reviewLoop(extraGates, perfClaim, runPerf, existing) {", "the review's repair round forgets the pull request"),
                ("async function repaired(extraGates, perfClaim, runPerf, existing) {", "a repair round forgets the pull request"),
                ("const ver = await verifyLoop(extraGates, existing);\n  // A failure the round attributes to someone else's pull request goes back as such",
                 "a repair round verifies someone else's pull request as a fix of the run's own"),
                ("return ver.stopped ? ver : { ok: false, at: ver.at || 'Verify', ...(ver.theirs ? { theirs: true, reason: ver.reason } : {}) };",
                 "a failure of the pull request found in a repair round ends the run without its comment"),
                ("const failed = (r, at) => (existing && r.theirs ? existingFailed(existing, r.at || at, r.reason) : ended(r, at));",
                 "a round that ends on a failure of the pull request is not answered with the comment"),
                ("const rev = await reviewLoop(extraGates, perfClaim, runPerf, existing);\n  if (!rev.ok) return failed(rev, rev.at);",
                 "the review round is not told of the pull request"),
                ("const stop = await repaired(extraGates, perfClaim, runPerf, existing);\n    if (stop) return failed(stop, stop.at);",
                 "the PR phase's round is not told of the pull request"),
                ("if (!impl.ok) return existing && impl.theirs && !impl.held ? existingFailed(existing, 'Implement', impl.reason) : finish('blocked', 'Implement');",
                 "a pull request that does not apply ends the run, one whose gate may still be running is rolled back, or a missing answer "
                 "counts against it"),
                ("...(existing ? { verify_only: true } : {}), ...(over ? { added_to: over } : {}) }), IMPL, imLabel);",
                 "the implementer is not told to leave the pull request as it is, or that its package is added on top of one"),
                ("conflicts: strs,", "the implementer cannot say that the pull request no longer applies"),
                ("if (existing && conflicts.length) {", "a package blocked for another reason counts as the pull request's failure"),
                # nothing is rolled back or fixed next to what may still be running
                ("}, ['wp', 'unit_pass', 'feature_off_unchanged', 'fails_without_change', 'incomplete', 'left_running']);",
                 "a unit answer that leaves out what it could not stop is taken for a gate that cleaned up"),
                ("if (leftBy(ut)) return gateLeftRunning(wp, im.commit, leftBy(ut));", "a call to finish the gate, a fix round or a rollback starts "
                                                                                      "next to what the gate could not stop"),
                ("if (leftBy(fin)) return gateLeftRunning(wp, im.commit, leftBy(fin));", "the call that finishes a gate is not held to the same"),
                ("const leftOn = String(v.left_running || '').trim();", "a Verify round cannot say what it could not stop"),
                ("      if (!passedRound) {\n        const why = `the round could not stop what it started (${leftOn}): nothing is investigated, "
                 "repaired or rolled back next to it`;", "an investigation or a rollback starts next to what a failed round could not stop"),
                # a failed round that does not say whether it cleaned up: the GPUs are checked before anything else works on them
                ("      if (typeof answer.left_running === 'string' || asked.has(answer)) return !unconfirmed;\n"
                 "      const label = `verify_engineer:gpus#after${round}${asked.size ? '+time' : ''}`;\n      asked.add(answer);\n"
                 "      const after = await call('verify_engineer', 'gpus', inputs({ round: `after ${round}` }), ROUND_CLEANUP, label);",
                 "a round that does not say whether it cleaned up is taken for one that did"),
                ("    const refused = () => stopped(v);", "a round that is refused is not asked what it left"),
                # the check says what it could not stop, in every answer: a process that holds no GPU shows nowhere else
                ("const ROUND_CLEANUP = S({ in_use: str, in_use_gpus: arr({ type: ['string', 'integer'] }), left_running: str },\n"
                 "  ['in_use', 'in_use_gpus', 'left_running']);", "idle GPUs are taken for a round that stopped everything, or the GPUs in use "
                                                                 "are read from words"),
                ("      else if (left) unconfirmed = `${unsaid}the check after it could not stop ${left}`;",
                 "what the check could not stop is investigated next to"),
                # the GPUs are compared by their numbers: another job on one of them excuses that one alone
                ("const gpusNamed = (s) => [...new Set([...String(s || '').matchAll(/\\bGPU\\s+(\\d+)\\s*:/g)].map((m) => m[1]))];",
                 "the GPUs an answer names are not read by their numbers"),
                ("      const fresh = ids.filter((g) => !gpusNamed(inUse).includes(g));",
                 "a job on one GPU before the round excuses a server the round left on another"),
                ("      const unread = ids.some((g) => !/^\\d+$/.test(g)) || (!!held && !ids.length) || gpusNamed(held).some((g) => !ids.includes(g));",
                 "a GPU in use that the list does not give by its number is taken for none"),
                # a round that asks for more time is run again at once: one that does not say what it left is checked first
                ("    const needs = limit && r ? Math.ceil(Number(await needsOf(r)) || 0) : 0;", "a caller cannot check anything before a round is run again"),
                ("        return Number(r.needs_min) > 0 && (await stopped(r)) ? r.needs_min : 0;",
                 "a round that does not say what it left is run again next to it"),
                ("    const wantsTime = v.all_pass !== true && Number(v.needs_min) > 0 && !(v.failures || []).some((f) => f.blocking !== false);\n"
                 "    if (wantsTime && (leftOn || unconfirmed)) {", "a round held for what it left is investigated as a failure, or passes on "
                                                                    "failures that do not block with gates it never ran"),
                ("    if (!passedRound) await refused();", "a failed round is not asked whether it cleaned up"),
                # a pass that is refused is asked the same: no script for a model with no text answers, no comparison, no score
                ("    if (C.server_code_changed && outputsLacking()) {\n      await refused();", "a refused pass is taken for a round that cleaned up"),
                ("      && (comparisonFailed || !(/^pass\\b/i.test(compared) || keptOutputs))) {\n      await refused();",
                 "a pass without its output comparison is taken for a round that cleaned up"),
                ("    if (C.accuracy_claim && (v.all_pass === true || (failures.length && !blocking.length)) && !/^pass\\b/i.test(claimGate)) {\n"
                 "      await refused();", "a pass without the score is taken for a round that cleaned up"),
                ("      else if (fresh.length) unconfirmed = `${unsaid}GPU ${fresh.join(', ')}, not in use before it, is in use after it (${held})`;",
                 "a GPU the round still holds is investigated next to"),
                ("        leftRunning.push(unconfirmed);", "the closing phases launch on GPUs the run could not confirm free"),
                ("    if (unconfirmed) {\n      note('Verify', 'fail', `${unconfirmed}: nothing is investigated or repaired next to it`);",
                 "an investigation starts where the round may still hold the GPUs"),
                ("        if (String(r.left_running || '').trim() || r.all_pass === true || (r.failures || []).some((f) => f.blocking !== false)) return 0;",
                 "a round that could not stop what it started is run again with more time next to it"),
                ("const live = [...TIMED_OUT_CALLS].map((c) => `${c} timed out and may still be running`).concat(leftRunning);\n  if (live.length) {",
                 "a rollback starts next to a call that timed out, or to what a round left running"),
                # the run's own fix starts on the task's base and on no other commit
                ("base_commit: str,", "Setup cannot return the commit the task branch was made on"),
                ("C.base_commit = String(s.base_commit || '').trim();", "the run does not know the task's base"),
                ("if (!sameCommit(target, base)) {", "the run's own fix starts on a branch that is not at the task's base"),
                # a stop named for the phase the pull request failed in holds
                ("if (stopHere(at)) {\n    note(at, 'stopped', `stop_after=${at}: ${prs} did not pass", "the run's own fix starts past the phase the operator named"),
                # the run's own fix is prepared as any fix, at the priority the problem has without a usable fix PR
                ("C.existing_prs = [];", "the PR phase writes a verification comment for the run's own fix"),
                ("priority_without_pr: { type: 'string', enum: ['P0', 'P1', 'P2', ''] },", "Triage cannot say the priority without the pull request"),
                ("const without = String(tri.priority_without_pr || '').trim();\n    if (!without || without === C.priority) return;",
                 "a failure that was P1 only for its open fix PR stays P1 once that PR has failed"),
                ("if (tried !== EXISTING_FAILED) return tried;\n    // The existing fix did not pass: its comment is drafted, the task branch is "
                 "back at the base, and the run goes\n    // on to a fix of its own from here, as for an issue nobody had opened a pull request "
                 "for.\n    withoutUsablePr(`${prs} was open`);", "a failure that was P1 only for its open fix PR stays P1 once that PR has failed"),
                # the triage's priority holds while a pull request it lists as a fix is open and has not failed here
                ("if ([...theirs.others, ...theirs.foreign].some((p) => p.state === 'open' && p.fixes)) return;",
                 "the priority changes while another fix is open, or a pull request that was only looked up keeps it"),
                # the pull request that failed, listed a second time, is no other fix: one entry for one pull request
                ("const i = kept.findIndex((q) => q.pr === p.pr && (!q.repo || !p.repo || q.repo === p.repo));",
                 "a pull request listed twice is two candidates, and the one that failed keeps the priority under its second entry"),
                # the two entries are read together: open only where both have it so, a fix only where neither says it is none
                ("kept[i] = { ...q, state: q.state === 'open' ? p.state : q.state, fixes: q.fixes && p.fixes, repo: q.repo || p.repo,",
                 "a pull request an entry gives as closed, or as no fix, is applied or counted as a fix on its number alone"),
                (".map((p) => (typeof p === 'string' && !needHead ? { pr: p, state: 'open' } : p)).filter((p) => p && typeof p === 'object')",
                 "an issue's pull request given by its number is dropped, or a ci run takes a bare number for an open pull request"),
                ("fixes: p.fixes !== false }))", "a pull request the triage does not find to fix the problem counts as an open fix"),
                ("      + `requests the run may apply (apply_prs: ${theirs.said.join(', ')}), and none of these. The run fixes the problem itself`);\n"
                 "    withoutUsablePr('the triage took a fix PR for open');",
                 "a problem whose only open pull requests were declined and are no fixes keeps the priority of one with a fix open"),
                ("      + 'repository to apply: the run fixes the problem itself');\n"
                 "    // The triage set the priority as for a problem with an open fix, and returned none of this repository that is\n"
                 "    // open: the problem has the priority it has without one, unless a fix is open in another repository.\n"
                 "    withoutUsablePr('the triage took a fix PR for open');",
                 "a problem triaged with a fix open keeps that priority where none is open"),
                # only a score that was measured short of the claim is the pull request's failure
                # no score is read out of the words of an accepted round: it attributes nothing
                ("return { ok: false, reason: 'the round was accepted without the score the fix must restore' };",
                 "an accepted round without the score gets someone else's pull request a failure comment"),
                # the repository goes with the package, and the user's own word with the reproduction
                ("const placedIn = (p) => (p.repo ? { repo: p.repo } : {});", "the implementer is not told which repository the pull request is in"),
                # Setup says which repository origin is, and a pull request is placed by it before any package is made
                ("origin_repo: str,", "Setup cannot say which repository the checkout fetches from"),
                ("C.origin_repo = repoName(s.origin_repo);", "the run does not keep which repository origin is"),
                ("return p.repo && p.repo !== origin ? { ...p, pr: `${p.repo}${p.pr}` } : { ...p, repo: origin };",
                 "a pull request placed in another repository is fetched from origin under its number, or a bare number is placed nowhere"),
                ("files: [], depends_on: [], ...placedIn(theirs.apply) };", "an issue's package names no repository"),
                ("files: [], depends_on: [], ...placedIn(fix.apply) };", "a ci task's package names no repository"),
                ("approved_prs: MODE === 'issue' ? approvedPrs() : [],", "the reproduction is not told the user's word"),
                ("return said.some((w) => /^\"?none\"?$/i.test(w)) ? [] : said.map((p) => prRef(p)).filter(Boolean);",
                 "the reproduction is told the Intake's reading for the user's word, or a word that says none as well approves a pull request"),
                # the user is told what the triage found of a pull request, and what the run had run when it asks
                ("if (!lookedUp.length) return `open, and said to fix this ${what}`;", "a pull request that is no fix by the triage is put to the user as one"),
                ("const before = at === 'Reproduce' ? 'before it applied any pull request' : 'before it ran any code that is not on main';",
                 "a run that asks after the reproduction says that nothing but main has run"),
                ("${status === 'ready_for_review' ? \"; once the run's own pull request is open, add its link to that comment\" : ''}",
                 "the user is told to link a pull request the run does not have"),
                ("const ver = await verifyLoop(extraGates, existing);\n  if (!ver.ok) return failed(ver, 'Verify');",
                 "a failure that is not the pull request's is decided against it"),
                # every check a trusted measurement failed, by its own name, and none that was not judged
                ("if (existing && perf.trusted && perf.failed.length) {", "a measurement that was not trusted is decided against the pull request, "
                                                                          "or a slower guard workload is not"),
                ("const judged = !!claim && !unjudged;", "a number that had no baseline to be judged against is said to have failed"),
                ("judged && HELD_OUT && p.held_out_ok !== true && 'the result does not hold at the held-out operating point',",
                 "a result that does not hold at the held-out point is said as a missed number, or left out next to one"),
                ("p.guards_ok !== true && 'on a guard workload it is slower than the baseline beyond the noise band',", "the run cannot tell a guard that failed"),
                ("return existingFailed(existing, 'Performance', `${perf.failed.join('; ')}${perf.summary ? ` (${perf.summary})` : ''}`);",
                 "the comment is written from a reason that names a check which did not fail"),
                ("const tried = await deliver([wp], gates, issueClaim, runPerf, prs);", "an issue's existing fix is not verified as someone else's"),
                # a ci task takes the same path: the pull request is verified as someone else's, and the run's own fix follows a bisect
                ("const tried = await deliver([wp], gates, ciClaim, perfFailure ? true : 'fix', pr);",
                 "a ci task's existing fix is repaired on top, or the run stops, where it does not pass"),
                ("  C.existing_prs = [];\n  delete C.existing_pr;", "the roles after the comment are still told of a pull request under verification")):
            self.assertIn(said, src, why)
        self.assertEqual(src.count("if (tried !== EXISTING_FAILED) return tried;"), 2, "an issue and a ci task both go on to a fix of their own")
        issue = src[src.index("async function runIssue() {"):src.index("async function runCi() {")]
        self.assertLess(issue.index("if (tried !== EXISTING_FAILED) return tried;"), issue.index("enter('Diagnose');"),
                        "the run's own fix does not start with a diagnosis")
        ci = src[src.index("async function runCi() {"):src.index("async function runPerf() {")]
        self.assertLess(ci.index("if (tried !== EXISTING_FAILED) return tried;"), ci.index("enter('Bisect');"),
                        "a ci task's own fix does not start with a bisect")
        # The repair of a fix of the run's own is unchanged: the check for someone else's comes first.
        self.assertLess(src.index("if (existing && inv.in_additions !== true\n"),
                        src.index("const fix = await implementAll(inv.work_packages, undefined, existing);"))
        # The comment is drafted before anything stops the run, and the branch is rolled back before a stop holds.
        fb = src[src.index("async function existingFailed(prs, at, why) {"):src.index("async function deliver(")]
        self.assertLess(fb.index("ROLLBACK, 'implementer:rollback:existing');"), fb.index("if (!sameCommit(target, base)) {"))
        self.assertLess(fb.index("if (!sameCommit(target, base)) {"), fb.index("R.done.length = 0;"),
                        "the pull request's record is cleared before the branch is known to be at the base")
        self.assertLess(fb.index("const cm = await call('pr_engineer', 'comment'"), fb.index("if (live.length) {"))
        self.assertLess(fb.index("if (live.length) {"), fb.index("ROLLBACK, 'implementer:rollback:existing');"))
        self.assertLess(fb.index("ROLLBACK, 'implementer:rollback:existing');"), fb.index("if (stopHere(at)) {"))

    def test_the_documents_say_it(self):
        role = (ROOT / "roles" / "pr_engineer.md").read_text(encoding="utf-8")
        self.assertIn("\n## PHASE=comment (issue, ci: an existing fix PR that did not pass verification)\n", role)
        phase = " ".join(role[role.index("## PHASE=comment"):].split())
        for said in ("Its author is owed what the run saw, whatever becomes of the fix the run now makes itself",
                     "You change no code and run nothing: every number comes from the ledger",
                     "`RUN_DIR/pr_comment.md`", "the commit of it the run applied",
                     "what passed, since a comment that lists only failures misleads",
                     "no verdict on the pull request, no request to close it, and no attribution line",
                     # the comment is written before the run knows what becomes of its own fix
                     "Promise nothing about what follows", "it ends with what was measured, and names no pull request to come",
                     "its result tells the human to add that pull request's link when posting",
                     "Run the leak scan on it as on a PR body",
                     # the branch still carries the pull request: its findings are not the comment's
                     "rewrite the comment until the scan finds nothing in it",
                     "a finding there is not the comment's, and not yours to clear",
                     "name what the scan found on the branch in `branch_findings`, empty when it found nothing there",
                     '"branch_findings": "<what the leak scan found on the pull request\'s branch | \'\'>"',
                     '"comment_path": "/abs/RUN_DIR/pr_comment.md"'):
            self.assertIn(said, phase)
        self.assertIn("the reproduction or the failing CI test still fails", phase, "the comment phase serves a ci task too")
        for path, said in (
                # a ci task takes the same path: the comment, then a bisect and a fix of the run's own
                ("knowledge/ci_triage.md", "One that does not pass is answered, then replaced, as for an issue (`issue_triage.md` §4"),
                ("knowledge/ci_triage.md", "the run drafts a comment for that pull request with what it measured (`RUN_DIR/pr_comment.md`, for a "
                                           "human to post), takes the pull request off the task branch, and goes on to Bisect and a fix of its "
                                           "own, as for a failure nobody had opened a pull request for"),
                ("knowledge/ci_triage.md", "That fix's pull request names the earlier one, and says in one sentence what it did not pass"),
                ("knowledge/ci_triage.md", "Only what is shown to be the pull request's counts against it: where that is not shown, the run stops "
                                           "for a human, as it does for an issue"),
                ("roles/ci_guardian.md", "and no bisect follows where it passes. One that does not pass gets a comment with what the run measured, "
                                         "and the run then bisects and fixes the failure itself"),
                ("roles/ci_guardian.md", "With `existing_pr_result`, a pull request for this failure was verified first and did not pass"),
                ("roles/ci_guardian.md", "use it, and plan from the culprit, not as a patch on that pull request"),
                # an issue goes by the user's word, as a ci task does, and is asked before the reproduction
                ("knowledge/issue_triage.md", "**An existing fix is verified on the user's word.**"),
                ("knowledge/issue_triage.md", "The run applies one only on the user's word, whoever wrote it, as for a CI failure (`ci_triage.md` §2, "
                                              "which says what counts as that word): the task names the pull request (`apply_prs`), or says "
                                              "`none`. The triage's action (`push_existing_pr`) is no such word"),
                ("knowledge/issue_triage.md", "A run that can reach the fix without it stops after Triage and asks which one to verify, or none, "
                                              "before anything is reproduced: asked later, the answer would cost the reproduction a second time"),
                ("knowledge/issue_triage.md", "A run that stops before its fix applies nothing, and is not asked"),
                ("knowledge/issue_triage.md", "A pull request the task names is looked up whatever the triage's action: where the triage returns it "
                                              "open it is verified on that word, and where it does not, the record says why it was not"),
                ("knowledge/issue_triage.md", "With `none` the run fixes the problem itself, with a diagnosis, at the priority the problem has while a "
                                              "pull request is open for it"),
                ("knowledge/issue_triage.md", "| `push_existing_pr` | an open fix PR exists | on the user's word (`apply_prs`): verify it on AMD "
                                              "hardware"),
                ("roles/issue_triager.md", "`named_prs` (the pull requests the task or the request names for the run to verify, or none)"),
                ("roles/issue_triager.md", "each as the CI guardian gives one (`ci_guardian.md`, PHASE=classify step 4)"),
                ("roles/issue_triager.md", "Your `push_existing_pr` says that such a pull request is open, not that the run may apply it"),
                ("roles/issue_triager.md", "Always give the repository: a task can name its pull request by a URL, which says where it is"),
                ("roles/issue_triager.md", "The run takes a bare number for a pull request of the checkout's `origin`, from which it is fetched, "
                                           "and applies none you place in another repository; where it does not know which repository `origin` "
                                           "is, it does not hold such a word against a bare number, and asks the user again"),
                ("knowledge/issue_triage.md", "The priority the triage gave holds while a pull request it lists as a fix is open and has not failed "
                                              "this run's verification: another one of this repository, which the run did not verify, or one in "
                                              "another repository (a component's), which the run cannot apply"),
                ("knowledge/issue_triage.md", "Where none is left (none was open after all, or the one verified did not pass and no other is "
                                              "open), the problem has the priority it has without one"),
                ("knowledge/issue_triage.md", "One the user declines is still open, and keeps it"),
                ("knowledge/issue_triage.md", "one the triage does not itself find to fix it (`fixes: false`) keeps no priority"),
                ("knowledge/issue_triage.md", "The word covers the reproduction as well: a reporter's commit that is on no main and no release, a "
                                              "pull request's head or a fork's branch, is its author's code, and that arm runs only where the "
                                              "user's own word names that pull request, and does not say `none` as well"),
                ("knowledge/issue_triage.md", "keeps no priority, and the user is told what the triage found where the run asks which one to "
                                              "verify"),
                ("roles/issue_triager.md", "the run tells the user what you found where it asks which one to verify, still verifies it on the "
                                           "user's word, and does not count it as an open fix where it decides the priority"),
                ("roles/ci_guardian.md", "Where your reading of its diff does not find it to fix this failure, mark it `\"fixes\": false`: the user "
                                         "is told so where the run asks which one to verify"),
                ("roles/implementer.md", "Nor where that ledger does not show the commits to be this package's PR: the same number, fetched from "
                                         "the repository `origin` is now, and the one the package names (`repo`) where it names one"),
                ("roles/implementer.md", "where the earlier ledger names no repository for the fetch, or another, apply the PR from step 3, which "
                                         "checks `origin` first"),
                ("roles/implementer.md", "with the PR's number and the repository you fetched it from (`origin`, as `<owner>/<repo>`): results "
                                         "are for the PR at that commit, and a retry reuses its commits only for the same PR of the same "
                                         "repository"),
                ("roles/issue_triager.md", "One of them that your reading of its diff does not find to fix this problem is returned all the same, "
                                           "marked `\"fixes\": false`"),
                ("roles/issue_triager.md", "`approved_prs` (the pull requests the user's own word names for the run to apply, or none)"),
                ("knowledge/issue_triage.md", "A commit that is the repository's own (on main or a release) runs as it is. One that is only on a "
                                              "pull request's branch or on a fork is its author's code, and runs only on the user's word (§4)"),
                ("roles/issue_triager.md", "The reporter's commit runs here only where it is the repository's own: on main or on a release"),
                ("roles/issue_triager.md", "run that arm only where the commit is the head of a pull request in `approved_prs` (the ones the user's "
                                           "own word names), else skip it, say so in `evidence`, and leave `reproduced_on_reporter` out"),
                ("roles/implementer.md", "where the package names the repository the PR is in (`repo`), check first that `origin` is that "
                                         "repository (`git -C <worktree> remote get-url origin`)"),
                ("roles/implementer.md", "Where it is another, fetch nothing and return `blocked`, naming both: the user's word was for that "
                                         "repository's PR, and `origin`'s PR of the same number is another one, whose code nobody asked to "
                                         "run"),
                ("roles/issue_triager.md", "Look up each pull request in `named_prs` as well, whether or not your own search found it, and return it "
                                           "with its `state` as the API gives it now"),
                ("templates/task_definition.md", "so the run applies one only when it is named here, whoever wrote it | | optional | optional | "
                                                 "optional | |"),
                ("knowledge/issue_triage.md", "**An existing fix that does not pass is answered, then replaced.**"),
                ("knowledge/issue_triage.md", "nothing is repaired on top of it"),
                ("knowledge/issue_triage.md", "goes on to Diagnose and a fix of its own, as for an issue nobody had opened a pull request for"),
                ("knowledge/issue_triage.md", "That fix's pull request names the earlier one and says in one sentence what it did not pass"),
                ("knowledge/issue_triage.md", "a measurement that could not be trusted decides nothing"),
                ("knowledge/issue_triage.md", "where it does not pass, the comment says so and the run fixes the failure itself |"),
                ("roles/investigator.md", "**After an existing fix PR that did not pass** (`existing_pr_result`"),
                ("roles/investigator.md", "plan from the root cause, not as a patch on that pull request"),
                ("roles/issue_triager.md", "With `existing_pr_result` an open fix PR was verified first and did not pass"),
                ("roles/issue_triager.md", "Say that the fix now offered is another one only for `ready_for_review`, where the run has one"),
                ("roles/issue_triager.md", "for any other ending say what the run reached after it (a diagnosis, a stop), and promise no fix"),
                ("roles/issue_triager.md", "return `priority_without_pr` as well, the priority it has when no usable fix PR exists: the run takes "
                                           "it when no pull request you list as a fix is left open (none was open after all, or the one it "
                                           "verified did not pass and no other is)"),
                ("roles/issue_triager.md", '"priority_without_pr": "<with push_existing_pr: P0 | P1 | P2, the priority with no usable fix PR>"'),
                ("roles/director.md", "With `existing_pr_result`, say that the run first verified that pull request"),
                ("roles/director.md", "only `ready_for_review` has a pull request to link from that comment, and the comment itself promises none"),
                # the run's own fix after it is prepared as any fix
                ("roles/pr_engineer.md", "With `existing_pr_result` the run first verified someone else's open fix, which did not pass"),
                ("roles/pr_engineer.md", "Step 5 writes a PR body for it, with the attribution line, and not a verification comment, whatever the "
                                         "triage record says of an existing PR"),
                # verified as it is
                ("roles/implementer.md", "`verify_only` (true when the package applies someone else's pull request that the run verifies as it is"),
                ("roles/implementer.md", "A cherry-pick that conflicts is not resolved: `git cherry-pick --abort`"),
                ("roles/implementer.md", "return `blocked` with the files that conflict in `conflicts`"),
                ("roles/implementer.md", "name the files only when git reported the conflict, never for another reason you could not go on"),
                ("roles/implementer.md", "the author's code and tests stay as they are, and where they fail, that is what the run reports"),
                ("roles/test_engineer.md", "`left_running` says what is left and where"),
                ("roles/test_engineer.md", "InferPilot then starts no fix round and no rollback next to it"),
                ("roles/test_engineer.md", '"left_running": ""'),
                # every answer says it; what the run added on top of the pull request is told apart from the pull request
                ("roles/test_engineer.md", "every answer gives it: one that leaves it out is taken for no answer, not for a gate that cleaned up"),
                ("roles/test_engineer.md", "nor the call that would finish the gate"),
                ("roles/test_engineer.md", "a gate that fails says in `failed_in` whose the failure is"),
                ("roles/test_engineer.md", "`additions`: only what the run added on top fails, a test the implementer wrote in a commit of its own "
                                           "after the author's"),
                ("roles/test_engineer.md", "Where both fail, it is `pr`"),
                ("roles/test_engineer.md", '"failed_in": "<verify_only, a failed gate: pr | additions>"'),
                ("roles/test_engineer.md", "Its `left_running` speaks for the gate as a whole: what the call before could not stop is named there "
                                           "too"),
                ("roles/test_engineer.md", "With `added_to` the package is the run's own, added on top of such a pull request"),
                ("roles/test_engineer.md", "`pr` there is a defect of the pull request that the addition shows"),
                ("roles/implementer.md", "`added_to` (the pull request under verification that this package is added on top of"),
                ("roles/implementer.md", "A test of the PR's that cannot fail (the test engineer finds that it passes without the change) is treated "
                                         "the same way: that is no failure of the fix, so add a test of your own that can fail"),
                ("roles/verify_engineer.md", "gives a round that asks for more time (`needs_min`) none while something is"),
                ("roles/verify_engineer.md", "Where a round it does not accept leaves the field out (one that failed, or a pass it refuses: one "
                                             "without the result the fix is accepted on), it calls PHASE=gpus once more before anything else "
                                             "works on these GPUs (`round: after <n>`)"),
                ("roles/verify_engineer.md", "A GPU idle before the round and in use after that stop counts as one the round still holds"),
                ("roles/verify_engineer.md", "With `round: after <n>` the call follows round `<n>`, which did not say whether it left anything "
                                             "running, and was not accepted or asked to be run again with more time"),
                ("roles/verify_engineer.md", "Such a call returns two fields more, in every answer. `left_running`: what you could not stop or "
                                             "could not find the log of, the empty string when all of it stopped"),
                ("roles/verify_engineer.md", "A driver or a suite that holds no GPU shows nowhere else"),
                ("roles/verify_engineer.md", "And `in_use_gpus`: the HIP number of every pinned GPU still in use, as a list (`[\"0\", \"1\"]`), "
                                             "empty when none is"),
                ("roles/verify_engineer.md", "InferPilot compares the numbers of the list, and reads no words for them"),
                ("roles/verify_engineer.md", 'Return for it: `{"in_use": "GPU 1: VRAM 12%, GPU 40%, pids 777 | \'\'", "in_use_gpus": ["1"], '
                                             '"left_running": ""}`'),
                ("roles/verify_engineer.md", "A round that needs more time and is not run again, for that or for what its own `left_running` "
                                             "names, is unfinished: InferPilot does not accept it, also where every failure it lists is one that "
                                             "does not block"),
                # what a PR phase exported from the branch that was rolled back does not stay next to the next export
                ("roles/implementer.md", "once the rollback of `ALL` is clean, move `RUN_DIR/patches`, `RUN_DIR/patches_additions` and "
                                         "`RUN_DIR/pr_body.md` to `RUN_DIR/failed/` where they exist"),
                ("roles/implementer.md", "`git am patches/*.patch` (README step 5) would replay the commits that were rolled back with the fix "
                                         "that replaces them"),
                ("roles/verify_engineer.md", "A round that asks for more time without the field is checked the same way before it is run again, "
                                             "and is not run again where the check could not stop something"),
                ("roles/investigator.md", "Say `in_additions` with whatever verdict you return for a failure that is the additions'"),
                ("knowledge/issue_triage.md", "The pull request stays on the branch until the comment for it is drafted, which reads the branch"),
                ("knowledge/issue_triage.md", "after a Verify round that is not accepted and does not say, the verify engineer stops what is left "
                                              "and checks the GPUs first, and nothing is investigated where it could not stop something, or where "
                                              "a GPU that was idle before the round is in use"),
                ("knowledge/issue_triage.md", "A measurement that fails after the pull request passed one is not the pull request's to answer for"),
                ("roles/verify_engineer.md", "`left_running` names one you cannot stop, and a GPU the round still holds, and is the empty string "
                                             "when everything stopped: say one or the other in every answer"),
                ("roles/verify_engineer.md", "After a round that failed, InferPilot starts no investigation, repair or rollback next to what is left"),
                ("roles/investigator.md", 'Add `"in_additions": true` when what fails is in what the run added on top of it'),
                ("roles/investigator.md", "your work packages then repair those additions and leave the author's commits alone"),
                ("roles/investigator.md", "Without it the failure is the pull request's: the run reports it there, and nothing is repaired"),
                ("roles/implementer.md", "`reset_to` is the commit the branch is at once you are done, as `git -C <worktree> rev-parse HEAD` gives "
                                         "it then, not the one you meant to reach"),
                ("roles/implementer.md", "it compares the two, and starts nothing on a branch that is elsewhere"),
                ("roles/director.md", "Return it (`base_commit`): a rollback of the whole task has to come back to that commit"),
                ("roles/director.md", '"base_commit": "<full sha>"'),
                ("roles/director.md", "With `branch_findings`, give what the leak scan found on that pull request's own branch"),
                ("knowledge/issue_triage.md", "What the run adds on top of the pull request is the run's own, and stays apart from it"),
                ("knowledge/issue_triage.md", "A failure there is repaired there (the unit gate says `failed_in`, the investigator `in_additions`), "
                                              "and is never held against the pull request"),
                ("knowledge/issue_triage.md", "a failure of the pull request found then is answered as one found the first time"),
                ("knowledge/issue_triage.md", "every round has to have said that it left nothing running (`left_running`, in every unit and Verify "
                                              "answer;"),
                ("knowledge/issue_triage.md", "the branch has to be at the task's base (`base_commit`, which Setup returns): the run's own fix "
                                              "starts on no other commit"),
                ("roles/investigator.md", 'Add `"attributed": true` when the controls show that the failure is the change\'s although you cannot explain it'),
                ("roles/investigator.md", "Leave it out where a control was interrupted, ended another way or was not run"),
                ("knowledge/issue_triage.md", "Verified as it is means that no conflict is resolved and no fix round repairs a test of its own that fails"),
                ("knowledge/issue_triage.md", "And only what is shown to be the pull request's counts against it"),
                ("knowledge/issue_triage.md", "A comparison that decided nothing, a round accepted without the score the fix must restore, a "
                                              "package blocked for another reason and an answer that never came prove nothing"),
                ("knowledge/issue_triage.md", "unless another pull request the triage lists as a fix is still open, since only a P0 gets a "
                                              "workaround here for a component's defect"),
                ("knowledge/ci_triage.md", "A pull request is fetched from the checkout's `origin` by its number, and Setup says which repository "
                                           "that is: one returned under such a number and placed in another repository is not applied, and one "
                                           "returned without a repository is origin's"),
                ("knowledge/ci_triage.md", "Only where Setup did not say is a word that names its repository held neither for nor against a pull "
                                           "request that came back without one: the run asks, and the number is the answer"),
                ("roles/director.md", "Return the repository `origin` is as well (`origin_repo`: `<owner>/<repo>`, from `git -C <framework_dir> "
                                      "remote get-url origin`): a pull request is fetched from it by its number, and InferPilot applies none "
                                      "that a triage or a classification places in another repository"),
                ("roles/director.md", '"origin_repo": "<owner>/<repo>", "gpu_ids": "0,1,2,3",'),
                ("knowledge/issue_triage.md", "Nothing is rolled back next to a call that may still be running"),
                ("knowledge/issue_triage.md", "A stop named for the phase the pull request failed in holds as well"),
                ("knowledge/issue_triage.md", "That fix has the priority the problem has without a usable fix PR"),
                ("knowledge/issue_triage.md", "The comment promises no fix: it is written before the run knows what becomes of its own"),
                ("knowledge/pr_playbook.md", "names that PR and says in one sentence what it did not pass"),
                ("templates/issue_triage.md", "the comment drafted for it (`pr_comment.md`)"),
                ("README.md", "| `pr_comment.md` |"), ("README.zh-CN.md", "| `pr_comment.md` |")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)


class RecheckOnMainTest(unittest.TestCase):
    """A fix is verified against the commit its run began on, and main moves meanwhile. Before the pull request
    is prepared, the fix's gate runs again on the latest main without the fix (roles/verify_engineer.md,
    PHASE=recheck): a failure main no longer shows gets no pull request, and the run ends as fixed on main. A
    verified fix is dropped only on proof; a check that decides less prepares the pull request."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_run_checks_before_the_first_pr_round_and_drops_a_fix_only_on_proof(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for said, why in (
                ("const RECHECK = S({ on_main: { type: 'string', enum: ['fails', 'passes', 'inconclusive'] }, main: str, main_import: str,",
                 "the check cannot say that it decided nothing"),
                ("test_path: str, fixed_by: str, evidence: str, left_running: str }, ['on_main', 'left_running']);",
                 "an answer that does not say what is left running is taken for one that says nothing is"),
                # only the test, the verify and the performance engineer produce numbers that count (guardrails.md)
                ("const rc = await call('verify_engineer', 'recheck',", "the check is run by a role whose numbers do not count"),
                ("inputs({ extra_gates: extraGates, claim: claim || '', time_limit_min: minutes(timeoutFor('verify_engineer', 'recheck')),\n"
                 "      env_record: envRecord }),", "the check is not given the fix's gate, the number to restore, its limit or where to record the image"),
                # the record of the image's packages is this invocation's, and the cleanup after the check is given the same one
                ("const RECHECK_ENV_ID = Date.now().toString(36);", "a retry of the task in another container restores the old image's packages"),
                ("const envRecord = `${C.run_dir}/recheck_env.${RECHECK_ENV_ID}.txt`;", "the record is not this invocation's"),
                ("RECHECK, label, ONE_SESSION);", "an answer that cannot be used is asked for again under what is left of the same limit"),
                ("const rc = await recheckOnMain(extraGates, runPerf === true ? perfClaim : '');", "main is not held to the number a performance problem must restore"),
                ("const granted = GRANTED_MS['issue_triager:reproduce'] || 0;", "a reproduction that was granted more time is run again with less"),
                ("const left = String(rc.left_running || '').trim();", "the pull request is prepared next to what the check could not stop"),
                ("const inTree = (p) => p.startsWith(`${C.run_dir}/recheck/`) && !/(^|\\/)\\.\\.(\\/|$)/.test(p);",
                 "a gate that ran the fixed tree passes for main"),
                ("ownTest && !inTree(test) &&", "a failing test collected from the task worktree passes for main's"),
                ("const lacks = [!sha && 'the commit of main it ran on', !evidence && 'the runs it rests on',", "a bare answer drops a verified fix"),
                ("C.recheck = R.recheck = {", "the report and the reply have only a note's 600 characters of the check"),
                ("if (TIMED_OUT_CALLS.has(label)) {", "the pull request is prepared next to a check that may still be running"),
                ("const gpus = await call('verify_engineer', 'gpus', inputs({ round: 'recheck', env_record: envRecord }), RECHECK_CLEANUP,\n"
                 "      'verify_engineer:gpus#recheck');", "what a check without an answer left on the GPUs is not stopped, or its record is not "
                                                           "the one the cleanup reads"),
                ("const GPU_CHECK = S({ in_use: str }, ['in_use']);", "an ordinary GPU check is asked about the image"),
                ("const RECHECK_CLEANUP = S({ in_use: str, env_changed: str }, ['in_use', 'env_changed']);",
                 "a cleanup that does not say whether the image changed is taken for a clean image"),
                ("const changed = String(gpus.env_changed || '').trim();\n    if (changed) {", "the pull request is prepared in an image the check left changed"),
                ("if (rc.fixed) return finish('fixed_on_main', 'PR');", "a fix main no longer needs still gets a pull request"),
                ("if (rc.stop) return finish('blocked', 'PR');", "the run goes on next to a check that may hold the GPUs"),
                ("if (PHASE !== 'PR') enter('PR');", "the PR phase is entered twice")):
            self.assertIn(said, src, why)
        self.assertLess(src.index("const rc = await recheckOnMain(extraGates, "), src.index("const pr = await preparePR(round);"),
                        "the check comes after the first pull request round")
        self.assertIn("only the test engineer, the verify engineer and the performance engineer produce numbers that count",
                      self.flat("knowledge/guardrails.md"))
        self.assertNotIn("PHASE=recheck", (ROOT / "roles" / "pr_engineer.md").read_text(encoding="utf-8"),
                         "the PR engineer, whose numbers do not count, still has the check")

    def test_the_documents_say_it(self):
        role = (ROOT / "roles" / "verify_engineer.md").read_text(encoding="utf-8")
        self.assertIn("\n## PHASE=recheck (issue, ci: before the pull request)\n", role)
        phase = " ".join(role[role.index("## PHASE=recheck"):].split())
        for said in ("A failure that main no longer shows needs no pull request", "changes nothing",
                     "so `passes` is said only on proof; anything short of it is `inconclusive`",
                     "a throwaway worktree of the latest main, without the fix",
                     "A `RUN_DIR/recheck` an earlier call left behind is removed first",
                     # the fetch is the framework's, not that of the directory the call runs in
                     "Then `git -C <framework_dir> fetch origin`",
                     "a bare fetch there leaves `origin/main` of the framework where it was",
                     # an earlier attempt may have left a server that reads the tree
                     "Before removing it, stop what that call launched",
                     "Stop every launch whose log is under `RUN_DIR/logs/recheck/`",
                     "Where you cannot confirm that nothing of it still runs, leave the tree as it is, run nothing, and answer `inconclusive` "
                     "with `left_running` naming what is left",
                     "The log of each launch goes in `RUN_DIR/logs/recheck/`",
                     # the image is the one the fix was verified in, before the check and after it
                     "First write the image's packages to `env_record`",
                     "an earlier attempt of this check wrote it in this invocation of the run",
                     "A `RUN_DIR/recheck_env.*.txt` under another name is an earlier invocation's",
                     "it describes another image, so leave it alone, and never restore from it",
                     "Put the change into effect for these runs in a directory of the check's own",
                     "Never in place: this call changes nothing, the pull request is checked in this image after it",
                     "Where main's change must replace a package of the image, or cannot be put into effect at all, answer `inconclusive`",
                     "Then compare the image's packages with `env_record`",
                     "one you cannot put back goes in `left_running` too",
                     # the gate was written for the task worktree, which has the fix
                     "Point the gate at that tree, and at nothing else",
                     "set `TREE` to the recheck worktree", "replace every path of the task worktree in the command itself",
                     "prints where the framework was imported from (sglang: `sglang.__file__`): return that path as `main_import`",
                     "For a failing test, return the file it was collected from as `test_path`",
                     "InferPilot counts `passes` only when both lie in `RUN_DIR/recheck`",
                     # main's own environment
                     "Main runs in the environment its own files call for",
                     "where main has changed a dependency declaration or the Dockerfile since `<base>`, that may be its fix",
                     # an intermittent failure
                     "as many times as the base needed to show the failure (the ledger has the counts), at least 6 for a failure that did "
                     "not show on every run there",
                     "one clean run after an intermittent failure is not evidence",
                     "keep a quarter of the time to it, at most 15 minutes, for step 6",
                     # a failure that main hides is not fixed
                     "The failing test was collected and ran, not skipped, deselected or marked as expected to fail",
                     "A number reaches `claim` and a score `accuracy_claim`, as the run established them",
                     "not a threshold main has lowered since",
                     "a test main now skips, or a threshold it has loosened, where the failure may be hidden and not fixed",
                     "A run that fails another way (an import error, a server that stops for another reason)",
                     # what the reply is checked against, and what is left behind
                     "Write the same in the ledger (`RUN_DIR/experiment_ledger.md`)",
                     "keep each run's log under `RUN_DIR/logs/`, not in the worktree",
                     "What you could not stop goes in `left_running`, whatever the answer, and an empty string when all of it stopped",
                     "Remove the worktree once everything you started has stopped",
                     '"on_main": "fails | passes | inconclusive", "main": "<sha of the main it ran on>"',
                     '"left_running": ""'):
            self.assertIn(said, phase)
        for path, said in (("knowledge/pr_playbook.md", "A fix (issue, ci) is checked against main once more before its PR is prepared"),
                           ("knowledge/pr_playbook.md", "no PR is prepared, and the run ends as fixed on main"),
                           ("knowledge/pr_playbook.md", "A verified fix is dropped only on proof"),
                           ("knowledge/pr_playbook.md", "A check that decides less than that prepares the PR"),
                           ("roles/director.md", "or the check on the latest main before the pull request"),
                           # the report names the fix whichever phase named it
                           ("roles/director.md", "and name the fix (`fixed_by`), whichever phase named it: Classify for a CI job whose tests pass "
                                                 "on main, Bisect for an issue, or the check on the latest main before the pull request"),
                           # bisect_fixed is an issue's: a ci task is given the range, and no run that does not exist
                           ("roles/director.md", "Where none names it, say that the change that fixed it is not named, and give the range it "
                                                 "lies in"),
                           ("roles/director.md", "For an issue, give the `bisect_fixed` run that would name it; a ci task has no such run, so offer "
                                                 "none"),
                           ("roles/verify_engineer.md", "With `round: recheck`, look at the image's environment as well, once the launches have "
                                                        "stopped"),
                           ("roles/verify_engineer.md", "`env_changed` names what you could not put back"),
                           ("roles/verify_engineer.md", "`env_record` is this invocation's record, and the only one that counts"),
                           ("roles/verify_engineer.md", "Never compare with that one, and never restore from it"),
                           ("roles/verify_engineer.md", "Give it in every answer to this round, the empty string included: an answer without it is "
                                                        "taken for no answer, and the run stops"),
                           ("roles/director.md", "say that its branch was not proposed, and where it is"),
                           ("roles/issue_triager.md", "main fixed it while the run worked on a fix of its own, which is not offered"),
                           ("roles/verify_engineer.md", "`recheck` when it follows a check on the latest main that left no answer"),
                           ("README.md", "before the PR of a fix, runs its gate again on the latest main without the fix"),
                           ("README.zh-CN.md", "修复提 PR 之前，在最新的 main 上不带修复重跑一次它的 gate")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)


class G2NumbersTest(unittest.TestCase):
    """G2 is accepted on numbers the verify engineer returns apart from its words (g2), which the run checks
    wherever gsm8k is put to the change: a sentence in `gates` can stand over a set that was cut short, over
    another commit's scores, or over a percentage (knowledge/validation_doctrine.md, *G2 is accepted on its
    numbers*)."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_run_holds_an_accepted_round_to_the_numbers(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        body = re.search(r"\nconst VERIFY = S\(\{(.*?)\n\}, \[", src, re.S).group(1)
        self.assertIn("g2: S({ commit: str, base_commit: str, no_baseline: str, sets: arr(G2_SET) }, ['commit', 'sets']),", body,
                      "the Verify answer has no place for G2's numbers")
        for line, broken in (
                # the scores and the counts are asked of an accepted round, not of every answer: a set with a question unanswered
                # has no score, and a harness that ended without its report no count
                ("const G2_SET = S({ set: str, gate: str, fix: num, base: num, questions: num, answered: num, base_answered: num, budget: num },\n"
                 "  ['set']);", "a round whose set has no score or no count cannot report its failure"),
                ("if (!s || !(Number.isInteger(asked) && asked > 0)) return", "an accepted round need not say how many questions a set has"),
                ("const G2_POINT = 0.01;", "the bound is no longer a point"),
                ("if (!g2 || typeof g2 !== 'object' || !Array.isArray(g2.sets) || !g2.sets.length) return 'it gives no scores (g2)';",
                 "a round without numbers is accepted on its words"),
                # the commit under verification is the one the branch is at, as the implementer last said it, a revert included
                ("if (sub === 'rollback') branchTip = String((r && r.reset_to) || '').trim();\n"
                 "  else if (sub === 'implement' && r && String(r.commit || '').trim()) branchTip = String(r.commit).trim();",
                 "the run does not follow the branch through a package's commit and a rollback"),
                ("const r = await callRole(role, sub, ins, schema, label, opts);\n  if (role === 'implementer') branchMoved(sub, r);",
                 "an answer of the implementer's does not move the branch's tip"),
                ("if (!branchTip) return `the run does not know which commit the task branch is at",
                 "a round is accepted where a rollback named no commit, on whatever commit its scores name"),
                ("if (!sameCommit(commit, branchTip)) return `its scores are of ${commit}, and the commit under verification is ${branchTip}`;",
                 "another commit's scores are taken for the change's"),
                # a feature's baseline is the one Setup measured; only a fix may have another, or none
                ("if (!fix && !setupBase) return", "a feature is accepted where Setup named no commit of the baseline"),
                ("if (!fix && baseCommit && !sameCommit(baseCommit, setupBase)) {",
                 "a feature is compared with a baseline Setup did not measure, or a fix cannot be compared with the last commit that served"),
                # Setup's record of the baseline: every set it measured, each with the score it returned
                ("baseline_accuracy: arr(S({ set: str, score: num, questions: num }, ['set', 'score'])),",
                 "Setup cannot return the accuracy of the baseline"),
                ("const measured = fix ? [] : (C.baseline_accuracy || []);", "a fix is held to a baseline Setup does not measure for it, or a feature to none"),
                ("if (!fix && !measured.length) return", "a feature is accepted where Setup returned no accuracy of the baseline"),
                ("const missing = measured.map((b) => b.set).filter((set) => !names.includes(set));\n  if (missing.length) return",
                 "a set Setup measured the baseline on is left out of the round's numbers"),
                ("if (!fix && !setup) return `${name}: Setup measured no baseline of it, and the round gives one (${s.base})`;",
                 "a baseline Setup did not measure is compared with"),
                ("const G2_SAME = 0.0005;", "a baseline score that is points off counts as Setup's"),
                ("if (setup && Math.abs(s.base - setup.score) > G2_SAME) return", "the baseline's score need not be the one Setup measured"),
                ("if (setup && setup.questions !== asked) return", "a set may be smaller than it was for the baseline"),
                # a baseline without its commit or its accuracy stops a feature at Setup, before the work
                ("? [!C.base_commit && 'the commit it is on (base_commit)', flaw && `its accuracy, set by set (baseline_accuracy: ${flaw})`]"
                 ".filter(Boolean) : [];", "a feature goes on from a Setup that leaves G2 nothing to hold the change to"),
                # Setup's record is taken whole or not at all
                ("const flaw = baselineFlaw(recorded);\n  C.baseline_accuracy = flaw ? [] :", "an entry of the baseline's record that is wrong is dropped, and the rest kept"),
                ("if (!isFraction(b.score)) return `${set}: its score is no fraction between 0 and 1", "a percentage passes for a score of the baseline"),
                ("if (!(Number.isInteger(b.questions) && b.questions > 0)) {", "a set of the baseline need not say how large it is"),
                ("a task's own accuracy script has to give each set's size and answers in its results (templates/task_definition.md §1.1)",
                 "a task that brings its own script is not told what the script lacks"),
                # one set at least is held to its numbers, and the record names only budgets that were judged
                ("const twice = names.find((n, i) => n && names.indexOf(n) !== i);\n  if (twice) return `${twice} is among its sets twice`;",
                 "a set given twice is held to the better of its two entries"),
                ("if (!checked) return 'every set it gives is a report-only item that the round lists as failed",
                 "a round with nothing but report-only items that failed is accepted"),
                ("judged.push({ set: name, budget });", "the record does not know which sets were compared with a baseline"),
                ("const budgets = judged.filter((j) => Math.abs(j.budget - G2_POINT) > 1e-12);",
                 "a budget is recorded as judged for a set that was compared with nothing"),
                ("if (total && b.questions !== total) return `${set}: ${b.questions} questions, and the set has ${total}`;",
                 "a part of a set of the harness passes for its baseline"),
                ("return ourAccuracy && !seen.has('gsm8k') ? 'gsm8k is not among its sets' : '';", "a baseline of the harness without gsm8k"),
                # a set is G2's or an accuracy item of the acceptance matrix's: by name, not by exclusion
                ("const ACCURACY_GATE = /^(G2|ACC-[\\w.-]+)$/i;", "a set can be reported under a gate that says nothing of accuracy"),
                ("if (!ACCURACY_GATE.test(gate)) {", "a stability failure that does not block excuses a loss of accuracy"),
                # a report-only item listed as failed without blocking stops nothing; gsm8k and a set of G2's own are none
                ("if (gate.toUpperCase() !== 'G2' && excused.has(gate) && !(ourAccuracy && name.toLowerCase() === 'gsm8k')) continue;",
                 "a report-only item that left a question unanswered stops the run, or gsm8k is excused as one"),
                # the change is judged against the score Setup measured, not the round's copy of it
                ("const base = setup ? setup.score : s.base;\n    if (s.fix < base - budget - 1e-9 && !excused.has(gate)) {",
                 "a baseline rounded down in the round's copy lets a loss past the budget through"),
                ("if (!fix && noBase) return", "a feature is accepted without the baseline Setup measured"),
                ("if (!fix) return `${name}: it gives no score of the baseline, which Setup measured`;", "a feature's set is accepted without a baseline score"),
                ("if (s.base_answered != null) {", "a baseline that was cut short passes for a fix without one"),
                ("if (noBase) return `${name}: it gives a score of the baseline, and says that there is none (${noBase})`;",
                 "a baseline score stands next to a reason why there is none"),
                # with InferPilot's harness, gsm8k and every set whole
                ("ourAccuracy = !own(C.accuracy_script);", "the run does not know whose accuracy script it measures with"),
                ("if (ourAccuracy && !names.includes('gsm8k')) {", "another set stands in gsm8k's place"),
                ("const total = ourAccuracy && known ? G2_TOTALS[name.toLowerCase()] : 0;\n"
                 "    if (total && asked !== total) return", "a part of a set passes for the set, or a task's own script is held to the harness's sets"),
                # the budget is a point, or the one the round says the task names for the set
                ("const g2Budget = (s) => (s && s.budget != null ? s.budget : G2_POINT);", "a budget the user named is ignored"),
                ("if (!isFraction(budget) || budget >= 1) return", "any number passes for a budget"),
                ("note('Verify', 'budget', `G2 judged ${budgets.map((j) => `${j.set} on a budget of ${inPoints(j.budget)}`).join(', ')}, which the round says `",
                 "the run record does not say which set was judged on which budget"),
                # a blocking failure stands whatever all_pass says
                ("const contradicted = v.all_pass === true ? (v.failures || []).filter((f) => f.blocking !== false).map((f) => f.gate) : [];",
                 "a round is accepted over a gate it reports as failed"),
                ("      v.all_pass = false;\n", "a round is accepted over a gate it reports as failed"),
                ("const excused = new Set((failures || []).filter((f) => f.blocking === false).map((f) => String(f.gate || '').trim()));",
                 "a blocking failure excuses a set below its budget"),
                ("if (baseCommit && sameCommit(baseCommit, commit)) return `the baseline it names is the change's own commit (${commit})`;",
                 "a baseline measured on the change itself is taken for a baseline"),
                ("const isFraction = (x) => typeof x === 'number' && Number.isFinite(x) && x >= 0 && x <= 1;", "a percentage passes for a score"),
                ("if (!isFraction(s.fix)) return", "an accepted round gives no score of the change"),
                ("if (Number(s.answered) !== asked) {", "a set the change did not answer whole has a score"),
                ("if (Number(s.base_answered) !== asked) return", "a baseline that did not answer the set whole is compared with"),
                ("if (!noBase) return `${name}: it gives no score of the baseline, and no reason why there is none (g2.no_baseline)`;",
                 "a score without a baseline is accepted without the reason"),
                # where gsm8k is put to the change, and only for a round the run would accept
                ("const g2Due = (!BEFORE_A_FIX[MODE] || C.server_code_changed) && C.text_model !== false;",
                 "a fix to tests alone or an output comparison is asked for scores, or a feature is not"),
                ("const held = g2Due && (v.all_pass === true || (failures.length > 0 && !blocking.length));\n"
                 "    const judged = [];\n"
                 "    const unsound = held ? g2Unsound(v.g2, failures, judged) : '';",
                 "a failing round is held to its numbers and not investigated, or an accepted one is not held to them")):
            self.assertIn(line, src, broken)
        loop = src[src.index("async function verifyLoop("):]
        self.assertLess(loop.index("const unsound = held"), loop.index("note('Verify', 'pass',"), "the numbers are checked after the round is accepted")
        # the answer is read once, before anything is decided on it
        self.assertLess(loop.index("const contradicted = "), loop.index("const passedRound = "), "all_pass is corrected after the round was judged on it")

    def test_the_run_knows_the_sets_of_its_own_harness(self):
        """With InferPilot's harness a set has a fixed number of questions, and the run holds G2's numbers to it: the
        two lists are one, the script's being the source. A set whose size the script can take from elsewhere
        (longbench_v2, from a local copy) is not on the run's list: a part of it can be the whole of what was asked."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        script = (ROOT / "scripts" / "eval_accuracy.sh").read_text(encoding="utf-8")
        profile = script[script.index("dataset_profile() {"):script.index("\n}\n", script.index("dataset_profile() {"))]
        arms = re.findall(r"^ {8}(\w+)\)(.*?);;", profile, re.M | re.S)
        sizes = {name: re.findall(r"DS_TOTAL=([^\s;]+)", body) for name, body in arms}
        self.assertIn("longbench_v2", sizes, "the harness's sets were not read: %s" % sorted(sizes))
        theirs = {name: int(given[0]) for name, given in sizes.items() if len(given) == 1 and given[0].isdigit()}
        self.assertEqual(theirs.get("gsm8k"), 1319)
        self.assertNotIn("longbench_v2", theirs)
        ours = re.search(r"^const G2_TOTALS = \{(.*?)\};$", src, re.M).group(1)
        self.assertEqual({name: int(total) for name, total in re.findall(r"(\w+): (\d+)", ours)}, theirs,
                         "inferpilot.js and scripts/eval_accuracy.sh disagree on how many questions a set has")

    def test_the_documents_say_it(self):
        for path, said in (
                ("knowledge/validation_doctrine.md", "**G2 is accepted on its numbers.**"),
                ("knowledge/validation_doctrine.md", "can stand over a set that was cut short, over another commit's scores, or over a percentage"),
                ("knowledge/validation_doctrine.md", "So the verify engineer returns G2's numbers apart from its words (`g2`)"),
                ("knowledge/validation_doctrine.md", "The commit is the one the task branch is at, which the run follows through every package and "
                                                     "rollback, and not the baseline's"),
                ("knowledge/validation_doctrine.md", "The baseline of a feature or a performance change is the one Setup measured: on the task's base, "
                                                     "every set Setup measured, each with the score Setup returned"),
                ("knowledge/validation_doctrine.md", "each with the score Setup returned, which is the one the change is judged against"),
                ("knowledge/validation_doctrine.md", "A Setup that returns neither, or a record with an entry that is wrong, stops such a task before "
                                                     "the work"),
                ("knowledge/validation_doctrine.md", "G2, or an accuracy item of the acceptance matrix (`ACC-<n>`), never another gate of the run or "
                                                     "item of the matrix, whose failure says nothing of accuracy"),
                ("knowledge/validation_doctrine.md", "A report-only item listed so is the round's own report, whatever became of its run, and stops "
                                                     "nothing; gsm8k is never one"),
                ("roles/director.md", "Return the accuracy as well (`baseline_accuracy`: each set once, with its score as a fraction of 1, 0.901 "
                                      "and never 90.1, and the number of questions it has), measured now or restored"),
                ("roles/director.md", "It takes the record whole or not at all: one entry that is not that stops the task, and so does a "
                                      "baseline of InferPilot's harness without gsm8k, or with a part of a set"),
                # a task's own accuracy script gives each set's score, size and answers, or is not measured with
                ("templates/task_definition.md", "Its results give, for each set it measures, the score, how many questions the set has and how many "
                                                 "of them got an answer"),
                ("templates/task_definition.md", "A script whose results lack them is not measured with: nothing fills a count in from elsewhere, and "
                                                 "the baseline fails at Setup, which says what is missing, before any change is made"),
                ("roles/director.md", "Its results have to give each set's score, how many questions the set has and how many of them got an "
                                      "answer (`task_definition.md` §1.1). Where they do not, fill no count in from elsewhere: fail the "
                                      "baseline (`baseline_status: \"fail\"`), and say in `baseline` what the script's results lack"),
                ("roles/intake.md", "Its results have to give each set's score, size and number of answers (§1.1): tell the user so where the "
                                    "request brings one, in `assumptions`"),
                ("roles/verify_engineer.md", "With a task's own accuracy script they are the counts its results give (`task_definition.md` §1.1), "
                                             "never an estimate of yours"),
                ("roles/verify_engineer.md", "gsm8k is never such an item, and a round gives at least one set that is none"),
                ("README.md", "writes its results under `RESULT_ROOT` (for each set its score, the number of questions and how many of them got "
                              "an answer)"),
                ("README.zh-CN.md", "结果写到 `RESULT_ROOT` 下（每个数据集给出分数、题目总数和得到回答的题目数）"),
                ("roles/director.md", "InferPilot holds what a Verify round says of the baseline to it, set by set, and stops a feature or a perf "
                                      "task here whose baseline comes back without it or without `base_commit`"),
                ("roles/director.md", 'A feature or a perf task adds `"baseline_accuracy": [{"set": "gsm8k", "score": 0.901, "questions": 1319}]`, '
                                      "one entry for each set the baseline was measured on (step 4)"),
                ("roles/verify_engineer.md", "For a feature or a performance change the baseline's numbers are Setup's, as `RUN_DIR/baseline.json` has "
                                             "them: give every set it has, each with the score recorded there, and measure no baseline of your "
                                             "own in its place"),
                ("roles/verify_engineer.md", "InferPilot was given the same record, holds `base` to it, and judges the change against the score "
                                             "recorded there"),
                ("roles/verify_engineer.md", "A set that misses is run again on the change's side (at most twice more, `validation_doctrine.md`): "
                                             "`fix` is then the median of the change's runs, and the baseline stays Setup's"),
                ("roles/verify_engineer.md", "Where the harness ended without its report there is no count either: give the set by its name, and "
                                             "report the failure"),
                ("roles/verify_engineer.md", "It is never another gate of the run's (G3, the fix's own gates) nor another item of the matrix "
                                             "(`STB-`, `PRF-`, `REQ-`): a stability failure that does not block excuses no loss of accuracy"),
                ("roles/verify_engineer.md", "A report-only item that you list in `failures` as one that does not block is your own report, whatever "
                                             "became of its run (a miss, a question unanswered, no report): give what you have of it, and "
                                             "InferPilot holds it to nothing"),
                ("knowledge/validation_doctrine.md", "With InferPilot's harness gsm8k is among the sets, and every set has all its questions: a part of a "
                                                     "set is a smoke test"),
                ("knowledge/validation_doctrine.md", "And no set is further below its baseline than its budget, unless the round lists that set's gate "
                                                     "among its failures that do not block"),
                ("knowledge/validation_doctrine.md", "The budget is a point, or the one the user named for the set, which the round gives and the run "
                                                     "record repeats"),
                ("knowledge/validation_doctrine.md", "A round that gives no numbers has shown nothing, and the run stops there for a human"),
                ("knowledge/validation_doctrine.md", "A blocking failure stands whatever the round says of the whole: it is investigated, and the round "
                                                     "is not accepted"),
                ("knowledge/validation_doctrine.md", "Only a fix can be without a baseline (the base does not start on this configuration, and no commit "
                                                     "is known that served it)"),
                ("roles/verify_engineer.md", "Give G2's numbers apart from the words, in `g2` (*Return*): InferPilot accepts a round on those, and "
                                             "reads no score out of the sentence in `gates`"),
                ("roles/verify_engineer.md", '"sets": [{"set": "gsm8k", "fix": 0.895, "base": 0.901, "questions": 1319, "answered": 1319, '
                                             '"base_answered": 1319}]'),
                ("roles/verify_engineer.md", "`g2` gives G2 as numbers, whenever gsm8k was put to the change in this round"),
                ("roles/verify_engineer.md", "A round that ran no gsm8k has none (a fix to tests, documentation or CI files alone; an output "
                                             "comparison)"),
                ("roles/verify_engineer.md", "`fix` and `base` are its scores as fractions of 1 (0.895, never 89.5)"),
                ("roles/verify_engineer.md", "The change's scores are this round's, of this commit: an earlier round's, or another commit's, are not"),
                ("roles/verify_engineer.md", "`base_commit` the baseline's: for a feature or a performance change the task's base, on which Setup "
                                             "measured it; for a fix the base, or the last commit that served the configuration where the base "
                                             "cannot"),
                ("roles/verify_engineer.md", "With InferPilot's `accuracy.sh`, gsm8k is always among the sets, and each set has all its questions "
                                             "(gsm8k 1319, gpqa_diamond 198, simple_qa 4326): a run with `LIMIT` is a smoke test, not a result"),
                ("roles/verify_engineer.md", "A set where an arm left a question unanswered has no score: leave that arm's score out, give how many "
                                             "it answered, and report the failure"),
                ("roles/verify_engineer.md", "`budget` is how far below its baseline the task lets the set fall, as a fraction (0.02 for two points): "
                                             "give it only where the user named another budget than a point for that set (`goal`, the acceptance "
                                             "matrix), never one of your own"),
                ("roles/verify_engineer.md", "Only a fix can be without a baseline (its base does not start on this configuration, and the run knows "
                                             "no commit that served it): leave `base` and `base_answered` out of every set then, and say why in "
                                             "`no_baseline`: the score is then reported, not judged"),
                ("roles/verify_engineer.md", "A baseline that ran and left questions unanswered is not that case"),
                ("roles/verify_engineer.md", "no set further below its baseline than its budget unless that set's gate is among `failures` as one "
                                             "that does not block"),
                ("roles/verify_engineer.md", "A blocking failure stands whatever `all_pass` says: such a round is not accepted, and the failure is "
                                             "investigated"),
                ("roles/verify_engineer.md", "A round that passes in words and gives no sound numbers is not accepted: the run stops there for a "
                                             "human")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)


def documents():
    """What a role, a user or a run reads: the roles, the knowledge, the templates, the READMEs and the other
    documents, the orchestration and the scripts. Not the tests, which name what they test for."""
    paths = [p for pattern in ("roles/*.md", "knowledge/**/*.md", "knowledge/**/*.yaml", "templates/**/*.md", "docs/*.md",
                               "*.md", "inferpilot.js", "scripts/*.sh", "scripts/*.py", "templates/harness/*.sh", "runtime/*.mjs")
             for p in sorted(ROOT.glob(pattern))]
    return [str(p.relative_to(ROOT)) for p in paths if p.is_file()]


class StressGateTest(unittest.TestCase):
    """G3, the workload stress test, runs only when the task sets `stress`, one field inferpilot.js takes and
    hands to every role. It is one test: the task's performance client, on long prompts, run back to back for
    more than 48 hours (scripts/stability.sh), once in a run, judged between its first hours and its last; its
    failure gets its baseline control in the same round, is the baseline's only at a comparable time, and is
    never reported as a pass (knowledge/validation_doctrine.md). Long context and stability were two gates, G3
    and G4, each with a field of its own: there is no long-context test beside the load now, and no G4. Their
    fields went with them, and nothing reads one. The user sets `stress`, or the Intake reads it from a request
    for a stress test or for a long-context test. The roles, the templates and both READMEs say the same."""

    FLAG = "stress"
    RETIRED = ("long_context", "stability", "long_context_script")
    # What a paragraph that still names G4 says of it: that it was a gate, and is none.
    GONE = re.compile(r"were (?:two gates(?:\*\*)?, )?G3 and G4|and no G4|there is no G4|the earlier G4|a row for G4|"
                      r"原来是两个门禁（G3 和 G4）")

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_task_definition_takes_the_one_field_off_by_default(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        keys = re.search(r"const TASK_KEYS = \[(.*?)\];", src, re.S).group(1)
        intake = re.search(r"const TASK_DEF = S\(\{(.*?)\n\}\);", src, re.S).group(1)
        fields = (ROOT / "templates" / "task_definition.md").read_text(encoding="utf-8")
        row = [line for line in fields.splitlines() if line.startswith("| `%s` |" % self.FLAG)]
        self.assertEqual(len(row), 1, "templates/task_definition.md has no row for the field")
        self.assertIn("off by default", row[0])
        self.assertRegex(row[0], r"\| optional \| optional \| optional \| optional \| \|$",
                         "the gate is any task's that changes code to ask for, a ci task's too")
        self.assertIn("'%s'" % self.FLAG, keys, "inferpilot.js does not take %s" % self.FLAG)
        self.assertIn("\n  %s: { enum: [true, false, 'true', 'false', ''] }," % self.FLAG, intake,
                      "the intake's %s is not true or false: another word would be read as off" % self.FLAG)
        self.assertIn("\nconst STRESS = stressWord(A.%s) === true;" % self.FLAG, src, "%s is not off unless the task sets it" % self.FLAG)
        self.assertIn("\n  %s: STRESS,\n" % self.FLAG, src, "%s does not reach the roles" % self.FLAG)
        # One reading of the field, for the check of the definition, for the questions that follow from the gate
        # and for the gate: a word the check let through and the gate read another way (" true " as off, a list
        # that reads "true" as on) would leave G3 out in silence, or run its two days on no word of the user's.
        self.assertIn("\nconst stressWord = modelWord;\n", src, "the gate's field is not read as a word of the user's is")
        self.assertIn("  const stress = stressWord(a.stress);\n", src, "the check of the definition reads the field another way")
        self.assertEqual(len(re.findall(r"\b[Aa]\.stress\b", src)), 5,
                         "the field is read somewhere else than by stressWord and the check for a value that is no word")
        self.assertNotRegex(src, r"\bon\(\s*[Aa]\.stress\b", "the gate is turned on by another reading than the check's")
        # The Intake's schema takes the word as true or false and in no other form. The caller's word reaches it as
        # the word itself, however it was written: an answer that copied " true " would fail the schema as a whole,
        # and the reading of the request would be lost with it. A value that is no such word is not handed to it.
        for line, broken in (
                ("  const worded = (def) => {\n    if (stressWord(def.stress) !== null) def.stress = stressWord(def.stress);\n"
                 "    return def;\n  };\n  worded(given);\n  worded(answers);\n",
                 "the caller's word on the gate is handed on as it was written, which the Intake's schema refuses when copied"),
                ("  const toIntake = (def) => Object.fromEntries(Object.entries(def).filter(([k, v]) => k !== 'stress' || "
                 "stressWord(v) !== null));\n", "a value that is no word on the gate is given to the Intake to copy"),
                ("{ request, given: toIntake(given), answers: toIntake(answers), inferpilot_dir: INFERPILOT },\n",
                 "the Intake is given the caller's fields with a stress its schema refuses"),
                ("const read = worded(res && res.task_def ? pick(res.task_def, TASK_KEYS.filter((k) => k !== 'text_model')) : {});",
                 "the Intake's own word on the gate is recorded as it was written")):
            self.assertIn(line, src, broken)
        self.assertIn("args.%s" % self.FLAG, src, "inferpilot.js's whenToUse does not name %s" % self.FLAG)
        for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
            self.assertIn(self.FLAG, table_names(text), "%s has no row for %s" % (name, self.FLAG))

    def test_the_fields_of_the_two_gates_are_gone_and_nothing_reads_one(self):
        """One field turns the one test on. The fields of the gates before G3, and the script of the long-context
        test, are no part of the task definition, and nothing looks for one: a definition that still sets one is
        read without it, as with any name that is no field. No document of InferPilot's names one either."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        keys = re.search(r"const TASK_KEYS = \[(.*?)\];", src, re.S).group(1)
        intake = re.search(r"const TASK_DEF = S\(\{(.*?)\n\}\);", src, re.S).group(1)
        context = re.search(r"\nconst C = \{(.*?)\n\};", src, re.S).group(1)
        for old in self.RETIRED:
            self.assertNotIn("'%s'" % old, keys, "%s is still a field of the task definition" % old)
            self.assertNotRegex(intake, r"\n  %s:" % old, "the intake can still return %s" % old)
            self.assertNotRegex(context, r"\n  %s:" % old, "%s still reaches the roles" % old)
            for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
                self.assertNotIn(old, table_names(text), "%s still has a row for %s" % (name, old))
        # nothing in the script looks for one: no field, no answer, no question and no sentence of the run's
        self.assertNotRegex(src, r"long_context|RETIRED|retired", "inferpilot.js still looks for a field of the gates before G3")
        self.assertNotRegex(src, r"\bstability\s*:|\.stability\b|['\"]stability['\"]", "inferpilot.js still reads stability")
        # the check of a definition and the start without the Intake are the ones every definition has
        self.assertIn("\nfunction missingFields(a) {\n", src, "the check of a definition is given something beside the definition")
        self.assertIn("  const whole = { ...answers, ...given };\n"
                      "  if (!request && missingFields(whole).length === 0) return { args: { ...raw, ...whole }, "
                      "provenance: sourced({}, whole, given, answers) };\n", src, "a definition that is complete does not start as it is")
        # no document names one: not the roles, the knowledge, the templates, the READMEs or the scripts. A feature
        # skill's record has keys of its own by those names (expects: long_context, stability), which are no fields
        named = re.compile(r"long_context_script|`long_context`|`stability`|\b(?:long_context|stability)\s*[:=]\s*(?:true|false)\b")
        skill = re.compile(r"long_context_script|\b(?:long_context|stability)\s*[:=]\s*(?:true|false)\b")
        checked = documents()
        self.assertGreater(len(checked), 60, "the documents were not found")
        for path in checked:
            self.assertNotRegex((ROOT / path).read_text(encoding="utf-8"), skill if path.startswith("knowledge/feature_skills/") else named,
                                "%s still names a field of the gates before G3" % path)
        for path, said in (
                ("knowledge/validation_doctrine.md", "The fields of the two gates are gone with them, and so is the script of the long-context "
                                                     "test: a definition that still sets one is read without it, and `stress` alone turns "
                                                     "the test on"),
                ("templates/task_definition.md", "the fields of the two gates are gone, with the script of the long-context test: a definition "
                                                 "that still sets one is read without it, and `stress` alone turns the test on")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_stress_is_the_users_to_set_or_the_intakes_to_read_from_a_request(self):
        """The user sets the field, or the Intake reads it from the words of the request: a stress test, a
        long-context test, a stability or soak run all ask for the one test. The caller's own word wins, the
        Intake's without a request is not taken, and what the Intake assumed is in the log before the run starts."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for line, broken in (
                # fields win over answers, answers over what the Intake read; and the Intake reads the gate from a request
                ("  if (!request) delete read.stress;\n  const merged = { ...read, ...answers, ...given };\n",
                 "without a request to read, the Intake's word turns the gate on, or the caller's word no longer wins over the Intake's"),
                # nor does the Intake ask against the caller's word: its question, put again by every rerun, would never be settled
                ("  const put = asked.filter((q) => !(stressWord({ ...answers, ...given }.stress) !== null && q && q.field === 'stress'));\n",
                 "the Intake's question on the gate is put against the caller's word, and the rerun asks again for good"),
                ("  const questions = [...put, ...missingFields(merged).filter((q) => !put.some((a) => a.field === q.field))];\n",
                 "the questions the run returns are not the ones left after the caller's word"),
                # nor is the gate a scan's to turn on: a field offered with a task reaches the run it starts as the caller's own
                ("    const unasked = (args) => Object.fromEntries(Object.entries(args).filter(([k]) => k !== 'stress'));\n",
                 "a task a scan offers carries a stress its dispatcher set, which the run it starts takes for the user's word"),
                ("        args: { inferpilot_dir: INFERPILOT, ...unasked(offered(t.task_def)) } }));\n",
                 "the tasks a scan offers are not passed through it"),
                # a load of more than two days is in the log, with the words it was read from, before it starts
                ("  const assumptions = [...new Set(((res && res.assumptions) || []).map((a) => String(a == null ? '' : a).trim())"
                 ".filter(Boolean))];\n  assumptions.forEach((a) => log(`[inferpilot] the Intake assumes: ${a}`));\n",
                 "what the Intake assumed is not in the log before the run starts, or a line is there twice")):
            self.assertIn(line, src, broken)
        use = re.search(r"\n  whenToUse: '(.*)',\n", src).group(1)
        self.assertIn("a request that asks for a stress test or for a long-context test asks for it, and the Intake sets it from those "
                      "words", use, "whenToUse does not say where the field comes from")
        for path, said in (
                ("roles/intake.md", "a stress test (压测, workload 压测), a long-context test (长上下文测试), a stability or soak run"),
                ("roles/intake.md", "They are one test, the task's client on long prompts kept up for more than 48 hours against one server, "
                                    "and the one field turns it on"),
                ("roles/intake.md", "Where you read it from the request, say in `assumptions` which words you read it from: the run says "
                                    "your assumptions in its log before anything starts"),
                ("roles/intake.md", "A `stress` the caller gave, as a field or as an answer, is the definition's: leave it as it is, and ask "
                                    "nothing about it"),
                ("roles/intake.md", "Without a request there is nothing to read it from: leave it out, since what you return of it then is "
                                    "not taken"),
                ("roles/intake.md", "G3 runs that client and no other test: where the request names a script of its own for such a test, "
                                    "say in `assumptions` that no gate runs it"),
                ("knowledge/validation_doctrine.md", "The user sets it, or the intake does when the user's request asks for the gate, in "
                                                     "whatever words: a stress test, a long-context test, a stability or soak run are this "
                                                     "one test"),
                ("templates/task_definition.md", "from a request in plain words, the intake sets it: a request for a stress test or for a "
                                                 "long-context test asks for this gate"),
                ("templates/task_definition.md", "the intake's `assumptions` in its result and report, and says the assumptions in its log "
                                                 "before anything starts"),
                ("roles/director.md", "List the intake's `assumptions` (defaults it chose, values it inferred: with `stress` read from the "
                                      "request, the words it was read from) so a human can check them"),
                ("roles/dispatcher.md", "Never set `stress`: G3's load of more than two days starts on the user's word, and what a scan sets "
                                        "of it is not offered with the task"),
                ("README.md", "The field is the user's to set, or the Intake's to read from a request: a stress test, a long-context test, "
                              "a stability or soak run all ask for it"),
                ("README.zh-CN.md", "这个字段可以由用户直接给出，也可以由 Intake 从 request 里理解出来：压测、长上下文测试、稳定性或 soak 测试，"
                                    "要的都是它")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_run_with_stress_on_says_so_before_anything_starts_and_whose_word_turned_it_on(self):
        """G3 holds the machine for more than two days. A run that has it on says so in its log before anything
        starts, by itself and not through the Intake's assumptions, with whose word turned it on: the field set in
        the call, an answer, or the Intake's reading of a request, which it calls a model's reading and says how to
        run without. The result records the word (provenance.stress, the run's own and not the Intake's), and the
        report is given it. The documents a user and the roles read say the same."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for line, broken in (
                # whose word it is follows the order the definition is put together in: the field, an answer, the Intake's reading
                ("const stressFrom = (def, given, answers) => (!('stress' in def) ? '' : 'stress' in given ? 'given' : 'stress' in answers "
                 "? 'user' : 'inferred');\n",
                 "whose word the definition's stress is is read in another order than the definition takes its fields in"),
                # the run's word stands in the place of the Intake's, and the rest of the Intake's account is kept
                ("const sourced = (provenance, def, given, answers) => {\n"
                 "  const from = stressFrom(def, given, answers);\n"
                 "  const others = Object.fromEntries(Object.entries(provenance || {}).filter(([k]) => k !== 'stress'));\n"
                 "  return from ? { ...others, stress: from } : others;\n"
                 "};\n", "the Intake's account of where stress came from is taken, or the rest of its account is lost"),
                ("  const provenance = sourced(res && res.provenance, merged, given, answers);\n",
                 "a run the Intake defined records the Intake's word on where stress came from"),
                ("  if (!request && missingFields(whole).length === 0) return { args: { ...raw, ...whole }, provenance: sourced({}, whole, "
                 "given, answers) };\n", "a run that starts without the Intake records nothing of whose word its stress is"),
                # what the run says of each word; the Intake's reading is said as a model's
                ("const STRESS_SAID = {\n"
                 "  given: 'set in the call',\n"
                 "  user: 'set by an answer',\n"
                 "  inferred: \"read by the Intake from the request, a model's reading and not the user's word\",\n"
                 "};\n", "the line does not say whose word it is, or takes the Intake's reading for the user's"),
                # only in a run that has a Verify to run G3 in: a scan says nothing of a stress it was given
                ("const STRESS_FROM = STRESS && (ROUTES[MODE] || []).includes('Verify') ? START.provenance.stress : '';\n",
                 "the word is not the one the run's record has, or a run without a Verify says that Verify runs G3"),
                ("if (STRESS_FROM) {\n"
                 "  log(`[inferpilot] stress is on, ${STRESS_SAID[STRESS_FROM]}: Verify runs G3, the workload stress test, the client kept "
                 "up for more `\n"
                 "    + `than 48 hours against one server${STRESS_FROM === 'inferred' ? '. stress=false, in the call or as an answer, "
                 "runs the task without it' : ''}`);\n"
                 "}\n", "a run with stress on does not say so, or does not say how a task runs without a gate a model read"),
                ("        ...(STRESS_FROM ? { stress_from: STRESS_FROM } : {}),\n", "the report is not given whose word turned the gate on")):
            self.assertIn(line, src, broken)
        # before anything starts: after the route, which names Verify, and before the mode's runner
        said = src.index("if (STRESS_FROM) {\n  log(`[inferpilot] stress is on, ")
        self.assertLess(src.index("if (ROUTES[MODE]) logRoute(ROUTES[MODE]);\n"), said, "the line comes before the route it speaks of")
        self.assertLess(said, src.index("  return await RUNNERS[MODE]();\n"), "the line comes after the run has started")
        # the report's call is the one that is given the word: the context every role is given has none of it
        self.assertEqual(src.count("stress_from"), 1, "another call than the report's is given the word, or none is")
        self.assertLess(src.index("    const rep = await call('director', 'report',\n"), src.index("{ stress_from: STRESS_FROM }"))
        self.assertLess(src.index("{ stress_from: STRESS_FROM }"), src.index("      MODE === 'scan' ? SCAN_REPORT : REPORT);\n"))
        context = re.search(r"\nconst C = \{(.*?)\n\};", src, re.S).group(1)
        self.assertNotIn("stress_from", context, "every role is given whose word turned the gate on, where the report alone says it")
        for path, said in (
                ("knowledge/validation_doctrine.md", "Whichever it is, the run says in its log before anything starts that the gate is on "
                                                     "and whose word turned it on, the field set in the call, an answer or the intake's "
                                                     "reading of the request, and its result and its report record that word"),
                ("knowledge/validation_doctrine.md", "The run says it itself, and takes nobody's account of it: two days that a model read "
                                                     "out of a request are seen as that while nothing has started, and `stress=false` then "
                                                     "runs the task without them"),
                ("templates/task_definition.md", "A run with the gate on says so in its log before anything starts, with whose word turned it "
                                                 "on: the field set in the call, an answer, or the intake's reading of the request"),
                ("templates/task_definition.md", "That reading is a model's and not yours: `stress=false`, in the call or as an answer, runs "
                                                 "the task without the gate"),
                ("templates/task_definition.md", "The result records the word (`provenance.stress`: `given`, `user` or `inferred`, which the "
                                                 "run sets itself, whatever the intake's account says), and the report says it with G3's "
                                                 "verdict"),
                ("roles/director.md", "Say with it whose word turned the gate on (`stress_from`, among your inputs whenever `stress` is "
                                      "on), whether the run got as far as G3 or not: `given`, the field set in the call; `user`, an answer "
                                      "to a question of the run's; `inferred`, the intake's reading of the request"),
                ("roles/director.md", "The last is a model's reading and not the user's word: say so in those words, so that whoever reads "
                                      "the report knows whether the user or a model's reading asked for a load of more than two days"),
                ("roles/intake.md", "Where `stress` came from it says itself, whatever you write for it: with the gate on, its log says "
                                    "before anything starts whose word turned it on, and of a `stress` you read from the request, that it "
                                    "is your reading and not the user's word"),
                ("README.md", "A run with it on says so in its log before anything starts, with whose word turned it on: the field set in "
                              "the call, an answer, or the Intake's reading of the request, which is a model's reading and not yours "
                              "(`stress=false` runs the task without it). Its result records that word (`provenance.stress`), and its "
                              "report says it"),
                ("README.zh-CN.md", "开启时，运行会在一切开始之前在日志里写明它已开启、是谁开启的：调用时给的字段、对提问的回答，还是 Intake 对 "
                                    "request 的理解；最后一种是模型的理解，不是你说的话（给 `stress=false` 就不跑它）。结果里记有是谁开启的"
                                    "（`provenance.stress`），报告里也会写明")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        # the report has a place for it: the row of the gate
        row = [line for line in (ROOT / "templates" / "validation_report.md").read_text(encoding="utf-8").splitlines()
               if line.startswith("| G3 |")]
        self.assertEqual(row, ["| G3 | with `stress` on: the load the client kept up, and whose word turned the gate on (the field set in "
                               "the call, an answer, or the intake's reading of the request, which is a model's reading); else `not run: "
                               "not asked` | | | | |"], "the validation report's row for G3 has no place for whose word turned it on")
        # the three words are the ones a provenance has, as the Intake is told them
        self.assertIn("`provenance` says where each field came from: `given` (set in the call), `user` (an answer), `inferred` (the request "
                      "or a check), `default`", self.flat("roles/intake.md"))

    def test_g3_is_one_test_and_runs_no_long_context_test_beside_its_load(self):
        """Long context is the load's own: the client's prompts. No role is given a long-context test to run, the
        task definition has no script for one, and InferPilot has no template for one."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertNotIn("long_context", src, "the run still knows a long-context test")
        self.assertFalse((ROOT / "templates" / "harness" / "long_context.sh").exists(), "a template nobody asked for")
        doctrine = self.flat("knowledge/validation_doctrine.md")
        for said in ("G3 is one test, where there were two gates",
                     "They are one test now, the workload stress test: long prompts kept up for more than 48 hours, which one field turns on",
                     "There is no long-context test beside it, and no G4",
                     "The load is long prompts at high concurrency, on which the feature engages",
                     "The long context is the workload's own, and no test beside it: the result gives the prompt and answer lengths the "
                     "client ran",
                     "the report says that G3 showed the server's stability, not the feature's long-context path",
                     # the load should engage the feature, and sizing it is the task's: no role makes it so
                     "The sizing is the task's, in the workload its client runs: the spec says whether the feature engages on it, no role "
                     "changes the client's prompts to make it so, and a run on which it did not engage is reported as the server's "
                     "stability alone",
                     # what G3 does not show: it judges no outputs, and the doctrine no longer says that it does
                     "G3 keeps the feature path under load, where the task's prompts are long enough to engage it, and shows that the "
                     "server holds: it judges no outputs",
                     "Where a task has neither, nothing has checked those outputs, whatever G2 and G3 show"):
            self.assertIn(said, doctrine)
        gate = [line for line in (ROOT / "knowledge" / "validation_doctrine.md").read_text(encoding="utf-8").splitlines()
                if line.startswith("| G3 ")]
        self.assertEqual(len(gate), 1)
        self.assertTrue(gate[0].startswith("| G3 workload stress | no crash, hang or out-of-memory under sustained load on long prompts; "
                                           "throughput and memory hold |"), gate[0][:140])
        verify = self.flat("roles/verify_engineer.md")
        for said in ("G3 is one long-context stress run, not repeated and not taken to other concurrencies",
                     "The long context is the load's own: the client's prompts are the task's, as its concurrency is",
                     "Never lengthen them, never run another client in its place, and never add a long-context test of your own beside it",
                     "`gates` gives the load with G3's result, the prompt and answer lengths the client ran and its concurrency",
                     "G3 then showed the server's stability, not the feature's long-context path",
                     'a task that did not ask for it has `"G3": "not run: not asked"` in `gates`',
                     "G3 is in `gates` with the commit it ran on and the load it kept up"):
            self.assertIn(said, verify)
        self.assertNotIn('"G4"', verify, "the verify engineer still reports a gate G4")
        self.assertIn("against one server that is not restarted, on the task's workload as it is", verify)
        self.assertNotIn("sized so the feature engages", verify, "the verify engineer is told to size a load that is the task's")
        for path in documents():
            self.assertNotIn("long_context_script", self.flat(path), "%s still has a long-context test for a role to run" % path)
        for path, said in (
                ("roles/director.md", "G3's row names the workload it keeps up, the task's at its highest concurrency, with the prompt and "
                                      "answer lengths the client runs"),
                ("roles/director.md", "It is one test: the row names no long-context test beside it"),
                ("roles/director.md", "give its verdict with the commit it ran on and the load it kept up, the prompt and answer lengths and "
                                      "the concurrency"),
                ("roles/intake.md", "They are one test, the task's client on long prompts kept up for more than 48 hours against one server"),
                ("roles/intake.md", "G3 runs that client and no other test"),
                ("templates/task_definition.md", "It is one test, a long-context stress test: the `client_script` run back to back for more than "
                                                 "48 hours against one server"),
                ("templates/task_definition.md", "the long context is the workload's own, and the result gives the lengths the client ran"),
                ("templates/task_definition.md", "There is no long-context test beside it and no G4"),
                ("knowledge/acceptance.md", "G3 keeps long prompts under load and judges no outputs"),
                ("knowledge/reward_hacks.md", "G3 keeps that path under load and judges no outputs"),
                ("README.md", "`stress` runs G3, a long-context stress test, the `client_script` on long prompts run back to back for more than "
                              "48 hours against one server"),
                ("README.zh-CN.md", "`stress` 运行 G3，即长上下文的压测：对同一个 server 把长 prompt 的 `client_script` 一遍接一遍地连续运行 48 小时以上")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        spec = (ROOT / "templates" / "feature_spec.md").read_text(encoding="utf-8")
        row = [line for line in spec.splitlines() if line.startswith("| G3 ")]
        self.assertEqual(len(row), 1, "the acceptance criteria of a feature have one row for G3")
        self.assertIn("on long prompts: the prompt and answer lengths it runs", row[0])
        # Whether the feature engages on the task's load is what the row says of its coverage, not a threshold: a
        # run on a client that does not engage it passes, and is reported as the server's stability alone.
        gate, suite, threshold = [cell.strip() for cell in row[0].strip().strip("|").split("|")]
        self.assertNotRegex(threshold, r"engage", "a G3 whose load does not engage the feature would fail, where the rule reports it")
        self.assertIn("<whether the feature engages on that load: where it does not, G3 shows the server's stability, not the feature's "
                      "long-context path>", suite)
        self.assertTrue(threshold.startswith("no crash, hang, out-of-memory or failed request;"), threshold[:80])

    def test_what_judges_outputs_on_long_prompts_is_an_accuracy_set_and_no_test_of_g3s(self):
        """G3 judges no outputs, and no role adds a long-context test of its own to it. That rule is G3's: the
        long-context retrieval the composability gates ask of a KV-cache or attention dtype judges outputs, so it
        is an accuracy measurement, on the set the task names or by the task's own script, and where a task names
        none the round says that no long prompt checked the dtype. The matrix and the role say the same."""
        row = [line for line in (ROOT / "knowledge" / "composability.md").read_text(encoding="utf-8").splitlines()
               if line.startswith("| FP8 / MXFP4 KV cache or attention |")]
        self.assertEqual(len(row), 1, "the matrix has one row for the dtypes of the KV cache and of attention")
        for said in ("a stated accuracy bound plus long-context retrieval (needle-in-a-haystack) per dtype.",
                     "The retrieval test judges outputs, so it is an accuracy measurement and runs as one (G2): on the long-context set "
                     "the user's request or `goal` names, or by the task's own test, its `accuracy_script` (`acceptance.md` §1.1)",
                     "It is no part of G3, the workload stress test, which judges no outputs, and no role adds one the task did not "
                     "name: `gates` then says that no long prompt checked the dtype"):
            self.assertIn(said, row[0], "the matrix asks a retrieval test of the dtype that no gate may run")
        verify = self.flat("roles/verify_engineer.md")
        for said in (
                # where the role is told to run the composability gates, it is told what this one is
                "composability gates for every dimension the task touches (acceptance length for speculative decoding, accuracy "
                "bounds per KV dtype, PD transfer checks). The long-context retrieval of a KV-cache or attention dtype is an "
                "accuracy set, one of the other data sets below, and no test of G3's",
                # the rule against a long-context test of the role's own is G3's, and says where such a test runs
                "never add a long-context test of your own beside it: long context and stability were two gates, G3 and G4, and are "
                "this one test. It judges no outputs. What does, on long prompts, is an accuracy measurement the task names, and "
                "runs as one, with the other data sets (below): the long-context set of `goal`, and the retrieval test "
                "`composability.md` §2 asks of a KV-cache or attention dtype",
                "A long-context set is one of them, and what judges outputs on long prompts: `longbench_v2` through `accuracy.sh`, "
                "or the task's own through its `accuracy_script`, on the server context and the `MAX_TOKENS` the task set for its "
                "longest prompt (`acceptance.md` §1.1)",
                "For a task that touches a KV-cache or attention dtype it is that dimension's long-context retrieval "
                "(`composability.md` §2)",
                "Never add one on your own reading of the change: where such a task names none, say in `gates`, after G2's result, "
                "that no long prompt checked the dtype (`\"G2\": \"pass 0.895 vs 0.901 (1319 q); no long prompt checked the FP8 KV "
                "cache\"`)"):
            self.assertIn(said, verify, "the verify engineer is asked for a retrieval test it is told never to run")
        # the role reads the matrix it is held to, and the two agree with what an accuracy set is run on
        self.assertIn("`knowledge/composability.md` §2", verify)
        acceptance = self.flat("knowledge/acceptance.md")
        self.assertIn("long context (a long-context set that the user's request or `goal` names: `longbench_v2` through "
                      "`eval_accuracy.sh`, or the task's own through its `accuracy_script`; G3 keeps long prompts under load and "
                      "judges no outputs)", acceptance)

    def test_a_long_context_set_is_given_room_for_its_prompts(self):
        """eval_accuracy.sh keeps 2048 tokens of the server's context for a question, the room of a short one, and a
        prompt that does not fit beside MAX_TOKENS is rejected, which leaves its set without a score. So a task
        that names a long-context set gives the server's context and MAX_TOKENS for the longest prompt, and
        measures the part of a set that fits (longbench_v2, from a local copy). The numbers are the script's."""
        acceptance = self.flat("knowledge/acceptance.md")
        for said in ("**A long-context set needs room for its prompts.** sglang rejects a request whose prompt and `MAX_TOKENS` "
                     "together exceed the server's context, and a set with a question left unanswered has no score",
                     "Left to itself, `eval_accuracy.sh` lowers `MAX_TOKENS` only until 2048 tokens of the context remain, the room "
                     "of a short question: with its default of 32768 tokens an answer, a server whose context is 32768 tokens takes "
                     "no prompt above 2048",
                     "So the task sets both before anything runs, the same for every arm: the context of the accuracy server "
                     "(`CONTEXT_LENGTH` in `harness` on the template server, what the task's `server_script` sets otherwise), no "
                     "more than the model and the feature support, and `MAX_TOKENS` (in `harness`; an `accuracy_script` of the "
                     "task's sets its own), what an answer needs with its reasoning",
                     "The first less the second is the longest prompt the set may hold, counted in the model's tokens",
                     "Where the set holds longer ones, the task names the part to measure: `longbench_v2` has 503 questions on "
                     "contexts of 8 thousand to 2 million words, which evalscope sends whole, so a model with a shorter context is "
                     "measured on a local copy of the questions that fit (`LONGBENCH_LOCAL_PATH`, a directory whose "
                     "`default_test.jsonl` holds them and gives the script their number), and the score is reported with that "
                     "number"):
            self.assertIn(said, acceptance, "the acceptance rules name a long-context set and not the room it needs")
        self.assertIn("That is the room of a short question, 2048 tokens: a task that names a long-context set gives `CONTEXT_LENGTH` "
                      "and `MAX_TOKENS` for the longest prompt of the set (`../knowledge/acceptance.md` §1.1)",
                      self.flat("templates/task_definition.md"))
        # what the rule says of the script is what the script does
        script = (ROOT / "scripts" / "eval_accuracy.sh").read_text(encoding="utf-8")
        for line, about in (
                ("MAX_TOKENS=${MAX_TOKENS:-32768}\n", "the default answer length"),
                ("QUESTION_ROOM=2048\n", "the room the script keeps for a question"),
                ('if [ -n "${CONTEXT}" ] && [ "${MAX_TOKENS}" -gt $((CONTEXT - QUESTION_ROOM)) ]; then\n',
                 "when the script lowers the answer length"),
                ("    MAX_TOKENS=$((CONTEXT - QUESTION_ROOM))\n", "what the script lowers the answer length to"),
                ("        longbench_v2) DS_TOTAL=503\n", "the size of the set"),
                ('                          DS_TOTAL=$(grep -c . "${LONGBENCH_LOCAL_PATH}/default_test.jsonl" 2>/dev/null || echo 0)\n',
                 "the size of a local copy")):
            self.assertIn(line, script, "eval_accuracy.sh has changed %s: knowledge/acceptance.md §1.1 describes it" % about)
        # and both settings are ones the task's `harness` can give
        for template, name in (("server.sh", "CONTEXT_LENGTH"), ("accuracy.sh", "MAX_TOKENS")):
            lines = (ROOT / "templates" / "harness" / template).read_text(encoding="utf-8").splitlines()
            self.assertTrue(any(line.startswith('%s="${%s' % (name, name)) for line in lines),
                            "templates/harness/%s has no parameter %s for a task to set" % (template, name))

    def test_a_baseline_kept_for_a_local_copy_is_kept_for_its_questions(self):
        """The part of a long-context set that fits a context is a local copy, which can be written again at the
        same path for another context, with as many questions. The baseline cache holds the copy's questions by
        content (tests/test_scripts.py, BaselineCacheTest), reads the file the harness reads, and the documents
        that tell a task to measure a copy say so."""
        cache = (ROOT / "scripts" / "baseline_cache.py").read_text(encoding="utf-8")
        for line, broken in (
                ('LOCAL_COPY_SET, LOCAL_COPY_ENV, LOCAL_COPY_FILE = "longbench_v2", "LONGBENCH_LOCAL_PATH", "default_test.jsonl"\n',
                 "the cache looks for the questions of a local copy elsewhere than the harness reads them"),
                ("    copy = local_copy(sets, env)\n    if copy is not None:\n        key[\"local_copy\"] = copy\n    return key\n",
                 "the questions of a local copy are not in the fingerprint, or are in every fingerprint"),
                ('    if key.get("local_copy") == "":\n', "a copy whose questions cannot be read vouches for a baseline")):
            self.assertIn(line, cache, broken)
        self.assertIn('"JUDGE_MODEL", "JUDGE_URL", "LONGBENCH_LOCAL_PATH")', cache, "the path of the copy is no longer in the fingerprint")
        # the file is the one scripts/eval_accuracy.sh counts and gives to evalscope
        self.assertIn('"${LONGBENCH_LOCAL_PATH}/default_test.jsonl"', (ROOT / "scripts" / "eval_accuracy.sh").read_text(encoding="utf-8"))
        for path, said in (
                ("knowledge/acceptance.md", "A baseline kept for reuse is kept for those questions, by their content and not by the path "
                                            "alone (`scripts/baseline_cache.py`): a copy written again at the same path, for another "
                                            "context, is another set, with as many questions or not, and its baseline is measured again"),
                ("roles/director.md", "A local copy of `longbench_v2` is fingerprinted by its questions, which the script finds by "
                                      "`LONGBENCH_LOCAL_PATH`: give `lookup` and `store` the variable as the accuracy runs have it"),
                ("README.md", "the settings it reads and the evalscope version (and the questions of a local copy of `longbench_v2`, by "
                              "content)"),
                ("README.zh-CN.md", "它读取的设置和 evalscope 版本（以及 `longbench_v2` 本地副本里题目的内容）"),
                ("scripts/baseline_cache.py", "the questions of a local copy of longbench_v2 where the baseline measures one (the contents "
                                              "of LONGBENCH_LOCAL_PATH/default_test.jsonl: a copy written again at the same path is "
                                              "another set, whatever its size)")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_design_approved_for_the_gates_before_g3_is_not_implemented_against(self):
        """A run that resumes an approved design (resume_from) verifies what was approved. Criteria written for
        G3 as the task's long-context test, or for a G4, are ones Verify no longer runs: the architect names
        them, and the run stops at Design for a human to bring them to the gates as they are."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        design = re.search(r"\nconst DESIGN = S\(\{(.*?)\n\}, \[", src, re.S).group(1)
        self.assertIn("\n  legacy_gates: strs,\n", design, "the architect has nowhere to name the rows")
        resumed = re.search(r"\n  if \(RESUME === 'implement'\) \{\n(.*?)\n  \}\n\n  enter\('Spec'\);", src, re.S)
        self.assertIsNotNone(resumed)
        for line, broken in (
                ("const legacy = ((approved && approved.legacy_gates) || []).map((g) => String(g || '').trim()).filter(Boolean);\n"
                 "    if (legacy.length) {\n", "the rows the architect names are not looked at"),
                # the stop says what a human does first: a note keeps 600 characters, and the rows of a spec are long
                ("note('Design', 'fail', 'the approved design has criteria for gates the run no longer has: long context and stability "
                 "are one test '\n        + 'now, G3, the workload stress test, which stress turns on, and there is no G4. Bring the "
                 "criteria of the spec and the test '\n        + `plan of the design to the gates as they are, approve them again, and "
                 "resume. The spec: ${C.spec_path}; the design: `\n", "the stop does not say what a human does with the criteria, or says "
                                                                        "it after rows that a note cuts"),
                ("        + `${C.design_path}. The rows (legacy_gates has them whole): ${legacy.join('; ')}`);\n",
                 "the stop does not name the rows it stops for"),
                # and the rows are whole in the result and for the report
                ("      C.legacy_gates = R.legacy_gates = legacy;\n", "the rows are cut with the note, in the result or for the report"),
                ("${legacy.join('; ')}`);\n      return finish('blocked', 'Design');\n    }\n"
                 "    if (!approved || approved.gate_ok !== true",
                 "the run goes on to implement against criteria it does not verify, or the stop comes after the gate of the design")):
            self.assertIn(line, resumed.group(1), broken)
        self.assertLess(resumed.group(1).index("if (legacy.length) {"), resumed.group(1).index("return deliver("),
                        "the packages are delivered before the criteria are looked at")
        for path, said in (
                ("roles/architect.md", "What was approved is also what the run verifies"),
                ("roles/director.md", "With `legacy_gates` (a resumed design whose spec or test plan still has criteria for the gates before "
                                      "G3: its long-context test, a row for G4): say near the top that nothing was implemented, list each "
                                      "row whole, and say what resumes the run"),
                ("roles/architect.md", "has criteria the run no longer verifies: G3 as the task's long-context test, a row for G4"),
                ("roles/architect.md", "return each such row in `legacy_gates`, as it is written there, with `gate_ok` false"),
                # a gate the approved spec did not ask for has no criterion to lose: such a row stops nothing
                ("roles/architect.md", "A row that only says its gate is not run (`not run: not asked`) asks for no test, and is none of them"),
                ("templates/task_definition.md", "A run that resumes a design approved for the two gates (`resume_from`) stops at Design where "
                                                 "its spec or its test plan still has a test for one of them"),
                ("README.md", "A design approved while long context and stability were two gates, whose spec or test plan still has a test "
                              "for one of them, stops at Design again"),
                ("README.zh-CN.md", "spec 或测试计划里还留着其中某个门禁的测试，运行会再次停在 Design"),
                ("roles/architect.md", "a human brings the criteria to the gates as they are, with G3 as the workload stress test or "
                                       "`not run: not asked`, and approves them again"),
                ("knowledge/validation_doctrine.md", "A design a human approved before may still have criteria for those two gates: a run "
                                                     "that resumes it (`resume_from`) and finds them in its spec or its test plan stops at "
                                                     "Design, before it implements against criteria it would not verify")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_resumed_run_holds_the_approved_spec_to_its_own_stress(self):
        """A run that resumes an approved design takes stress from its own arguments, and the approved spec has
        its row for G3 from the run that wrote it. With G3 a criterion there and stress off here, Verify would
        leave out a test a human approved and report it as not asked: the run stops at Design. The other way
        round the user's word decides, and the phase says that the spec has no criterion for the test."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        design = re.search(r"\nconst DESIGN = S\(\{(.*?)\n\}, \[", src, re.S).group(1)
        self.assertIn("\n  g3_criterion: bool,\n", design, "the architect has nowhere to say what the approved spec has of G3")
        # an answer without that word is asked for again: taken for a no, it would let an approved test be left out
        self.assertIn("\nconst APPROVED_DESIGN = S(DESIGN.properties, [...DESIGN.required, 'g3_criterion']);\n", src,
                      "the architect's silence on G3 is taken for a no")
        self.assertEqual(src.count("APPROVED_DESIGN);"), 1, "only the design a run resumes is asked for it")
        resumed = re.search(r"\n  if \(RESUME === 'implement'\) \{\n(.*?)\n  \}\n\n  enter\('Spec'\);", src, re.S).group(1)
        for line, broken in (
                ("const approved = await call('architect', 'design', inputs({ approved_design: true }), APPROVED_DESIGN);\n",
                 "the resumed run does not ask what the approved spec has of G3"),
                ("    const criterion = approved.g3_criterion === true;\n    if (criterion && !STRESS) {\n",
                 "an approved G3 that stress off would leave out is implemented without it, or stress on without a criterion stops "
                 "the run against the user's word"),
                ("note('Design', 'fail', 'the approved design has G3, the workload stress test, as a criterion, in its spec or in its "
                 "test plan, and '\n        + 'stress is off in this run: Verify would not run the test, and would report it as not asked. "
                 "Run again with stress: true, or '\n        + `bring the rows of G3 to \"not run: not asked\" and approve them again: "
                 "${C.spec_path}, ${C.design_path}`);\n      return finish('blocked', 'Design');\n",
                 "the stop does not say what was approved, what the run would do, and the two ways on"),
                ("      + (STRESS && !criterion ? '; stress is on, and neither the approved spec nor the test plan has a criterion for G3: "
                 "the test runs '\n", "stress on without an approved criterion runs G3 without a word")):
            self.assertIn(line, resumed, broken)
        # after the criteria of the gates before G3 and the design's own gate, before anything is delivered
        self.assertLess(resumed.index("if (legacy.length) {"), resumed.index("if (criterion && !STRESS) {"))
        self.assertLess(resumed.index("approved.gate_ok !== true"), resumed.index("if (criterion && !STRESS) {"))
        self.assertLess(resumed.index("if (criterion && !STRESS) {"), resumed.index("return deliver("))
        for path, said in (
                # the test plan of the approved design has a row for G3 of its own, which a human approved as well
                ("roles/architect.md", "Return `g3_criterion` as well, what the approved design has of G3, in its spec and in the test plan of "
                                       "`design.md`: true when either makes the workload stress test a criterion or a test to run, false "
                                       "when each says `not run: not asked` or has no row for it"),
                ("roles/architect.md", "A criterion with `stress` off stops the run at Design, since Verify would leave the approved test out "
                                       "and report it as not asked: a human runs it again with `stress` on, or approves the two without the "
                                       "test"),
                ("roles/architect.md", "With `stress` on and no criterion, the test runs on the run's word, and the phase says so"),
                ("roles/architect.md", 'With `approved_design`, the answer has `"g3_criterion": true` or `false` as well'),
                ("knowledge/validation_doctrine.md", "A resumed run verifies what was approved, G3 too"),
                ("knowledge/validation_doctrine.md", "Where either has G3 as a criterion and `stress` is off, Verify would leave out a test a "
                                                     "human approved, and report it as not asked: the run stops at Design"),
                ("knowledge/validation_doctrine.md", "With `stress` on and no criterion in either, G3 runs on the run's word"),
                ("templates/task_definition.md", "So does a resumed run whose approved spec or test plan has G3 as a criterion while `stress` "
                                                 "is off: the approved test would be left out"),
                ("README.md", "So does a run whose approved spec or test plan has G3 as a criterion while `stress` is off: the approved test "
                              "would be left out"),
                ("README.zh-CN.md", "审阅通过的 spec 或测试计划把 G3 列为验收标准、而继续运行时 `stress` 没有开启的，同样会停在 Design")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_task_that_asked_for_g3_is_not_accepted_without_its_result(self):
        """With stress on, a round that passes gives G3's result in gates: a pass, with the commit it ran on, or a
        failure known_issues holds as the baseline's, listed without blocking. A round that left the gate out, did
        not run it or reports it at odds with its failures is not taken: two days that never ran show nothing.
        What the result says of the load is what the client's logs show, and says so where they show nothing."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for line, broken in (
                ("    const stressGate = String((v.gates || {}).G3 || '').trim();\n"
                 "    const stressListed = failures.some((f) => String(f.gate || '').trim() === 'G3');\n",
                 "the round's word on G3 is not read, or not held against its failures"),
                ("    if (STRESS && (v.all_pass === true || (failures.length && !blocking.length)) && !(stressListed ? stressFailed : "
                 "stressPassed)) {\n      await refused();\n",
                 "a round of a task that asked for G3 is accepted without its result, a task that did not ask is held to one, or a "
                 "round at odds with itself is taken"),
                # the word is read in any of its forms (passed, passes, passing; failed, fails, failing, failure,
                # failures), at the start of the result and as a whole word: two days of load are not run again over
                # "passed" for "pass"
                ("    const stressPassed = /^pass(?:ed|es|ing)?\\b/i.test(stressGate);\n"
                 "    const stressFailed = /^fail(?:ed|s|ing|ures?)?\\b/i.test(stressGate);\n",
                 "a G3 that ran for two days is refused over the form of its word, or a result that begins with neither word is taken"),
                ("      const why = `stress is on, and the round was accepted without G3's result: G3 is ${stressGate ? `\"${stressGate}\"` "
                 ": 'not reported'}`\n", "the stop does not say what the round reported of G3")):
            self.assertIn(line, src, broken)
        loop = src[src.index("\nasync function verifyLoop("):]
        self.assertLess(loop.index("if (STRESS && (v.all_pass === true"), loop.index("note('Verify', 'pass',"),
                        "the round is accepted before its G3 is looked at")
        for path, said in (
                ("roles/verify_engineer.md", "With `stress` on, run it whatever the row for G3 in the spec or in the test plan says: the field "
                                             "decides, and InferPilot accepts no round of such a task without G3's result in `gates`"),
                ("roles/verify_engineer.md", "It begins with `pass` or `fail`, the word InferPilot reads of it: a round of a task with `stress` "
                                             "on whose G3 begins with neither is not accepted, and the run that follows runs its two days "
                                             "again"),
                ("knowledge/validation_doctrine.md", "A task that asked is not accepted without it: a round that passes gives G3's result, a "
                                                     "pass or a failure the baseline shares, and the run takes no round that left the gate "
                                                     "out"),
                # the lengths and the concurrency of the load are what the client's logs show, and a client need not log them
                ("roles/verify_engineer.md", "A client of the task's own need not log them: where its logs do not show a length or the "
                                             "concurrency, say which they do not show, and give what the task's `workload` names as what "
                                             "was asked for, never as what ran and never a number of your own"),
                ("knowledge/validation_doctrine.md", "the result gives the prompt and answer lengths the client ran, or says that the client's "
                                                     "logs do not show them"),
                ("templates/task_definition.md", "A client that logs the prompt and answer lengths and the concurrency it ran lets the result "
                                                 "give them as run; of one that does not, the result says that its logs do not show them, "
                                                 "and gives what the `workload` asks for")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_feature_skill_gives_g3_only_the_load_of_more_than_48_hours(self):
        """A skill written for the gates before G3 has short stress loads (a reproducer of two rounds, a set of
        prompts run a few times). They are regressions worth keeping, and no G3: a row or a status that gives
        one as G3's result claims a gate that was never run."""
        skills = sorted((ROOT / "knowledge" / "feature_skills").glob("*/SKILL.md"))
        self.assertGreater(len(skills), 4, "the feature skills were not found")
        rows = 0
        for skill in skills:
            name = str(skill.relative_to(ROOT))
            for line in skill.read_text(encoding="utf-8").splitlines():
                if not re.match(r"\| G3\b", line):
                    continue
                rows += 1
                self.assertRegex(line, r"^\| G3 \| the task's client on long prompts at high concurrency, run back to back for more than "
                                       r"48 hours \| ", "%s gives G3 another load than the gate's: %s" % (name, line[:160]))
        self.assertGreaterEqual(rows, 3, "no feature skill has a row for G3")
        dsv41 = self.flat("knowledge/feature_skills/dsv41-prefill-cp/SKILL.md")
        for said in ('stability: "not claimed; a short stress load faults without Fix 1:',
                     "4. Stress regression: #44730's case",
                     "These are short loads, not G3: the task's client kept up for more than 48 hours is a run of its own",
                     "| stress regression (short loads, not G3) | WP 4's loads, and the same pattern on TP8 | not run on #43465; #44730 "
                     "faulted without Fix 1 and ran clean with it |",
                     "| G3 | the task's client on long prompts at high concurrency, run back to back for more than 48 hours | not run |"):
            self.assertIn(said, dsv41)
        self.assertIn("| stress runs of an earlier rule (short, not G3: the load of more than 48 hours has not been run) |",
                      self.flat("knowledge/feature_skills/hisparse-v2/SKILL.md"))
        index = (ROOT / "knowledge" / "feature_skills" / "index.yaml").read_text(encoding="utf-8")
        self.assertNotRegex(index, r"G3 (?:known to fail|fails|passes|passed)", "the index gives a short load's result as G3's")
        self.assertIn("# gates G2, G5; G0, G1, G3 not claimed; a short stress load faults without Fix 1 (#44730)", index)

    def test_there_is_no_g4_and_no_document_runs_one(self):
        """The number is given to no other gate, so that a record written before reads as it was written. What
        still names G4 says that it was a gate."""
        doctrine = (ROOT / "knowledge" / "validation_doctrine.md").read_text(encoding="utf-8")
        gates = [line.split("|")[1].strip() for line in doctrine.splitlines() if re.match(r"\| G\d ", line)]
        self.assertEqual(gates, ["G0 feature off", "G1 unit / oracle", "G2 accuracy", "G3 workload stress", "G5 performance"],
                         "the gates of knowledge/validation_doctrine.md")
        self.assertIn("There is no long-context test beside it, and no G4: the number is given to no other gate, so that a ledger, a "
                      "report or a feature skill written before reads as it was written", self.flat("knowledge/validation_doctrine.md"))
        self.assertIn("long context and stability were two gates, G3 and G4, and are this one test", self.flat("roles/verify_engineer.md"))
        spec = (ROOT / "templates" / "feature_spec.md").read_text(encoding="utf-8")
        self.assertEqual([line for line in spec.splitlines() if line.startswith("| G4 ")], [], "the spec still has a row for G4")
        checked = documents()
        self.assertGreater(len(checked), 60, "the documents were not found")
        for path in checked:
            for item in items(path):
                if re.search(r"\bG4\b", item) and not self.GONE.search(item):
                    self.fail("%s still names G4 as a gate: %s" % (path, item[:200]))

    def test_g3_runs_only_when_the_task_sets_its_field(self):
        for path in ("knowledge/validation_doctrine.md", "knowledge/acceptance.md", "knowledge/dev_methodology.md",
                     "roles/intake.md", "roles/director.md", "roles/verify_engineer.md",
                     "templates/task_definition.md", "templates/feature_spec.md"):
            text = self.flat(path)
            self.assertIn("`%s`" % self.FLAG, text, "%s does not name %s" % (path, self.FLAG))
            self.assertNotRegex(text, r"G3[^.|]*`goal`[^.|]* asks", "%s still makes `goal` the switch" % path)
        self.assertIn("G3, the workload stress test, only with `stress` on", self.flat("roles/verify_engineer.md"))
        self.assertIn("Never run it on your own reading of the change or of `goal`", self.flat("roles/verify_engineer.md"))
        self.assertIn("`goal` does not turn a gate on", self.flat("knowledge/validation_doctrine.md"))
        self.assertIn("a `goal` the caller gave does not drop what the request asked", self.flat("roles/intake.md"))
        spec = (ROOT / "templates" / "feature_spec.md").read_text(encoding="utf-8")
        row = [line for line in spec.splitlines() if line.startswith("| G3 ")]
        self.assertEqual(len(row), 1, "the acceptance criteria of a feature have one row for G3")
        self.assertIn("only with `%s` on; else `not run: not asked`" % self.FLAG, row[0])
        acceptance = (ROOT / "knowledge" / "acceptance.md").read_text(encoding="utf-8")
        profile = [line for line in acceptance.splitlines() if line.startswith("| Stability | ") and "G3)" in line]
        self.assertEqual(len(profile), 1)
        self.assertNotIn("required", profile[0], "no profile makes G3 required")

    def test_g3_is_one_run_of_more_than_48_hours(self):
        for path in ("knowledge/validation_doctrine.md", "knowledge/acceptance.md", "roles/verify_engineer.md",
                     "roles/director.md", "roles/intake.md", "templates/task_definition.md", "templates/feature_spec.md"):
            self.assertRegex(self.flat(path), r"more than 48 h(?:ours)?\b", "%s does not give G3 its 48 hours" % path)
        verify = self.flat("roles/verify_engineer.md")
        self.assertNotIn("at two or more concurrencies", verify, "G3 is one run, at one concurrency")
        self.assertIn("G3 is one long-context stress run, not repeated and not taken to other concurrencies", verify)
        doctrine = self.flat("knowledge/validation_doctrine.md")
        self.assertNotIn("Run G3 at more than one concurrency", doctrine)
        self.assertIn("G3 is the exception: one run of more than 48 hours", doctrine)
        # why that one concurrency is the workload's highest
        self.assertIn("concurrency 1 often passes where concurrency 8–32 fails, since the batch-level interactions are where bugs live", doctrine)

    def test_a_drift_is_judged_between_the_first_hours_and_the_last(self):
        """Not by the spread of the whole run: a steady fall from 100 to 50 lies within its own range."""
        hourly = ("Each hour of the run has one value of throughput and one of memory: the median of the passes "
                  "that ended in it, the first pass left out as warm-up.")
        window = ("The median of the last 6 hours' values is no lower in throughput, and no higher in memory, than "
                  "the median of the first 6 hours' by more than the range of those first 6 values.")
        for path in ("knowledge/validation_doctrine.md", "roles/verify_engineer.md"):
            text = self.flat(path)
            self.assertIn(hourly, text, "%s does not say what an hour's value is" % path)
            self.assertIn(window, text, "%s does not compare the first hours with the last" % path)
            self.assertNotRegex(text, r"beyond the spread of (?:its hourly|the) samples", path)

    def test_a_failed_g3_gets_its_control_in_the_round_and_stays_failed(self):
        verify = self.flat("roles/verify_engineer.md")
        self.assertIn("A failed G3 gets its control in this round", verify)
        self.assertIn("its estimate counts G3 twice, its run and the control a failure would need", verify)
        self.assertIn("A known issue never turns a failed G3 into a pass** (step 4 does not apply to it)", verify)
        self.assertIn("until `known_issues` holds it as the baseline's: from then on report it as failed, with that "
                      "issue, in `failures` with `blocking: false`", verify)
        investigator = self.flat("roles/investigator.md")
        self.assertIn("**A failed G3** comes with its same-pattern baseline control already run", investigator)
        self.assertIn("InferPilot then reports G3 as failed with the known issue", investigator)
        doctrine = self.flat("knowledge/validation_doctrine.md")
        self.assertIn("A failed G3 gets its baseline control in the same round, and stays failed", doctrine)
        self.assertIn("G3 is reported as failed with that issue, without blocking the change", doctrine)
        self.assertIn("G3 keeps its verdict even so", doctrine)

    def test_a_g3_failure_is_the_baselines_only_at_a_comparable_time(self):
        """The same signature is not enough: hour 1 against the baseline's hour 47 is a change in rate."""
        for path in ("knowledge/validation_doctrine.md", "roles/investigator.md"):
            text = self.flat(path)
            self.assertIn("the same failure at a comparable time", text, path)
            self.assertRegex(text, r"Hour 31 against the baseline's hour 27 is(?: comparable)?; hour 1 against hour 47 is a "
                                   r"change in rate, which is the change's", path)
            self.assertRegex(text, r"A control that ended another way first, or was interrupted, (?:says|shows) nothing "
                                   r"about this failure", path)
            self.assertIn("`inconclusive`", text, path)

    def test_the_investigator_starts_no_control_it_cannot_finish(self):
        investigator = self.flat("roles/investigator.md")
        self.assertIn("never start a run that cannot finish in it", investigator)
        self.assertIn("return `inconclusive` with the long controls still to run", investigator)

    def test_g3_runs_once_in_a_run_and_its_result_names_its_commit(self):
        self.assertIn("G3 runs once in a run, and its result names its commit", self.flat("knowledge/validation_doctrine.md"))
        verify = self.flat("roles/verify_engineer.md")
        self.assertIn("**G3 runs once in a run.** Write the commit it ran on", verify)
        self.assertIn("say in `gates` that this commit has not been through G3", verify)
        self.assertIn("Only a G3 whose failure was the change's is run again, on the fix", verify)
        self.assertIn("the code handed over has not been through G3", self.flat("roles/director.md"))
        self.assertIn("G3 runs once in a run", self.flat("templates/task_definition.md"))
        self.assertIn("once in a run", EN)
        self.assertIn("一次运行里只跑一次", ZH)

    def test_a_round_with_g3_gets_the_limit_it_asks_for(self):
        # G3 and the control a failure needs are about 6 days, which no multiple of a 6-hour limit reaches. The
        # task asked for G3, so the round gets the limit it asks for, up to 7 days, and the user sets no
        # agent_timeout_ms to make stress work. A timeout the user did give stays the limit, and the run
        # lock's idle window follows the longest call the run can make.
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for line, broken in (
                ("const STRESS_ROUND_MS = 7 * 24 * 3600 * 1000;", "a round with G3 has another most than the documents say"),
                # the seven days are the whole of it: a later round's limit is the days it was given, and twice that is no cap
                ("const most = mostMs > 0 ? minutes(mostMs) : MAX_GRANT * limit;",
                 "the limit a round with G3 may ask for is not used, or a later round may ask for twice the days it was given"),
                # the days of G3 are the Verify round's alone: the role's other calls inherit at most an ordinary grant
                ("const ordinary = MAX_GRANT * minutes(defaultTimeout(role, sub));\n    if (mostMs > 0 && grant > ordinary) {\n"
                 "      GRANTED_MS[`${role}:${sub}`] = grant * 60000;\n"
                 "      GRANTED_MS[grantKey] = Math.max(GRANTED_MS[grantKey] || 0, ordinary * 60000);\n    } else {\n"
                 "      GRANTED_MS[grantKey] = grant * 60000;\n    }",
                 "a GPU check or the check on the latest main gets the days of G3, or no longer has a round's ordinary grant"),
                ("const timeoutFor = (role, sub) => GRANTED_MS[`${role}:${sub}`] || GRANTED_MS[role] || defaultTimeout(role, sub);",
                 "a call's own grant no longer comes before the role's"),
                ("if (again || TIMEOUT_GIVEN) return { r, earlier, needs, limit, short: again ? 'the limit it asked for' : "
                 "'agent_timeout_ms' };", "a timeout the user gave no longer stays the limit, or more time is given twice"),
                ("mostMs: STRESS ? STRESS_ROUND_MS : 0,", "the Verify round does not get G3's days with stress on, or gets them without"),
                ("const MAX_CALL_MS = TIMEOUT_GIVEN ? AGENT_TIMEOUT_MS : STRESS ? STRESS_ROUND_MS : MAX_GRANT * 2 * AGENT_TIMEOUT_MS;",
                 "the lock's idle window does not cover a round with G3, or no longer follows a timeout the user gave")):
            self.assertIn(line, src, broken)
        self.assertEqual(len(re.findall(r"^ +mostMs: ", src, re.M)), 1, "only the Verify round runs G3: a reproduction gets at most twice its limit")
        for path, said in (
                ("templates/task_definition.md", "With `stress` on, a Verify round asks for a limit of about 6 days"),
                ("templates/task_definition.md", "It gets that limit, up to 7 days: the task asked for G3, and sets no `agent_timeout_ms` to "
                                                 "have it"),
                ("templates/task_definition.md", "another task then takes it over only after 14 days without a write in the run directory, in "
                                                 "place of one day"),
                # the 14 days are for a task that gave no timeout: one that did has twice that timeout
                ("templates/task_definition.md", "A timeout the task does give stays the limit of every call, this round's too: a G3 that does not "
                                                 "fit in it stops the run at Verify, and the machine is taken over after twice that timeout "
                                                 "without a write, not after 14 days"),
                ("roles/verify_engineer.md", "InferPilot gives the round that limit, up to 7 days: the task asked for G3"),
                ("roles/verify_engineer.md", "A timeout the task gave is the exception: it stays the limit, and a round that does not fit in it "
                                             "says what it needs all the same, and the run stops there for a human"),
                ("roles/verify_engineer.md", "It gives at most twice the limit the round had, and up to 7 days to a round with `stress` on"),
                ("README.md", "A Verify round with it asks for a limit of about 6 days and gets it, up to 7 days, with no `agent_timeout_ms` "
                              "to set for it"),
                ("README.md", "(with `stress` on, a Verify round gets up to 7 days, which G3 and its control need), unless "
                              "`agent_timeout_ms` is given: a timeout the task gives stays the limit"),
                ("README.md", "(24 h by default, 14 days with `stress` on; with `agent_timeout_ms` given, twice that timeout)"),
                ("README.zh-CN.md", "带它的一轮 Verify 会申请约 6 天的时间上限并且拿得到（最多 7 天），不需要为此另外设置 `agent_timeout_ms`"),
                ("README.zh-CN.md", "`stress` 打开时，Verify 一轮最多可到 7 天，这是 G3 及其对照所需的时间"),
                ("README.zh-CN.md", "任务自己给的超时就是上限"),
                ("README.zh-CN.md", "（默认 24 小时，`stress` 打开时为 14 天；给了 `agent_timeout_ms` 时为它的两倍）")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_each_g3_attempt_has_a_directory_of_its_own(self):
        """stability.sh adds to the files it finds and counts its passes from 1: a G3 started again in the
        directory of one that a call without a result left unfinished would be judged with it, across two
        servers."""
        verify = self.flat("roles/verify_engineer.md")
        self.assertIn("Each attempt has a directory of its own", verify)
        self.assertIn("leave it as it is and give this one `RUN_DIR/logs/g3_<arm>_<n>`, the first `<n>` from 2 not taken", verify)
        self.assertIn("A G3 with no result in the ledger has not run: one that a call without a result left unfinished "
                      "(a run resumed from Verify) starts again from its first pass, on a server of its own", verify)
        self.assertIn("it starts in no directory an attempt wrote to (exit 2)", verify)
        self.assertIn("and the directory its passes are in", verify)
        script = (ROOT / "scripts" / "stability.sh").read_text(encoding="utf-8")
        self.assertIn("this run needs a directory of its own", script, "the script adds to an earlier run's passes")

    def test_g3s_load_is_the_runs_performance_client_and_the_task_brings_one(self):
        doctrine = self.flat("knowledge/validation_doctrine.md")
        self.assertIn("G3 is the task's performance test, run back to back for more than 48 hours", doctrine)
        self.assertNotIn("throughput_test.py", doctrine, "a finite batch looped lets the concurrency drain")
        for path in ("knowledge/validation_doctrine.md", "roles/verify_engineer.md", "templates/task_definition.md",
                     "templates/feature_spec.md", "README.md", "README.zh-CN.md"):
            self.assertIn("scripts/stability.sh", self.flat(path), "%s does not name G3's script" % path)
        self.assertTrue((ROOT / "scripts" / "stability.sh").is_file())
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("const g3 = (mode === 'issue' || mode === 'ci') && stress === true;", src,
                      "a feature and a perf task name their server and their client anyway: G3 asks an issue or a ci task")
        self.assertIn("if ((g3 || fixes) && !a.client_script) {", src, "stress is on without a client to run")
        self.assertIn("if (a.stress != null && a.stress !== '' && stress === null) {\n    ask('stress',", src,
                      "a value of stress that is neither true nor false is not asked about")

    def test_with_stress_on_the_task_names_its_server_and_its_client_and_no_template_is_offered(self):
        """The user asks for G3 and says what it keeps up for two days: the server and the client are the task's,
        asked for where it lacks one, in any mode. No template stands in on G3's account, and InferPilot's client,
        where the task names it all the same, runs the task's workload, never lengths and a concurrency of its own."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("if (g3 && !a.server_script) {", src,
                      "an issue or a ci task with stress on may start without a server for G3")
        self.assertIn("if ((g3 || fixes) && gaps.length) {", src, "the client template would keep up its own lengths and concurrency")
        block = re.search(r"\n  const g3 = .*?\n  const kb = ", src, re.S)
        self.assertIsNotNone(block, "the G3 questions are not where missingFields has them")
        self.assertEqual(block.group(0).count("ask('"), 3, "G3 asks for its server, its client and the template's workload")
        self.assertNotIn("[TEMPLATE]", block.group(0), "a G3 question offers the template")
        self.assertNotIn("Or ${TEMPLATE}", block.group(0), "a G3 question offers the template")
        self.assertNotIn("A.client_script = TEMPLATE", src, "the run takes the template for G3 without being told to")
        for path, said in (("templates/task_definition.md", "names its `server_script` and its `client_script`, whatever its mode"),
                           ("templates/task_definition.md", "No template is offered for either on G3's account"),
                           ("templates/task_definition.md", "gives the `workload` it runs, and is asked for that"),
                           ("knowledge/validation_doctrine.md", "The server, the client and the workload are the task's to bring"),
                           ("knowledge/validation_doctrine.md", "no template is taken for it"),
                           ("knowledge/validation_doctrine.md", "never on lengths and a concurrency of its own"),
                           ("roles/intake.md", "a task without a `server_script` or without a `client_script` is asked for it, in any mode"),
                           ("roles/intake.md", "An issue's or a ci task's question offers no `template`"),
                           ("README.md", "names its `server_script` and its `client_script`, in any mode, and is asked for the one it lacks: "
                                         "G3 takes no template of its own accord"),
                           ("README.zh-CN.md", "任何模式下任务都要给出自己的 `server_script` 和 `client_script`，缺哪个就问哪个：G3 不会自行改用模板")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        fields = (ROOT / "templates" / "task_definition.md").read_text(encoding="utf-8")
        server = [line for line in fields.splitlines() if line.startswith("| `server_script` |")]
        self.assertEqual(len(server), 1)
        self.assertIn("| recommended; required with `stress` on |", server[0], "an issue with stress on needs its server script")
        gate = [line for line in fields.splitlines() if line.startswith("| `stress` |")]
        self.assertIn("so the task names both", gate[0])


class ComponentCauseTest(unittest.TestCase):
    """A root cause in an AMD component outside the framework (aiter, MoRI, ROCm, the ROCm build of PyTorch) is
    that component's to fix: the issue for its repository is drafted, and the framework gets a workaround only
    for a P0 issue (knowledge/issue_triage.md §5). A CI failure is fixed as any other, with the draft besides."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_run_decides_by_the_priority(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for said in ("function componentCause(found, said) {",
                     "C.component_issue = R.component_issue = { component, draft_path: draft, summary: String(said || '').trim().slice(0, 1200) };",
                     "if (C.component_issue && C.priority !== 'P0') {",
                     "const noDraft = ['fix_needed', 'baseline_bug'].includes(dg.verdict) ? componentCause(dg, dg.summary) : '';",
                     "file the issue draft in ${R.component_issue.component}'s repository"):
            self.assertIn(said, src)
        self.assertIn("const COMPONENTS = ['aiter', 'mori', 'rocm', 'pytorch_rocm'];", src)
        self.assertIn("const COMPONENT_CAUSE = { component: { type: 'string', enum: ['', ...COMPONENTS] }, component_issue_path: str };", src,
                      'any word is taken for a component: "none" would stop a fix of the framework\'s own')
        self.assertIn("if (!COMPONENTS.includes(component)) return '';", src)
        # ci: the draft is recorded before the check that ends a run without a fix to make.
        self.assertLess(src.index("const noDraft = bi && bi.confirmed === true ? componentCause(bi, bi.evidence) : '';"),
                        src.index("if (!bi || bi.confirmed !== true || !(bi.work_packages || []).length) {"),
                        "a defect the lane cannot be fixed for loses its draft")
        for schema in ("DIAG", "BISECT"):
            self.assertIn("Object.assign(%s.properties, COMPONENT_CAUSE);" % schema, src, "%s takes no component" % schema)

    def test_the_rule_is_written_where_each_role_reads_it(self):
        for path, said in (
                ("knowledge/issue_triage.md", "**A root cause in an AMD component outside the framework** (aiter, MoRI, ROCm, the ROCm build of PyTorch) is that component's to fix."),
                ("knowledge/issue_triage.md", "**P0:** a workaround in the framework, HIP-only"),
                ("knowledge/issue_triage.md", "so G2 and G5 measure it"),
                ("knowledge/issue_triage.md", "**P1 and P2:** no workaround. The run ends at Diagnose (`diagnosed`)"),
                ("knowledge/issue_triage.md", "A component that changed its interface on purpose has no defect"),
                ("roles/investigator.md", "and draft the issue for its repository as `RUN_DIR/component_issue.md` (`component_issue_path`)"),
                ("roles/investigator.md", "for a P0, `work_packages` are the workaround in the framework"),
                ("roles/investigator.md", "for any other issue return none."),
                ("roles/investigator.md", "Never change the component: it comes from the image"),
                ("roles/investigator.md", "Return `component` (`aiter`, `mori`, `rocm` or `pytorch_rocm`, and nothing for any other cause"),
                ("roles/investigator.md", "Either way `summary` says what the reporter can do meanwhile"),
                ("roles/issue_triager.md", "as the diagnosis gave it (`component_issue.summary`)"),
                ("roles/ci_guardian.md", "where you can plan none, return the component and its draft all the same"),
                ("roles/issue_triager.md", "With `component_issue` the root cause is in an AMD component outside the framework"),
                ("roles/issue_triager.md", "`<component issue link>` placeholder, since the human files that issue"),
                ("roles/ci_guardian.md", "and draft the issue for its repository as `RUN_DIR/component_issue.md` (`component_issue_path`)"),
                ("roles/ci_guardian.md", "The lane is still fixed by the package; where you can plan none"),
                ("knowledge/ci_triage.md", "**A defect of an AMD component** outside the framework"),
                ("knowledge/ci_triage.md", "with a pin to the last version that passed where a bump brought it"),
                ("roles/director.md", "With `component_issue`, name the component the root cause is in"),
                ("templates/issue_triage.md", "the issue drafted for its repository (`component_issue.md`)"),
                ("templates/ci_triage.md", "| defect of an AMD component |"),
                ("README.md", "| `component_issue.md` |"),
                ("README.zh-CN.md", "| `component_issue.md` |")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_the_components_are_the_ones_the_priority_rubric_calls_the_amd_side(self):
        # issue_triage.md §2 names the AMD-maintained stacks; the rule is about the same four, wherever it is written.
        rubric = self.flat("knowledge/issue_triage.md")
        self.assertIn("AMD-maintained stacks (aiter, MoRI, ROCm, the ROCm build of PyTorch)", rubric)
        for path in ("knowledge/issue_triage.md", "knowledge/ci_triage.md", "roles/investigator.md", "roles/ci_guardian.md"):
            self.assertIn("(aiter, MoRI, ROCm, the ROCm build of PyTorch", self.flat(path), path)


class FlagsTest(unittest.TestCase):
    def test_bootstrap_flags_the_docs_give_exist_and_every_one_is_documented(self):
        defined = argparse_flags(ROOT / "inferpilot" / "bootstrap.py")
        self.assertTrue(defined)
        for name, text in (("README.md", EN), ("README.zh-CN.md", ZH), ("AGENTS.md", (ROOT / "AGENTS.md").read_text(encoding="utf-8"))):
            for flag in sorted(flags_in(text, "inferpilot.bootstrap") - defined):
                self.fail("%s gives inferpilot.bootstrap %s, which it does not take" % (name, flag))
        for flag in sorted(defined):
            for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
                self.assertTrue(mentions(flag, text), "%s does not mention inferpilot.bootstrap %s" % (name, flag))

    def test_runner_flags_read_listed_and_given_are_the_same(self):
        run = ROOT / "runtime" / "run.mjs"
        src = run.read_text(encoding="utf-8")
        read = {"--" + (a or b) for a, b in re.findall(r"opts(?:\.([a-z]+)\b|\['([a-z-]+)'\])", src)}
        taken = {"--" + f for f in re.findall(r"'([a-z-]+)'", re.search(r"const FLAGS = \[(.*?)\]", src).group(1))}
        usage = set(re.findall(r"--[a-z][a-z0-9-]*", re.search(r"usage: node runtime/run\.mjs(.*?)\\n'", src, re.S).group(1)))
        comment = {a or b for a, b in re.findall(r"^//\s+(--[a-z][a-z0-9-]*)|\| (--[a-z][a-z0-9-]*)", header(run), re.M)}
        self.assertEqual(read, taken, "run.mjs reads these flags; it takes those (any other stops it)")
        self.assertEqual(read, usage, "run.mjs reads these flags; its usage line lists those")
        self.assertEqual(read, comment, "run.mjs reads these flags; the comment it opens with lists those")
        for name in ("README.md", "README.zh-CN.md", "AGENTS.md"):
            given = flags_in((ROOT / name).read_text(encoding="utf-8"), "runtime/run.mjs")
            self.assertLessEqual(given, read, "%s gives runtime/run.mjs flags it does not take" % name)


def items(path):
    """A document's paragraphs, list items and table rows, each on one line."""
    text = (ROOT / path).read_text(encoding="utf-8")
    return [" ".join(part.split()) for part in re.split(r"\n(?=[ \t]*(?:\d+\.|[-*]) |\|)|\n[ \t]*\n", text)]


class FeatureOffTest(unittest.TestCase):
    """G0 turns a feature off, so it runs only where the change has a switch (knowledge/validation_doctrine.md).
    Every mode that changes code still answers for it: the roles that report it say what they report for a
    change without a switch, and the documents of the modes that fix things ask for it only where there is one.
    Such a change is judged against the tree without it: a test by how it fails there, not by an absolute pass;
    a smoke only where the change is meant to keep what the server does; the review lets no regression through
    as minor; and the investigator's feature-off control becomes the change reverted."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_doctrine_gives_g0_only_to_a_change_with_a_switch(self):
        note = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **G0 needs a switch.**")]
        self.assertEqual(len(note), 1, "knowledge/validation_doctrine.md does not say where G0 runs")
        for said in ("without a switch", "has no G0", "`roles/test_engineer.md`", "`roles/pr_engineer.md`",
                     "`roles/reviewer.md`"):
            self.assertIn(said, note[0])

    def test_every_role_that_reports_g0_says_what_it_reports_without_a_switch(self):
        for path, result in (("roles/test_engineer.md", "`feature_off_unchanged`"),
                             ("roles/pr_engineer.md", "`feature_off_final`"), ("roles/verify_engineer.md", "`gates`")):
            named = [i for i in items(path) if re.search(r"\bG0\b", i) and "feature off" in i.lower()]
            self.assertEqual(len(named), 1, "%s: the steps that run G0" % path)
            self.assertRegex(named[0], r"without (?:a switch|one)", "%s runs G0 on a change with nothing to turn off" % path)
            self.assertIn(result, named[0], "%s does not say what %s reports without a switch" % (path, result))

    def test_a_fix_is_asked_for_g0_only_behind_a_features_switch(self):
        for path in ("knowledge/ci_triage.md", "knowledge/issue_triage.md"):
            named = [i for i in items(path) if re.search(r"\bG0\b", i)]
            self.assertTrue(named, "%s does not say when a fix needs G0" % path)
            for item in named:
                self.assertIn("only when the fix is behind a feature's switch", item, path)
                self.assertIn("existing tests of the module", item, "%s: what a fix without a switch shows instead" % path)

    def test_without_a_switch_a_test_is_judged_by_how_it_fails_without_the_change(self):
        """Not by a pass on the change alone, which a test the base already fails never gives; not by pass or
        fail alone, which takes an assertion that became a crash for no change; and a test the fix made
        runnable has no result on the parent to be compared with."""
        self.assertIn("judged against the tree without it, never as an absolute pass",
                      self.flat("knowledge/validation_doctrine.md"))
        for path, same in (("knowledge/validation_doctrine.md", "fails there the same way: the same test, the same error"),
                           ("roles/test_engineer.md", "fails there the same way, the same test with the same error"),
                           ("roles/pr_engineer.md", "fails the same way on the base, the same test with the same error"),
                           ("knowledge/pr_playbook.md", "or fail the same way on the base")):
            self.assertIn(same, self.flat(path), "%s does not say which failure the change did not cause" % path)
        for path in ("knowledge/validation_doctrine.md", "roles/test_engineer.md", "roles/pr_engineer.md"):
            text = self.flat(path)
            self.assertIn("fails there another way", text, "%s takes a failure that changed for no change" % path)
            self.assertIn("cannot run at all because of the failure", text,
                          "%s: a test the fix made runnable has no result without the fix" % path)
            self.assertIn("the last commit that could run it, the culprit's parent for a CI fix", text, path)
        engineer, pr = self.flat("roles/test_engineer.md"), self.flat("roles/pr_engineer.md")
        self.assertIn("each one that fails again on the parent", engineer, "nothing asks for the parent's result")
        self.assertNotIn("no test which passes on the parent fails", engineer)
        self.assertIn("each one that fails again on the base", pr, "nothing asks for the base's result")
        self.assertIn("`feature_off_final` is then true when", pr, "the PR engineer is not told when the check passes")

    def test_without_a_switch_the_smoke_is_compared_only_where_the_change_keeps_what_the_server_does(self):
        """The baseline of the case a fix is for is the failure: a smoke that had to match it would have a
        correct fix rolled back at Implement, before the mode's gate could judge it."""
        doctrine, engineer = self.flat("knowledge/validation_doctrine.md"), self.flat("roles/test_engineer.md")
        self.assertIn("A server smoke is compared only with a baseline of a case the change is meant to keep", doctrine)
        self.assertIn("**The smoke,** for a package on the serving path, only against a baseline of a case the package "
                      "is meant to keep", engineer)
        for name, text in (("the doctrine", doctrine), ("the test engineer", engineer)):
            self.assertIn("meant to behave differently with the fix", text, name)
            self.assertRegex(text, r"the mode's gate[^.]* judge that difference", name)
        self.assertNotIn("matches its baseline", engineer)

    def test_the_review_lets_no_regression_outside_the_changes_case_through_as_minor(self):
        harm = [i for i in items("roles/reviewer.md") if "**Do-no-harm.**" in i]
        self.assertEqual(len(harm), 1)
        self.assertIn("is a `major` finding, whose work package narrows the change to its case", harm[0])
        self.assertIn("only when the change cannot avoid it and the evidence shows that case is no worse for it", harm[0])
        self.assertIn("the verdict is `blocked`", harm[0], "a regression the change cannot avoid is a human's to accept")
        self.assertNotIn("one the change cannot avoid is a `minor`", harm[0])

    def test_the_control_that_turns_the_feature_off_has_a_form_without_a_switch(self):
        for path in ("roles/investigator.md", "knowledge/debugging_playbook.md", "templates/experiment_ledger.md"):
            named = [i for i in items(path) if re.search(r"feature off on (?:the )?branch", i, re.I)]
            self.assertTrue(named, "%s has no feature-off control" % path)
            for item in named:
                self.assertIn("without a switch", item, "%s asks a change with nothing to turn off for this control" % path)
                self.assertIn("the change's commits reverted", item, path)
        again = [i for i in items("knowledge/debugging_playbook.md") if re.search(r"\bG0\b", i)]
        self.assertTrue(again)
        for item in again:
            self.assertIn("without a switch", item, "the playbook runs G0 again after a fix, switch or no switch")


class FixGatesByFileTest(unittest.TestCase):
    """The diff of a fix is read once, for G2 and for G5, by one line drawn by file
    (knowledge/validation_doctrine.md, What a fix changes decides its gates): both gates run for every fix that
    changes a file other than tests, documentation and CI files. Of any other file nobody judges whether the
    server runs it, since that judgement can be wrong: a fix to a Dockerfile, a tool or a dependency file is
    measured like one to a model file, and a new version of a runtime dependency with that version installed."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_doctrine_draws_one_line_for_both_gates(self):
        note = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **What a fix changes decides its gates.**")]
        self.assertEqual(len(note), 1, "knowledge/validation_doctrine.md does not say what a fix's files decide")
        for said in ("read once, for G2 and for G5, by one line drawn by file",
                     "both gates run for every fix that changes a file other than tests, documentation and CI files "
                     "(sglang: `test/`; `docs/`, `*.md`; `.github/`, `scripts/ci/`)",
                     "That is what *code the server runs* means wherever a rule on a fix names it",
                     "Whether the server in fact runs such a file is nobody's to judge",
                     "an accuracy or a speed loss let through on such a reading is the costly mistake",
                     "a fix to a Dockerfile, a benchmark or tool script or a dependency file is measured like a fix to a model file, "
                     "on gsm8k and on the task's client",
                     "A change outside the framework's code takes effect only once it is put into effect",
                     "an environment variable it sets, such as `SGLANG_USE_AITER`",
                     "So every tree runs in the environment its own files call for: the fix with the change in effect, the base with the "
                     "image's, a parent or a mutant of a commit with what that tree declares",
                     "the unit test and its control at Implement, the feature-off checks, `issue_repro` or `failing_test`, both arms of G2 "
                     "and of G5, and the command the pull request gives",
                     "The same run in the unchanged environment shows nothing",
                     "a new version of a package the server runs (aiter, PyTorch, Triton, flashinfer), bumped or pinned",
                     # the arm's own environment first: nothing to restore, nothing left behind by a call that times out
                     "The environment is the arm's own wherever it can be",
                     "`pip install --no-deps --target RUN_DIR/env/<arm>`",
                     "a call that times out leaves nothing behind",
                     "Only a package that must replace the image's is installed in place",
                     "The image's state and the commands that restore it are written first (`RUN_DIR/env_restore.sh`, the ledger)",
                     "Every later launch, in this call or any other, checks the environment against that record before it starts",
                     "The arms run one after the other, never side by side",
                     "put back once every process of the round has stopped, not before",
                     "The report's commands carry the setup",
                     "Install what the change names and nothing else: never the framework again",
                     "the gate is a blocking failure of the class `environment`",
                     "It is not investigated, and no fix is planned for it",
                     "Only what this run's platform uses counts",
                     "`python/pyproject_other.toml`, `python/pyproject_rocm.toml`, `docker/rocm.Dockerfile`",
                     "a version moved only in the CUDA declaration changes nothing in this run",
                     "cannot be installed in this image"):
            self.assertIn(said, note[0])
        # A change that is not in effect is not measured as if it were: the note no longer lets a gate run both arms
        # in one environment and say so.
        self.assertNotIn("the change was not in effect", note[0])
        # No second, narrower line for G5: what the server is judged not to run is measured all the same.
        for gone in ("G5 runs when the fix changes code the server runs", "has no G5: `not run", "each by a line of its own"):
            self.assertNotIn(gone, note[0], "G5 still has a line of its own")
        for gate in ("G2", "G5"):
            text = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **%s for a fix.**" % gate)][0]
            self.assertIn("anything but tests, documentation and CI files", text, "%s for a fix does not draw the line by file" % gate)
            self.assertNotIn("when it changes code the server runs", text, "%s still rests on a reading of what the server runs" % gate)
        g2 = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **G2 for a fix.**")][0]
        for said in ("A fix to tests, documentation or CI files alone changes nothing the server runs and has no G2",
                     "Of any other file nobody judges whether the server runs it: that judgement can be wrong"):
            self.assertIn(said, g2)
        g5 = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **G5 for a fix.**")][0]
        for said in ("and on the same condition: when it changes anything but tests, documentation and CI files",
                     "One diff decides both gates, by one line (*What a fix changes decides its gates*)",
                     "a fix to tests, documentation or CI files alone has no G5 either"):
            self.assertIn(said, g5)

    def test_the_roles_read_the_diff_by_that_line(self):
        role = self.flat("roles/verify_engineer.md")
        for said in ("when every file it names is a test, a documentation file or a CI file of the repository",
                     '`"G2": "not run: no code the server runs changed"`',
                     "That one diff decides G5 as well",
                     "The line is drawn by the file's path, and by nothing else",
                     "Never judge whether the server runs a file that is none of the three",
                     "a fix to a Dockerfile, a benchmark or tool script or a dependency file is measured like one to a model file",
                     "which the ROCm image does not install",
                     "A fix whose change takes effect outside the worktree",
                     "a package or an environment variable a Dockerfile sets",
                     "Run that gate, and every arm after it, in the environment its tree calls for",
                     "Make the environment the arm's own wherever you can",
                     "Only a package that must replace the image's is installed in place",
                     "First write the image's state and the commands that restore it (`RUN_DIR/env_restore.sh`, and the ledger)",
                     "no server is started ahead and no two arms run side by side",
                     "The reproduction that put the change into effect is stopped, and the image's state back, before the base arm of G2 starts",
                     "check the environment against the ledger's record before the round's first launch",
                     "Install what the change names and nothing else, never the framework again",
                     '`"failure_class": "environment"`',
                     "Never run the fix's arm in the image's environment and call it the fix",
                     "`false` only when every file the fix changes is a test, a documentation file or a CI file"):
            self.assertIn(said, role, "roles/verify_engineer.md does not say it")
        self.assertNotIn("G5 has the narrower line", role, "the verify engineer still judges what the server runs for G5")
        perf = self.flat("roles/perf_engineer.md")
        for said in ("**A fix is measured whatever file it changes,** tests, documentation and CI files apart",
                     "never judge whether the server runs it",
                     "is measured with each arm in the environment its tree calls for, as Verify set them",
                     "the warm-up, each round, the held-out point and the guards alike",
                     "One installed in place is checked against the ledger's record before every launch",
                     "return `not_run` saying so",
                     "never the fix's arm on the image's environment",
                     "is measured as it is, and `summary` says so"):
            self.assertIn(said, perf, "roles/perf_engineer.md does not say it")
        # Every role that runs a fix runs it where its change takes effect, not Verify alone.
        for path, said in (("roles/test_engineer.md", "is tested with every tree in the environment its own files call for"),
                           ("roles/test_engineer.md", "a mutant of the commit in the same, the parent with what the parent declares"),
                           ("roles/test_engineer.md", "Step 4 compares the same way"),
                           ("roles/test_engineer.md", "a check you leave running for the finishing call keeps its environment"),
                           ("roles/test_engineer.md", "Two trees in one environment show nothing"),
                           ("roles/pr_engineer.md", "each tree in the environment its own files call for"),
                           ("roles/pr_engineer.md", "the body gives the setup with the command"),
                           ("roles/director.md", "gives an arm whose change takes effect outside its tree"),
                           ("templates/validation_report.md", "the setup that puts it into effect before the arm's commands")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        # A change that cannot be put into effect was not measured, and no change to the code repairs that: the run
        # stops for a human before anything is investigated.
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        stop = "const unset = blocking.filter((f) => String(f.failure_class || '').trim().toLowerCase() === 'environment');"
        self.assertIn(stop, src)
        self.assertLess(src.index(stop), src.index("enter('Investigate');"), "an environment failure goes to the investigator")
        review = self.flat("roles/reviewer.md")
        for said in ("`server_code_changed` false means the run measured neither its accuracy nor its speed",
                     "A changed file that is not a test, a documentation file or a CI file is a `blocker` finding",
                     "whether or not the server runs it"):
            self.assertIn(said, review, "roles/reviewer.md does not say it")

    def test_every_place_that_states_the_condition_states_it_by_file(self):
        for path, said in (
                ("knowledge/acceptance.md", "is measured too when it changes anything but tests, documentation and CI files, on the task's `model_path`"),
                ("knowledge/acceptance.md", "is measured too when it changes anything but tests, documentation and CI files, on the task's `client_script`"),
                ("knowledge/issue_triage.md", "A fix that changes anything but tests, documentation and CI files is measured on gsm8k as well"),
                ("knowledge/issue_triage.md", "Such a fix is measured for speed as well (G5 for a fix"),
                ("knowledge/ci_triage.md", "A fix that changes anything but tests, documentation and CI files is measured on gsm8k as well"),
                ("knowledge/ci_triage.md", "Such a fix is measured for speed as well (G5 for a fix"),
                ("knowledge/pr_playbook.md", "A fix that changes anything but tests, documentation and CI files gives the same two scores"),
                ("knowledge/pr_playbook.md", "So does a fix that changes anything but tests, documentation and CI files, the fix next to the base")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        acceptance = (ROOT / "knowledge" / "acceptance.md").read_text(encoding="utf-8")
        for name in ("Accuracy", "Performance"):
            row = [line for line in acceptance.splitlines() if line.startswith("| %s | required" % name)]
            self.assertEqual(len(row), 1, name)
            self.assertIn("required when the fix changes anything but tests, documentation and CI files", row[0], name)
            self.assertNotIn("required when the fix changes code the server runs", row[0], name)


class FixAccuracyTest(unittest.TestCase):
    """The fix of an issue or of a CI failure is measured on gsm8k as a feature is, when it changes code the
    server runs (knowledge/validation_doctrine.md, G2 for a fix). Such a task names its model unless it stops
    before the fix, and the roles and documents say what the fix's score is compared with."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_an_issue_or_a_ci_task_that_can_reach_a_fix_names_its_model(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        early = re.search(r"const BEFORE_A_FIX = \{\n  issue: \[(.*?)\],\n  ci: \[(.*?)\],\n\};", src)
        self.assertIsNotNone(early, "inferpilot.js does not say which phases come before a fix")
        stops = re.search(r"const STOP_PHASES = \{(.*?)\n\};", src, re.S).group(1)
        for mode, listed in zip(("issue", "ci"), early.groups()):
            phases = [p.lower() for p in re.findall(r"'(\w+)'", re.search(r"\n  %s: \[(.*?)\]," % mode, stops).group(1))]
            self.assertEqual(re.findall(r"'(\w+)'", listed), phases[:phases.index("implement")],
                             "%s: a run that stops before Implement has no fix, and one that reaches it has" % mode)
        self.assertIn("const fixes = !!BEFORE_A_FIX[mode] && !BEFORE_A_FIX[mode].includes(stop);", src)
        self.assertIn("if (fixes && !a.model_path) {\n    ask('model_path',", src)
        self.assertIn("const fix = (MODE === 'issue' || MODE === 'ci') && !!C.model_path;\n"
                      "  if ((MODE === 'feature' || MODE === 'perf' || fix) && !C.accuracy_script) {", src,
                      "a fix G2 will measure may start without the accuracy script")
        self.assertIn("if (fix && !C.server_script) {", src, "or without a server script to serve it with")

    def test_no_fix_starts_without_a_model(self):
        """A stop before the fix lets a run start without one; the route can skip that stop's phase (an existing
        fix PR has no Diagnose), and the control file can lift it."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("function askForFix(at) {\n  const lacks = ['model_path', 'client_script'].filter((k) => !C[k]);", src)
        self.assertRegex(src, r"const FIX_NEEDS = \{ model_path: [^}]*\};", "the model is not among what a fix needs")
        for at in ("Reproduce", "Diagnose", "Bisect"):
            self.assertIn("const lacking = askForFix('%s');\n" % at, src, "a fix can start after %s without a model" % at)
        self.assertIn("    if ((theirs.apply || theirs.ask) && stopHere('Diagnose')) {\n", src,
                      "a stop after Diagnose does not hold for an existing fix PR, which has no Diagnose")
        for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
            self.assertRegex(text, r"reaches its\s+fix without\s+one|走到修复却还没有模型", "%s does not list the question" % name)
        fields = (ROOT / "templates" / "task_definition.md").read_text(encoding="utf-8")
        row = [line for line in fields.splitlines() if line.startswith("| `model_path` |")]
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0].count("required unless `stop_after` ends the run before a fix"), 2,
                         "templates/task_definition.md: an issue and a ci task each name a model")
        for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
            row = [line for line in text.splitlines() if line.startswith("| `model_path` |")]
            self.assertEqual(len(row), 1, name)
            for said in ("`issue`", "`ci`", "`stop_after`", "gsm8k"):
                self.assertIn(said, row[0], "%s: the model_path row" % name)

    def test_the_rerun_after_a_moved_stop_stops_where_the_control_file_last_said(self):
        """The control file can lift a stop before the fix, and the run then asks for what the fix lacks. The task is
        run again with the answers and the same arguments: with the stop it started with among them, it would stop
        before the fix again. The result hands on the stop as the control file last set it."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("  const stopNow = liveStopAfter();\n", src)
        self.assertIn("  if (tasks && stopNow !== STOP_AFTER && stopNow !== 'now') {\n"
                      "    rerun.stop_after = (STOP_PHASES[MODE] || []).find((p) => p.toLowerCase() === stopNow) || '';", src,
                      "a rerun after the control file moved the stop stops where the task first said, or the file is not read when the run ends")
        # a rerun without a stop means it: not brought back by an earlier answer, nor by the request's words
        self.assertIn("  if (rerun.stop_after !== '' || asObject(answers).stop_after == null) return rerun;\n"
                      "  rerun.answers = { ...(typeof answers === 'string' ? asObject(answers) : {}), ...(rerun.answers || {}), stop_after: null };",
                      src, "a stop an earlier answer named comes back in the rerun, or answers given as a string are lost with it")
        self.assertIn("  return withoutAnsweredStop(rerun, RAW.answers);", src)
        # the Intake's questions come before the run exists: their rerun hands the stop on as well
        self.assertIn("rerun_with: intakeStopHandedOn({ ...rejected, answers: Object.fromEntries(questions.map((q) => [q.field, null])) },\n"
                      "          merged.stop_after, raw.answers, questions) },", src,
                      "the rerun of the Intake's questions keeps the stop the task started with, or one an answer or the request gave")
        self.assertIn("    || moved.toLowerCase() === String(stop || '').trim().toLowerCase()) return rerun;", src,
                      "a stop that came from an answer or from the request counts as not moved when the operator clears it")
        # the stop a rerun carries from the task's definition (after a model mismatch) is the task's own: the control file goes over it
        self.assertIn("  const tasks = !('stop_after' in rerun) || (!!STOP_AFTER && String(rerun.stop_after || '').trim().toLowerCase() === "
                      "STOP_AFTER);\n  if (tasks && stopNow !== STOP_AFTER && stopNow !== 'now') {", src,
                      "the rerun after a model mismatch keeps the stop the task started with")
        self.assertIn("  const asked = 'stop_after' in rerun || questions.some((q) => q.field === 'stop_after');", src,
                      "a question about the stop itself is overruled by the control file")
        # every result that offers a rerun goes through it: the two written where they arise as well
        for said, why in (("  if (out.rerun_with) stopHandedOn(out.rerun_with);", "a result of nextSteps does not hand the stop on"),
                          ("rerun_with: stopHandedOn({ answers: { image_ok: true } }) } });", "the image question does not hand the stop on"),
                          ("rerun_with: stopHandedOn({ answers: { rescan: true } }) } });", "a scan's question does not hand the stop on")):
            self.assertIn(said, src, why)
        self.assertIn("  if (typeof raw.stop_after === 'string' && !raw.stop_after.trim() && !('stop_after' in answers)) given.stop_after = '';", src,
                      "a stop the request's words name comes back over one the caller cleared, or the cleared field beats an answer")
        self.assertIn("An empty `stop_after` in `given` is set as well: the stop of an earlier run was lifted, and the run stops nowhere, "
                      "whatever the request says of a stop", " ".join((ROOT / "roles" / "intake.md").read_text(encoding="utf-8").split()))
        flat = lambda path: " ".join((ROOT / path).read_text(encoding="utf-8").split())
        for path, said in (("README.md", "the arguments for running it again (`next.rerun_with`) carry `stop_after` as the file last set it"),
                           ("README.zh-CN.md", "再跑一次用的参数（`next.rerun_with`）里的 `stop_after` 就是控制文件最后设的值"),
                           ("templates/task_definition.md", "The run that follows the answers keeps the stop where the file put it "
                                                            "(`next.rerun_with` carries it)")):
            self.assertIn(said, flat(path), "%s does not say it" % path)

    def test_a_fix_is_measured_when_it_changes_code_the_server_runs_and_says_what_it_is_compared_with(self):
        note = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **G2 for a fix.**")]
        self.assertEqual(len(note), 1, "knowledge/validation_doctrine.md does not say how a fix is measured")
        for said in ("when it changes anything but tests, documentation and CI files", "the fix at most 1 point below the base", "has no G2",
                     "a model that answers no text questions", "The reproduction or the failing test runs first",
                     "it is never launched for G2", "the last commit that served the configuration",
                     "the culprit's parent for a CI fix", "The gate and the pull request name that commit", "it is reported"):
            self.assertIn(said, note[0])
        for path, said in (("roles/verify_engineer.md", "not run: no code the server runs changed"),
                           ("roles/verify_engineer.md", "not run: the model answers no text questions"),
                           ("roles/verify_engineer.md", "That gate of `extra_gates` runs first"),
                           ("roles/verify_engineer.md", "launch nothing for G2 until its gate of `extra_gates` has passed"),
                           ("roles/verify_engineer.md", "never launch it for G2"),
                           ("roles/verify_engineer.md", "Write that commit in the ledger and in `gates`"),
                           ("roles/verify_engineer.md", "it is reported, not judged"),
                           ("roles/director.md", "the verify engineer measures the base arm"),
                           ("roles/director.md", "when the task has a `model_path`, render InferPilot's server template"),
                           ("roles/director.md", "the one template a run takes without the user's answer, and say so in `notes`"),
                           ("templates/task_definition.md", "It is the one case in which a template runs without the user's answer"),
                           ("templates/task_definition.md", "it is not chosen for the user, but for the server a fix is measured on "
                                                            "(G2, G5) when the report or the job starts none"),
                           ("roles/director.md", "Return the one or the other as `server_script`"),
                           ("roles/director.md", "without one, skip them as well"),
                           ("roles/director.md", "for the G2 and the G5 of a fix whose baseline was measured on another commit"),
                           ("templates/validation_report.md", "the commit its baseline was measured on when that was not the base"),
                           ("roles/intake.md", "An issue or a ci task needs it too"),
                           ("knowledge/acceptance.md", "required when the fix changes anything but tests, documentation and CI files"),
                           ("knowledge/issue_triage.md", "A fix that changes anything but tests, documentation and CI files is measured on gsm8k as well"),
                           ("knowledge/ci_triage.md", "A fix that changes anything but tests, documentation and CI files is measured on gsm8k as well"),
                           ("knowledge/pr_playbook.md", "A fix that changes anything but tests, documentation and CI files gives the same two scores")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        acceptance = (ROOT / "knowledge" / "acceptance.md").read_text(encoding="utf-8")
        row = [line for line in acceptance.splitlines() if line.startswith("| Accuracy | required: gsm8k")]
        self.assertEqual(len(row), 1, "knowledge/acceptance.md §2 has no Accuracy row")
        for stale in ("when the issue is an accuracy loss", "| no regression |"):
            self.assertNotIn(stale, row[0], "the profiles still leave a fix's accuracy to the kind of issue")


class OutputComparisonTest(unittest.TestCase):
    """gsm8k cannot be put to a model that answers no text questions (a diffusion, speech or embedding model). The
    fix of an issue or of a CI failure on one is measured by an output comparison in its place: the task's own
    test, its `output_script`, on the same inputs and seeds for the base and for the fix
    (knowledge/validation_doctrine.md, G2 for a model that answers no text questions). InferPilot has no template
    for one and no role writes one: Setup says what the model is, and a task that can reach a fix without the
    script is asked for it."""

    FIELD = "output_script"

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_task_names_the_script_and_no_fix_starts_without_it(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        keys = re.search(r"const TASK_KEYS = \[(.*?)\];", src, re.S).group(1)
        intake = re.search(r"const TASK_DEF = S\(\{(.*?)\n\}\);", src, re.S).group(1)
        self.assertIn("'%s'" % self.FIELD, keys, "inferpilot.js does not take the script")
        self.assertIn("\n  %s: str," % self.FIELD, intake, "the intake cannot return the script")
        self.assertIn("\n  %s: String(A.%s || '').trim()," % (self.FIELD, self.FIELD), src, "the script does not reach the roles")
        use = re.search(r"\n  whenToUse: '(.*)',\n", src).group(1)
        self.assertIn("args.%s (issue, ci: the user\\'s own test that compares the outputs of a model that answers no text questions" % self.FIELD,
                      use, "inferpilot.js's whenToUse does not tell the caller of the script")
        self.assertIn("asked for it after Setup, since InferPilot has no template for it", use)
        # The base is not always the reference (validation_doctrine.md, G2 for a model that answers no text questions).
        self.assertIn("the fix\\'s with a baseline\\'s, which is the base, or the last commit that served the configuration where the base "
                      "cannot or where its outputs are the failure being fixed", use, "whenToUse makes the base the reference in every case")
        self.assertIn("where the run knows no such commit, the fix\\'s outputs are kept and reported, not judged", use)
        self.assertNotIn("on the base and on the fix; G2 runs it", use)
        for schema, who in (("SETUP", "Setup"), ("VERIFY", "the verify engineer")):
            body = re.search(r"\nconst %s = S\(\{(.*?)\n\}, \[" % schema, src, re.S).group(1)
            self.assertIn("text_model: bool,", body, "%s cannot say that the model answers no text questions" % who)
        self.assertIn("const setupSays = s.text_model !== false;\n  if (BEFORE_A_FIX[MODE]) C.text_model = MODEL_WORD === null ? setupSays : MODEL_WORD;", src,
                      "what Setup says of the model does not reach the roles; left out, the model answers text questions")
        self.assertIn("function outputsLacking() {\n  if (C.text_model !== false || C.output_script) return null;", src)
        # Asked after Setup of a task that can reach a fix, at the fix of a run whose stop before it was lifted, and
        # a round that finds such a model without the script passes nothing.
        self.assertRegex(src, r"if \(stopHere\('Setup'\)\) return finish\('stopped', 'Setup'\);\n(?:\s*//.*\n)*\s*const stop = liveStopAfter\(\);\n"
                              r"\s*const lacking = BEFORE_A_FIX\[MODE\] && stop !== 'now' && !BEFORE_A_FIX\[MODE\]\.includes\(stop\) \? outputsLacking\(\) : null;",
                         "a task that can reach a fix is not asked for the script after Setup")
        self.assertIn("const outputs = outputsLacking();\n  if (outputs) lacks.push('output_script');", src,
                      "a run whose stop before the fix was lifted starts its fix without the script")
        # The verify engineer has the last word on what the model is, either way; a round that does not say changes nothing.
        self.assertIn("if (BEFORE_A_FIX[MODE] && typeof v.text_model === 'boolean') C.text_model = v.text_model;\n"
                      "    if (C.server_code_changed && outputsLacking()) {", src,
                      "a round that finds such a model without the script can pass")
        # With the script, a round is accepted only on the comparison's result: not on a G2 it left out or did not run.
        self.assertIn("const compared = String((v.gates || {}).G2 || '').trim();\n", src)
        # "no baseline" is the documented result and nothing looser: the outputs kept and where, never a G2 that did not run or failed
        self.assertIn("const keptOutputs = /\\bno baseline\\b/i.test(compared) && /\\boutputs\\/fix-/.test(compared) "
                      "&& !/^(not[ _-]?run|fail|skip)/i.test(compared);\n"
                      "    const comparisonFailed = failures.some((f) => String(f.gate || '').trim() === 'G2');\n"
                      "    if (C.server_code_changed && C.text_model === false && (v.all_pass === true || (failures.length && !blocking.length))\n"
                      "      && (comparisonFailed || !(/^pass\\b/i.test(compared) || keptOutputs))) {", src,
                      "a round can be accepted for such a model without the result of its output comparison")
        # a difference the comparison reports is never the baseline's to keep: no known issue, and a human decides
        self.assertIn("if (C.text_model === false && C.output_script && blocking.some((f) => String(f.gate || '').trim() === 'G2')) {", src,
                      "a known issue can excuse the output comparison in a later round")
        self.assertIn("\nFIX_NEEDS.output_script = ", src, "the result does not say what to give")
        question = re.search(r"\nconst OUTPUTS_ASK = (.*?);\n", src, re.S).group(1)
        for said in ("PORT", "OUT_DIR", "BASE_DIR", "same inputs with the same seeds", "exits non-zero", "no template for it"):
            self.assertIn(said, question, "the question does not say what the script does")
        # A value that names no script would win over the answer and be asked about again: Intake asks first.
        self.assertIn("if (BEFORE_A_FIX[mode] && outputs && (!outputs.trim() || isTemplate(outputs))) {\n    ask('output_script', OUTPUTS_ASK,", src)

    def test_the_documents_say_how_such_a_fix_is_measured(self):
        notes = items("knowledge/validation_doctrine.md")
        note = [i for i in notes if i.startswith("- **G2 for a model that answers no text questions.**")]
        self.assertEqual(len(note), 1, "knowledge/validation_doctrine.md does not say how such a fix is measured")
        for said in ("Its G2 is an output comparison", "its `output_script`", "the same inputs with the same seeds to the base and to the fix, each once",
                     "by the measure and within the tolerance the script fixes", "The test is the user's: InferPilot has no template for one",
                     "InferPilot has no template for one, and no role writes one in its place", "Setup says what the model is",
                     "is asked for it then, before anything else runs", "by the fix's files and after the reproduction or the failing test",
                     "the last commit that served the configuration where the base cannot",
                     "Where the failure being fixed is in these very outputs", "kept and reported, not judged",
                     "is a blocking failure, and so is a run that compared nothing", "This is the one G2 that compares outputs",
                     "A round is accepted only on the comparison's result, a pass or outputs kept where there is no baseline",
                     "never on a G2 that did not run, with the script named or without",
                     "No known issue excuses a difference the comparison reports",
                     "where the base differs from itself as much, the script cannot tell the fix from noise",
                     "Each run of the fix writes to a directory of its own, named for its commit"):
            self.assertIn(said, note[0])
        fix = [i for i in notes if i.startswith("- **G2 for a fix.**")]
        self.assertIn("is measured by an output comparison in its place (*G2 for a model that answers no text questions*)", fix[0])
        self.assertNotIn("Nor has the fix for a model that answers no text questions", fix[0], "the doctrine still leaves such a fix unmeasured")
        for path, said in (("roles/verify_engineer.md", "G2 is an output comparison in its place, by the task's own test, its `output_script`"),
                           ("roles/verify_engineer.md", "Run it unchanged, once per arm"),
                           # each arm writes to a directory named for the commit it runs, the baseline's too
                           ("roles/verify_engineer.md", "PORT=<port> OUT_DIR=RUN_DIR/outputs/base-<base commit> bash <output_script>"),
                           ("roles/verify_engineer.md", "`<base commit>` is the commit the baseline arm runs, the base or the last commit that "
                                                        "served the configuration: not the fix's"),
                           # the parent exists before either arm, and each arm's own directory is made with a mkdir that writes over nothing
                           ("roles/verify_engineer.md", "Make their parent once, `mkdir -p RUN_DIR/outputs`, and each arm's directory with a plain "
                                                        "`mkdir`, which fails where the name is taken and so writes over nothing"),
                           # every run of the fix writes to a directory of its own; only the baseline's is reused
                           ("roles/verify_engineer.md", "PORT=<port> OUT_DIR=RUN_DIR/outputs/fix-<commit> BASE_DIR=<the baseline's directory> bash "
                                                        "<output_script>"),
                           # BASE_DIR is the baseline's own directory, by its exact name
                           ("roles/verify_engineer.md", "`BASE_DIR` is the baseline directory this round uses, by its exact name: the one whose "
                                                        "run finished, with its suffix where the baseline was measured again"),
                           ("roles/verify_engineer.md", "in a directory that no earlier execution wrote to: `mkdir RUN_DIR/outputs/fix-<commit>`"),
                           ("roles/verify_engineer.md", "a commit that runs again takes `fix-<commit>-2`"),
                           ("roles/verify_engineer.md", "A retry or a repaired fix never writes where an earlier execution wrote"),
                           ("roles/verify_engineer.md", "Only the baseline's directory is reused, and only the one of the commit this round's "
                                                        "baseline is, whose run the ledger records as finished, in the environment this round "
                                                        "has and by the test this round runs: the same image, the same GPUs, the same launch "
                                                        "script and settings, and the same `output_script` by its content (`sha256sum`), not "
                                                        "by its path"),
                           # the environment is recorded with the baseline's command: a retry can reuse the run directory elsewhere
                           ("roles/verify_engineer.md", "Write those in the ledger with the baseline's command, so that a later round can tell"),
                           # a retry of the task can find the outputs of another base, of a run that was cut short, or of another environment
                           ("roles/verify_engineer.md", "A retry of the task can find the run directory with the outputs of another base (main has "
                                                        "moved), of a run that was cut short, of another container or other GPUs, where a "
                                                        "retry reuses the run directory, or of a script whose inputs or seeds were changed in "
                                                        "place since: none of these is this round's baseline, and a difference the environment "
                                                        "or the test made would read as the fix's"),
                           ("roles/verify_engineer.md", "A record that lacks one of them shows nothing either"),
                           ("roles/verify_engineer.md", "measure the baseline again next to it (`base-<base commit>-2` where the name is taken)"),
                           ("roles/verify_engineer.md", "16 images of 5d6e7f8 written to RUN_DIR/outputs/fix-5d6e7f8, no baseline"),
                           ("roles/verify_engineer.md", "InferPilot accepts a round for such a model only on one of those two results, a `pass` or "
                                                        "outputs kept with `no baseline`"),
                           ("roles/verify_engineer.md", "never report it `not run` where the task names the script"),
                           ("roles/verify_engineer.md", "The second is that form and nothing looser: it names the outputs that were kept and the "
                                                        "directory they are in"),
                           ("roles/verify_engineer.md", "a G2 that begins `not run` or `fail` is neither, whatever it says of a baseline"),
                           # the known-issue rule of step 4 does not apply to the comparison
                           ("roles/verify_engineer.md", "Step 4 excuses nothing here: the comparison runs on fixed inputs and seeds"),
                           ("roles/verify_engineer.md", "no entry of `known_issues` makes an output that differs by more than the script tolerates "
                                                        "pass, or fail without blocking"),
                           ("roles/verify_engineer.md", "a comparison listed among the round's failures is not accepted"),
                           ("roles/verify_engineer.md", "the run stops for a human, and records no known issue"),
                           ("roles/verify_engineer.md", 'say so in `gates` and with `"text_model": true` in your answer'),
                           ("roles/verify_engineer.md", '`"text_model": true` when a model Setup took for such a one answers text questions after all'),
                           ("roles/verify_engineer.md", "What you say replaces what Setup said, for the later rounds and the report"),
                           ("roles/verify_engineer.md", "Never write such a test yourself, and never change the task's"),
                           ("roles/verify_engineer.md", "never a pass on its exit status alone"),
                           ("roles/verify_engineer.md", "Where the failure being fixed is in these outputs"),
                           ("roles/verify_engineer.md", "where one Setup took for such a model answers text questions all the same"),
                           ("roles/verify_engineer.md", 'Say `"text_model": false` in your answer'),
                           ("roles/verify_engineer.md", "not run: the model answers no text questions, and the task names no output_script"),
                           ("roles/verify_engineer.md", "Never pass G2 for such a fix on the reproduction or the failing test alone"),
                           ("roles/verify_engineer.md", 'It adds `"text_model": false` when the model answers no text questions'),
                           ("roles/director.md", "`issue`, `ci`, with a `model_path`: say what the model is"),
                           ("roles/director.md", '`"text_model": false` for one that answers no text questions'),
                           ("roles/director.md", "a model that takes images or audio and answers in text included"),
                           ("roles/director.md", "Judge by the model's files and by the command the report or the job serves it with, not by its name"),
                           ("roles/director.md", "a run that can reach a fix without one stops after Setup and asks for it"),
                           ("roles/director.md", "Never write that test in the task's place"),
                           ("roles/director.md", 'An issue or a ci task with a `model_path` adds `"text_model": true | false`'),
                           ("roles/director.md", "and `output_script`, for which there is no template) run as given"),
                           ("roles/intake.md", "`output_script` (`task_definition.md` §1.1): the user's own test that compares the outputs"),
                           ("roles/intake.md", "Ask for it when the request names none, and offer nothing in its place"),
                           ("roles/intake.md", "Never ask it of a model that answers text questions"),
                           ("roles/intake.md", "G2 compares its outputs with the task's `output_script`"),
                           ("roles/perf_engineer.md", "That is the commit G2 measured against, which the ledger names"),
                           ("knowledge/acceptance.md", "is measured by an output comparison in gsm8k's place: the task's own test, its `output_script`"),
                           ("knowledge/ci_triage.md", "is measured by the task's own output comparison in gsm8k's place (`output_script`"),
                           ("knowledge/issue_triage.md", "the task's own output comparison stands in gsm8k's place (`output_script`"),
                           ("knowledge/pr_playbook.md", "for a model that answers no text questions, what the task's own test compared in their place"),
                           ("templates/task_definition.md", "**`output_script`** is the task's own test of the outputs of a model that answers no text questions"),
                           ("templates/task_definition.md", "With `BASE_DIR` set, the directory its run on the baseline wrote to, it compares its outputs with those"),
                           ("templates/task_definition.md", "exits non-zero when one differs by more than it tolerates"),
                           ("templates/task_definition.md", "It has no template for one, and writes none")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        for path in ("roles/verify_engineer.md", "roles/intake.md", "knowledge/acceptance.md", "knowledge/ci_triage.md"):
            for stale in ("What its outputs are worth is the reproduction's or the failing test's to show", "G2 says that gsm8k cannot be put to it",
                          "nor one for a model that answers no text questions"):
                self.assertNotIn(stale, self.flat(path), "%s still leaves such a fix unmeasured" % path)
        # The playbook said that the fix for such a model gives no table: it gives what the comparison showed. Read in
        # the note on accuracy, where the clause stood: the note on speed has a sentence much like it.
        accuracy = [i for i in items("knowledge/pr_playbook.md") if i.startswith("- **Accuracy Tests:**")]
        self.assertEqual(len(accuracy), 1, "knowledge/pr_playbook.md has no note on accuracy tests")
        self.assertNotIn("one for a model that answers no text questions says that instead", accuracy[0],
                         "knowledge/pr_playbook.md still has such a fix say that it changes nothing the server runs")
        self.assertIn("A fix to tests, documentation or CI files alone says that it changes no code the server runs, and gives no table. "
                      "The fix of an accuracy problem in CI", accuracy[0])
        self.assertIn("for a model that answers no text questions, what the task's own test compared in their place", accuracy[0])

    def test_the_task_definition_and_both_readmes_list_the_script(self):
        fields = (ROOT / "templates" / "task_definition.md").read_text(encoding="utf-8")
        row = [line for line in fields.splitlines() if line.startswith("| `%s` |" % self.FIELD)]
        self.assertEqual(len(row), 1, "templates/task_definition.md has no row for the script")
        self.assertEqual(row[0].count("| required for such a model unless `stop_after` ends the run before a fix "), 2,
                         "an issue and a ci task each name it for a model that answers no text questions")
        for name, text, said in (("README.md", EN, ("`BASE_DIR`", "`OUT_DIR`", "InferPilot has no template for it", "once on the base and once on the fix")),
                                 ("README.zh-CN.md", ZH, ("`BASE_DIR`", "`OUT_DIR`", "InferPilot 没有这种脚本的模板", "base 和修复各跑一次"))):
            row = [line for line in text.splitlines() if line.startswith("| `%s` |" % self.FIELD)]
            self.assertEqual(len(row), 1, "%s has no row for the script" % name)
            for words in said:
                self.assertIn(words, row[0], "%s: the output_script row" % name)
        self.assertRegex(EN, r"the question after Setup\s+for the script that compares outputs \(`output_script`\)", "README.md does not list the question")
        self.assertIn("Setup 之后会问比较输出的脚本（`output_script`）", ZH, "README.zh-CN.md does not list the question")


class ModelWordTest(unittest.TestCase):
    """Setup says what the model of a fix is, by its files and the command that serves it, and can take a model that
    answers text questions for one that does not: the run would then ask for an output comparison the model needs
    none of. The user's word (the task's `text_model`) stands in Setup's place, either way, and the question for
    the script offers it; the verify engineer, who launches the model, has the last word."""

    FIELD = "text_model"

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_users_word_stands_in_setups_place(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        keys = re.search(r"const TASK_KEYS = \[(.*?)\];", src, re.S).group(1)
        self.assertIn("'%s'" % self.FIELD, keys, "inferpilot.js does not take the user's word on the model")
        for said, why in (
                # only what the caller gave counts, as a field or as an answer: not what the Intake read into a request
                ("const MODEL_WORD = callersModelWord(RAW);", "the word is read from somewhere else than the caller's arguments"),
                ("const callersModelWord = (raw) => (modelWord(raw.text_model) === null ? modelWord(asObject(raw.answers).text_model)\n"
                 "  : modelWord(raw.text_model));", "the word is read from somewhere else than the caller's field or answer"),
                # a word is a boolean or a string: a list or an object that reads "true" as a string is not one
                ("  const said = typeof v === 'boolean' || typeof v === 'string' ? String(v).trim().toLowerCase() : '';\n"
                 "  return said === 'true' ? true : said === 'false' ? false : null;",
                 "a value that is neither true nor false, or no word at all, is read as one of them"),
                ("if (BEFORE_A_FIX[mode] && a.text_model != null && a.text_model !== '' && modelWord(a.text_model) === null) {",
                 "a value that is neither is not asked about, and Setup's word stands without a word of it"),
                # only the caller gives the word: not the Intake's definition, not a task a scan offers
                ("pick(res.task_def, TASK_KEYS.filter((k) => k !== 'text_model'))", "the Intake's reading of the model goes into the run's record"),
                (".filter(([k]) => k !== 'text_model' && !(k === 'apply_prs' && ['ci', 'issue'].includes(String(def.mode).trim().toLowerCase()))));",
                 "a scan says what a model is in the user's place"),
                # nor does the Intake ask against it
                ("    .filter((q) => !(callersModelWord(raw) === true && q && q.field === 'output_script'));",
                 "an Intake that takes the model for the wrong kind stops the run before Setup hears the user's word"),
                # on the word alone no comparison was asked for: the round is accepted only with gsm8k's result
                ("  wordAgainstSetup = !!BEFORE_A_FIX[MODE] && MODEL_WORD === true && !setupSays;", "the run does not know that the word stands against Setup's"),
                # whoever launches the model says which it is: the verify engineer is told while the word is unconfirmed
                ("  if (wordAgainstSetup) C.text_model_unconfirmed = true;", "the verify engineer is not told that the user's word stands "
                                                                              "against Setup's"),
                ("    if (typeof v.text_model === 'boolean') delete C.text_model_unconfirmed;", "the verify engineer's word on the model settles "
                                                                                                 "nothing"),
                # a round is accepted only once one has said it, and with a G2 that ran; no scores are read out of prose
                ("    const ranG2 = !!compared && !/^(not[ _-]?run|skip)/i.test(compared);", "a G2 that did not run counts as gsm8k's result"),
                ("    if (C.server_code_changed && wordAgainstSetup && C.text_model !== false && (v.all_pass === true || (failures.length && !blocking.length))\n"
                 "      && (C.text_model_unconfirmed || !ranG2)) {\n      await refused();",
                 "a fix is accepted on the user's word alone, with neither gsm8k nor a comparison behind it, or the round refused for it is "
                 "not asked what it left running"),
                # a word this run's Verify disproved is not handed to a follow-up on the same model
                ("    const disproved = MODEL_WORD !== null && typeof C.text_model === 'boolean' && C.text_model !== MODEL_WORD;",
                 "a follow-up carries a word on the model that Verify disproved"),
                ("      && !(disproved && k === 'text_model')));", "a follow-up carries a word on the model that Verify disproved"),
                # Setup is given the caller's word with the task, for its record of the run's inputs
                ("  if (BEFORE_A_FIX[MODE] && MODEL_WORD !== null) C.text_model = MODEL_WORD;\n  const s = await call('director', 'setup',",
                 "Setup does not get the caller's word, and its record of the task's inputs lacks it"),
                ("R.questions = MODEL_WORD === null ? [lacking, MODEL_ASK()] : [lacking];", "the question for the script does not offer the correction"),
                ("if (outputs && MODEL_WORD === null) R.questions.push(MODEL_ASK());",
                 "a run whose stop before the fix was lifted is not offered the correction"),
                ("if (MODEL_WORD === null) FIX_NEEDS.output_script += ', or say that the model answers text questions after all (text_model)';",
                 "the result does not say that there is another answer"),
                # the verify engineer still has the last word
                ("if (BEFORE_A_FIX[MODE] && typeof v.text_model === 'boolean') C.text_model = v.text_model;", "the user's word outlasts the server's")):
            self.assertIn(said, src, why)
        intake = re.search(r"const TASK_DEF = S\(\{(.*?)\n\}\);", src, re.S).group(1)
        self.assertNotIn("text_model", intake, "the Intake can return a word that is the user's to give")
        # the tool description names the field, next to the script it can stand in for
        use = re.search(r"\n  whenToUse: '(.*)',\n", src).group(1)
        self.assertIn("args.text_model (issue, ci: true or false, the user\\'s word on whether the model answers text questions, where Setup "
                      "took it for the wrong kind; with true G2 runs gsm8k on it and no output_script is asked for)", use,
                      "inferpilot.js's whenToUse does not tell the caller of the word")

    def test_the_documents_say_it(self):
        for path, said in (
                ("templates/task_definition.md", "**`text_model`** is your word on what the model is"),
                ("templates/task_definition.md", "the question for the script comes with a second one, and `text_model: true` answers it"),
                ("templates/task_definition.md", "Your word stands in Setup's place until a server is up: the verify engineer, who launches the "
                                                 "model, has the last word either way"),
                ("knowledge/validation_doctrine.md", "Setup judges by the model's files and the command that serves it, and can be wrong"),
                ("knowledge/validation_doctrine.md", "the user's word (`text_model`) stands in Setup's place, either way"),
                ("roles/intake.md", "`text_model` is the user's word on what the model is"),
                ("roles/intake.md", "Never set it yourself, from the request's wording or the model's name"),
                ("roles/intake.md", "InferPilot reads it only where the caller gave it, and takes none from the definition you return"),
                ("roles/intake.md", "With `text_model: true` in `given` or `answers`, ask for no `output_script`, whatever you make of the "
                                    "model's files"),
                ("roles/verify_engineer.md", "You are told so with `text_model_unconfirmed`: nobody who launched the model has said yet which "
                                             "it is"),
                ("roles/verify_engineer.md", "say `text_model` in your answer as the server showed it, `true` or `false`"),
                # the confirmation follows the round's order: the fix's own gate first, and no launch for a fix that has no G2
                ("roles/verify_engineer.md", "That changes nothing in the order of the round: the fix's own gate runs first, and nothing is "
                                             "launched for G2 before it has passed and the diff has shown that G2 runs"),
                ("roles/verify_engineer.md", "Where G2 runs, find out on the first server you launch for it, before gsm8k is put to it"),
                ("roles/verify_engineer.md", "A fix that changes no code the server runs has no G2 and launches nothing for this: leave the "
                                             "field out there"),
                ("roles/verify_engineer.md", "Where G2 runs, InferPilot accepts no round until one has said `text_model`, and G2 has to be "
                                             "reported: not left out, not `not run`, not `skipped`"),
                ("roles/verify_engineer.md", "Once you have said `true`, the fix is one for a text model like any other"),
                ("templates/task_definition.md", "Nor does a fix pass on your word alone: where it stands against Setup's, a round is accepted "
                                                 "only once the verify engineer has said the same of the model on its server, and with gsm8k's "
                                                 "result"),
                ("roles/director.md", "A branch of that name can also be left by a run of the task on another definition, which step 1 does "
                                      "not match: the run that asked a question this one answers (a model, a script, `text_model`)"),
                ("roles/director.md", "refresh its bundle and rename it in the same way, so that `checkout -b` never meets it and nothing of it "
                                      "is lost"),
                ("roles/director.md", "It is among your inputs then, like any field of the task: record it in `RUN_DIR/run.json` with the rest, so "
                                      "that a retry of the task is matched on it too, and judge the model as if it were not there"),
                ("templates/task_definition.md", "The word is `true` or `false`, as a boolean or as that word; anything else is asked about"),
                ("templates/task_definition.md", "what the Intake reads into a request, or a scan writes for a task it offers, is not taken for it"),
                ("knowledge/validation_doctrine.md", "a round on the user's word that the model answers text questions is accepted only once "
                                                     "a round has said the same of the server, and with gsm8k's result on it"),
                ("roles/director.md", "Say what you find also where the task gives `text_model`"),
                ("README.md", "`issue` and `ci`: your word on what the model is, where Setup's is wrong"),
                ("README.zh-CN.md", "Setup 把模型判断错了时，由你来说它是哪一类")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        fields = (ROOT / "templates" / "task_definition.md").read_text(encoding="utf-8")
        row = [line for line in fields.splitlines() if line.startswith("| `%s` |" % self.FIELD)]
        self.assertEqual(len(row), 1, "templates/task_definition.md has no row for the user's word on the model")
        for readme in ("README.md", "README.zh-CN.md"):
            text = (ROOT / readme).read_text(encoding="utf-8")
            self.assertEqual(len([line for line in text.splitlines() if line.startswith("| `%s` |" % self.FIELD)]), 1, "%s has no row for it" % readme)


class FixPerformanceTest(unittest.TestCase):
    """The fix of an issue or of a CI failure is measured for speed as it is for accuracy, and on the same condition
    (knowledge/validation_doctrine.md, G5 for a fix): when it changes code the server runs, it is no slower than the
    base on the task's client. A performance problem is measured whatever its fix changes: its number comes back.
    So such a task names its client unless it stops before the fix, and the roles and documents say so."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_an_issue_or_a_ci_task_that_can_reach_a_fix_names_its_client(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("if ((g3 || fixes) && !a.client_script) {\n", src, "a fix G5 will measure may start without a client")
        self.assertIn("if ((g3 || fixes) && gaps.length) {\n    ask('workload',", src,
                      "InferPilot's client would measure a fix on lengths or a concurrency nobody chose")
        self.assertIn("const FIX_NEEDS = { model_path: 'the model', client_script: 'the client', "
                      "workload: \"the whole workload of InferPilot's client\" };", src,
                      "a run that reaches its fix without a client is not asked for one")
        # Intake asks nothing about the template's workload of a task that stops before its fix: where that stop
        # is lifted, the fix must not be measured on what Setup rendered from a part of a workload.
        self.assertIn("  const gaps = isTemplate(A.client_script) ? templateLoadGaps(A) : [];\n  if (gaps.length) lacks.push('workload');\n",
                      src, "a fix can start on InferPilot's client with lengths or a concurrency nobody chose")
        self.assertIn("const partial = R.questions.some((q) => q.field === 'workload') && A.workload ? { workload: '' } : {};\n"
                      "    out.rerun_with = { ...partial, answers:", src,
                      "the part of a workload the task gave wins over the answer on the next run")
        self.assertIn("Where the control file lifts that stop, the run asks before any code changes for what the fix lacks: the "
                      "model, the client, and of a task that names InferPilot's client all the same, what its `workload` leaves out.",
                      self.flat("templates/task_definition.md"))
        for mode in ("issue", "ci"):
            for table in ("ROUTES", "STOP_PHASES"):
                body = re.search(r"const %s = \{(.*?)\n\};" % table, src, re.S).group(1)
                phases = re.findall(r"'(\w+)'", re.search(r"\n  %s: \[(.*?)\]," % mode, body).group(1))
                self.assertEqual(phases[phases.index("Verify"):phases.index("Review") + 1], ["Verify", "Performance", "Review"],
                                 "%s: %s has no Performance between Verify and Review" % (table, mode))
        use = re.search(r"\n  whenToUse: '(.*)',\n", src).group(1)
        self.assertIn("args.client_script (required for feature and perf, where G5 measures every change, and for an issue or a ci "
                      "task that can reach a fix", use)
        self.assertNotIn("for a feature with a workload", use, "whenToUse still gives the client's old rule")
        fields = (ROOT / "templates" / "task_definition.md").read_text(encoding="utf-8")
        row = [line for line in fields.splitlines() if line.startswith("| `client_script` |")]
        self.assertEqual(len(row), 1)
        self.assertIn("| required unless `stop_after` ends the run before a fix: G5 measures the fix on it; with `stress` on, "
                      "required either way | as for an issue |", row[0], "templates/task_definition.md: an issue's and a ci task's client")
        for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
            row = [line for line in text.splitlines() if line.startswith("| `client_script` |")]
            self.assertEqual(len(row), 1, name)
            for said in ("`issue`", "`ci`", "`stop_after`", "G5"):
                self.assertIn(said, row[0], "%s: the client_script row" % name)
            self.assertRegex(text, r"a model or a client, when an issue or a ci run reaches its\s+fix without\s+one"
                             r"|走到修复却还没有模型或 client", "%s does not list the question" % name)

    def test_a_fix_is_measured_when_it_changes_code_the_server_runs_and_a_performance_problem_always(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for said, why in (
                ("const NOT_MEASURED = 'not run: no code the server runs changed';", "the run record does not say why G5 was not run"),
                ("const unmeasured = (when) => when === 'fix' && C.server_code_changed === false;",
                 "a fix is left unmeasured on anything but the verify engineer's word about its diff"),
                ("if (BEFORE_A_FIX[MODE]) C.server_code_changed = v.server_code_changed !== false;",
                 "what the last Verify round says of the diff does not reach Performance, or a round that says nothing leaves a fix unmeasured"),
                ("const issueClaim = perfIssue ? String(rep.perf_claim || '').trim() : NO_SLOWER;\n  const runPerf = perfIssue ? true : 'fix';",
                 "an issue's fix is not measured on the right claim"),
                ("const ciClaim = perfFailure ? String(cl.perf_claim || '').trim() : NO_SLOWER;", "a ci fix is not measured on the right claim"),
                ("ciClaim, perfFailure ? true : 'fix');", "a performance failure is not measured whatever its fix changes"),
                ("const unjudged = trusted && BEFORE_A_FIX[MODE] && claim === NO_SLOWER ? String(p.no_baseline || '').trim() : '';",
                 "no baseline excuses more than a fix that claims no gain")):
            self.assertIn(said, src, why)
        for schema, field in (("VERIFY", "server_code_changed: bool,"), ("CLASSIFY", "performance: bool,"), ("CLASSIFY", "perf_claim: str,"),
                              ("PERF", "no_baseline: str,")):
            body = re.search(r"\nconst %s = S\(\{(.*?)\n\}, \[" % schema, src, re.S).group(1)
            self.assertIn(field, body, "%s does not take %s" % (schema, field))
        note = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **G5 for a fix.**")]
        self.assertEqual(len(note), 1, "knowledge/validation_doctrine.md does not say how a fix is measured for speed")
        for said in ("when it changes anything but tests, documentation and CI files", "no slower than the base beyond the noise band",
                     "One diff decides both gates", "has no G5 either", "the last commit that served it", "where G2 did not run, the one the triage record names",
                     "reported and not judged", "names its client as it names its model",
                     "no template is offered for it", "A performance problem is measured whatever its fix changes",
                     "a CI failure on a number its test measures", "A threshold moved in a test restores nothing",
                     "stops the task at Performance for a human, and nothing is rolled back"):
            self.assertIn(said, note[0])
        for path, said in (("roles/verify_engineer.md", 'and the answer `"server_code_changed": false`'),
                           ("roles/verify_engineer.md", "That one diff decides G5 as well"),
                           ("roles/verify_engineer.md", "Read the diff in every round"),
                           ("roles/perf_engineer.md", "**A fix (issue, ci) has no baseline from Setup:** measure both arms yourself"),
                           ("roles/perf_engineer.md", "the baseline is the last commit that served it, in a throwaway worktree. That "
                                                      "is the commit G2 measured against, which the ledger names"),
                           ("roles/perf_engineer.md", "Where G2 measured none, the commit is still known: take it from the triage record"),
                           ("roles/perf_engineer.md", "Only where the run knows no such commit, measure the fix alone"),
                           ("roles/perf_engineer.md", "return `no_baseline` with the reason"),
                           ("roles/perf_engineer.md", "**A performance problem is measured where it showed:**"),
                           ("roles/perf_engineer.md", "a feature or a fix that is slower does not"),
                           ("roles/ci_guardian.md", "`performance`: true when the test fails on a number it measures"),
                           ("roles/ci_guardian.md", "Without one the task stops here"),
                           ("roles/issue_triager.md", "`performance` makes the reported number the claim G5 judges the fix on, whatever the "
                                                      "fix changes"),
                           ("roles/director.md", "Nor does its speed (*G5 for a fix*): the performance engineer measures both arms after "
                                                 "Verify"),
                           ("roles/director.md", "for the G2 and the G5 of a fix whose baseline was measured on another commit"),
                           ("roles/intake.md", "An issue or a ci task needs a client too, unless `stop_after` ends the run before a fix"),
                           ("roles/intake.md", "offer no `template` for it"),
                           ("roles/reviewer.md", "`server_code_changed` false means the run measured neither its accuracy nor its speed"),
                           ("templates/task_definition.md", "So does an issue or a ci task that can reach a fix"),
                           ("templates/task_definition.md", "G2 and G5 then serve the fix of a task that has a `model_path` with "
                                                            "`server.sh`"),
                           ("templates/ci_triage.md", "| performance problem: yes / no |"),
                           ("templates/ci_triage.md", "for a performance problem the number the fix restores, whatever it changes"),
                           ("templates/issue_triage.md", "its speed on the task's client against the same commit (G5)"),
                           ("templates/validation_report.md", "for the G2 and the G5 of a fix"),
                           ("templates/validation_report.md", "`not run: no code the server runs changed`, and no table"),
                           ("knowledge/acceptance.md", "**A fix** (issue, ci) is measured too when it changes anything but tests, documentation "
                                                       "and CI files, on the task's `client_script`"),
                           ("knowledge/acceptance.md", "always when the failure is a performance problem: the number its test measures comes "
                                                       "back"),
                           ("knowledge/perf_evaluation.md", "The fix of an issue or of a CI failure is measured the same way when it changes "
                                                            "code the server runs"),
                           ("knowledge/issue_triage.md", "Such a fix is measured for speed as well (G5 for a fix"),
                           ("knowledge/ci_triage.md", "Such a fix is measured for speed as well (G5 for a fix"),
                           ("knowledge/ci_triage.md", "**A failure on a number is a performance problem,** whatever its class"),
                           ("knowledge/pr_playbook.md", "So does a fix that changes anything but tests, documentation and CI files, the fix next "
                                                         "to the base"),
                           ("knowledge/dev_methodology.md", "nor is a fix that changes code the server runs slower than the base")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
            modes = [line for line in text.splitlines() if re.match(r"\| `(issue|ci)` \|", line) and "Setup →" in line]
            self.assertEqual(len(modes), 2, name)
            for line in modes:
                self.assertRegex(line, r"Verify → Performance[ （(]", "%s: a fix's Performance phase, and when it is skipped" % name)
            self.assertRegex(text, r"its number must come back, whatever the fix changes|掉下去的数值都必须回来", name)


class CiAccuracyProblemTest(unittest.TestCase):
    """A CI failure on a score its test measures is an accuracy problem, as one on a speed number is a
    performance problem (knowledge/validation_doctrine.md, G2 for an accuracy problem in CI). It is fixed when
    the score comes back: G2 measures it whatever the fix changes, and a threshold moved in the test restores
    nothing."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_reports_row_for_the_claim_holds_a_base_score_that_counts(self):
        # The row itself, cell by cell: a sentence elsewhere in the template would not make the column right. The
        # same-pattern column holds the base's score as this run's verify engineer measured it, never "the score
        # that fell", which reads as the failed job's: another commit's, on another machine.
        lines = (ROOT / "templates/validation_report.md").read_text(encoding="utf-8").splitlines()
        at = [i for i, line in enumerate(lines) if line.startswith("| accuracy claim (a CI failure on a score its test measures) |")]
        self.assertEqual(len(at), 1, "one row for the accuracy claim")
        # The row's own table is the run of table lines it stands in: a blank line above the row would start
        # another table, without these headings. Its headings are read whole, so that each cell is under its own.
        top = at[0]
        while top > 0 and lines[top - 1].startswith("|"):
            top -= 1
        self.assertEqual(lines[top], "| Gate | Suite | Baseline (same pattern) | Feature | Verdict | Artifact |",
                         "the claim's row stands in the table of the correctness gates, under these headings in this order")
        self.assertEqual(lines[top + 1].replace(" ", ""), "|---|---|---|---|---|---|", "and that table has six columns")
        self.assertGreater(at[0], top + 1, "the row comes after the headings")
        cells = [c.strip() for c in lines[at[0]].strip().strip("|").split("|")]
        self.assertEqual(len(cells), 6, "Gate | Suite | Baseline (same pattern) | Feature | Verdict | Artifact")
        suite, baseline, feature = cells[1], cells[2], cells[3]
        self.assertIn("the failing test's own measurement, as the test stood at the base", suite)
        for said in ("the score on the base by that measurement, as the verify engineer measured it in this run on this machine "
                     "(the commit, each run's score), or `not measured`",
                     # the column holds a number that counts: Classify's runs are the reproduction, named apart
                     "only the test, the verify and the performance engineer produce numbers that count (`guardrails.md` §3)",
                     "Classify's runs reproduce the failure and are named apart as that, each with its commit: the task worktree is at "
                     "the base, and main only where the task began on that commit",
                     "Never the failed job's own score, which is another commit's on another machine: that one is named apart too, with "
                     "its commit and its lane"):
            self.assertIn(said, baseline, "the same-pattern cell does not say it")
        self.assertNotIn("the score that fell", baseline)
        self.assertEqual(feature, "the score restored, and the claim")

    def test_the_run_takes_the_score_from_classify_and_accepts_no_round_without_g2(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        body = re.search(r"\nconst CLASSIFY = S\(\{(.*?)\n\}, \[", src, re.S).group(1)
        for field in ("accuracy: bool,", "accuracy_claim: str,"):
            self.assertIn(field, body, "CLASSIFY does not take %s" % field)
        for said, why in (
                ("const accClaim = accFailure ? String(cl.accuracy_claim || '').trim() : '';", "the score to restore is not read"),
                ("if (!handOver && accFailure && !accClaim) {", "an accuracy failure goes on without the score its fix must restore"),
                ("if (!handOver && accClaim) C.accuracy_claim = accClaim;", "the claim does not reach the verify engineer"),
                ("const claimGate = String((v.gates || {}).accuracy_claim || '').trim();",
                 "the score to restore is read from G2, which also holds gsm8k against the base"),
                ("if (C.accuracy_claim && (v.all_pass === true || (failures.length && !blocking.length)) && !/^pass\\b/i.test(claimGate)) {",
                 "a round is accepted without the score's pass: both ways a round is accepted are held to it, and only \"pass\" is one"),
                ("const ownGates = [...(extraGates || []).map((g) => g.gate), ...(C.accuracy_claim ? ['accuracy_claim'] : [])];",
                 "the fix's own gates are not told from the others"),
                ("const mine = own(blocking).map((f) => f.gate);", "a gate of the fix's own that fails on the base becomes a known issue")):
            self.assertIn(said, src, why)
        # The check sits before the line that accepts a round, whichever way it is accepted; and what the task is
        # there to fix is never recorded as a known issue, which the next round would excuse.
        self.assertLess(src.index("if (C.accuracy_claim && (v.all_pass === true"), src.index("note('Verify', 'pass',"))
        self.assertLess(src.index("const mine = own(blocking).map((f) => f.gate);"), src.index("if (inv.known_issue) R.known_issues.push(inv.known_issue);"))

    def test_the_bullet_is_a_bullet_of_its_step(self):
        role = (ROOT / "roles" / "verify_engineer.md").read_text(encoding="utf-8").splitlines()
        line = [l for l in role if "**An accuracy problem is measured where it showed, whatever the fix changes.**" in l]
        self.assertEqual(len(line), 1)
        self.assertTrue(line[0].startswith("   - **An accuracy problem"), "the bullet is not indented as its siblings in step 2: %r" % line[0][:40])

    def test_the_documents_say_what_is_measured(self):
        note = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **G2 for an accuracy problem in CI.**")]
        self.assertEqual(len(note), 1, "knowledge/validation_doctrine.md does not say how a CI accuracy problem is judged")
        for said in ("A CI failure on a score its test measures", "It is fixed when the score comes back, so the score is the claim",
                     "`accuracy_claim`: the set, the model and the value", "with the failing test's own measurement, whatever the fix changes",
                     "G2 reads the score, not the assertion", "a threshold moved in a test restores nothing",
                     "No known issue excuses it: the base scores low as well",
                     "It is reported under its own name (`accuracy_claim`), apart from gsm8k against the base",
                     "That measurement is the base's: the set, the number of questions, the model and the sampling settings as the test has "
                     "them before the fix",
                     "nor do fewer questions or another sampling",
                     "The pull request shows the score that fell and the score restored, whatever the fix changes",
                     "cannot stand in for it",
                     "that is a human's to say"):
            self.assertIn(said, note[0])
        for path, said in (
                ("knowledge/ci_triage.md", "**A failure on a score is an accuracy problem,** whatever its class"),
                ("knowledge/ci_triage.md", "a lower threshold in the test is not a fix"),
                ("roles/ci_guardian.md", "`accuracy`: true when the test fails on a score it measures"),
                ("roles/ci_guardian.md", '"accuracy": false, "accuracy_claim": "<accuracy failures only>"'),
                ("roles/verify_engineer.md", "**An accuracy problem is measured where it showed, whatever the fix changes.**"),
                ("roles/verify_engineer.md", "read the score it measures, not whether its assertion passes"),
                ("roles/verify_engineer.md", "Report the score in `gates` under its own name, apart from G2's gsm8k against the base"),
                ("roles/verify_engineer.md", '`"accuracy_claim": "pass 0.936, the claim is 0.93 (the test\'s GSM8K, 200 q, as at the base)"`'),
                ("roles/verify_engineer.md", "with `pass` only for a score at the claim or above by that measurement"),
                ("roles/verify_engineer.md", "Never leave the gate out, and never report it `not run`: the run accepts no round without its `pass`"),
                # the measurement is the base's: a fix can change what is measured as easily as the threshold
                ("roles/verify_engineer.md", "The measurement is the base's: the set, the number of questions, the model and the sampling settings as the "
                                             "test has them at `<base>`"),
                ("roles/verify_engineer.md", "What is kept from the base is everything that decides the score, wherever it lives"),
                ("roles/verify_engineer.md", "What is kept from the fix is its framework code and how it launches the server"),
                ("roles/verify_engineer.md", "run the base's measurement against the fix's server"),
                ("roles/verify_engineer.md", "nor do fewer questions or another sampling"),
                ("roles/verify_engineer.md", "A fix that changes the measurement is a human's to accept, whether or not it says that the old "
                                             "one was wrong"),
                ("roles/verify_engineer.md", "wherever the fix's measurement differs from the base's (another set, number of questions, model or "
                                             "sampling), measure both ways and give both scores, in `gates` and in the ledger"),
                ("knowledge/validation_doctrine.md", "Both are measured whenever the fix changes the measurement, whether or not it says that the old "
                                                     "one was wrong"),
                # a failing test that still fails ends the round, and the scores are given all the same: whoever decides next needs them
                ("roles/verify_engineer.md", "A `failing_test` that still fails with the fix ends the round (step 2) and stays its blocking failure, "
                                             "and the gates after it stay `not run`; this measurement is not one of them"),
                ("roles/verify_engineer.md", "before you return, give the score the fix reached, both ways where the fix changes the measurement, in "
                                             "`gates`, in the ledger and as that failure's `evidence`"),
                ("roles/verify_engineer.md", '`"accuracy_claim": "fail 0.871 by the base\'s measurement (200 q), 0.902 by the fix\'s (500 q); the claim '
                                             'is 0.93"`'),
                ("roles/verify_engineer.md", "Only where there is no score to read (the server does not start with the fix, the test stops before it "
                                             "measures) say that in its place"),
                ("knowledge/validation_doctrine.md", "A fix with which the test still fails is measured all the same, both ways where it changes the "
                                                     "measurement"),
                # a gate of the fix's own that still fails is the fix's failure, never the baseline's bug
                ("roles/investigator.md", "Never for a gate of the fix's own, in an issue or a ci task: `issue_repro`, `regrade_repro`, "
                                          "`failing_test`, `accuracy_claim`"),
                # the gate of the fix's own that an integrated kernel breaks is still that kernel's
                ("roles/investigator.md", "`kernel_regression` (below) stays the verdict for such a gate too, where it passes again with an "
                                          "integrated kernel reverted"),
                ("roles/investigator.md", "that kernel goes back to its back end, and you plan no repair in its place"),
                ("roles/investigator.md", "Return `fix_needed` with the repair when you can explain what the fix misses, and `inconclusive` when you "
                                          "cannot"),
                ("roles/investigator.md", "InferPilot stops the run on `baseline_bug` for such a gate, and records no known issue"),
                ("knowledge/validation_doctrine.md", "One failure is never the baseline's to keep: the one a fix is there to fix"),
                # the restored score is shown to whoever merges, also for a fix to the test alone
                ("knowledge/pr_playbook.md", "shows the score that fell and the score it restores, whatever it changes, a fix to the test alone included"),
                ("templates/validation_report.md", "| accuracy claim (a CI failure on a score its test measures) |"),
                ("roles/verify_engineer.md", "Step 4 excuses nothing here"),
                ("roles/verify_engineer.md", "no entry of `known_issues` makes a score below the claim pass, or fail without blocking"),
                ("roles/reviewer.md", "the `accuracy_claim` entry of the last Verify round in `RUN_DIR/experiment_ledger.md`, not G2's gsm8k against "
                                      "the base"),
                ("roles/reviewer.md", "Check in the diff whether the test still measures what it measured"),
                ("roles/reviewer.md", "A score below the claim by the base's measurement, or a threshold lowered in the test with no score at the claim, "
                                      "is hack C1"),
                ("roles/reviewer.md", "whether the measurement is to change is a human's to say, so the verdict is `blocked` with both scores"),
                ("roles/reviewer.md", "is hack C1, whatever the base scores and whatever the fix changes"),
                ("knowledge/ci_triage.md", "An accuracy problem (§2) is measured whatever its fix changes, a fix to the test alone included"),
                ("knowledge/acceptance.md", "**An accuracy problem in CI** (a test that fails on a score it measures, not on an error)"),
                ("knowledge/acceptance.md", "A failure that is itself one of accuracy or of performance is measured whatever its fix changes"),
                ("templates/ci_triage.md", "for an accuracy problem the score the fix restores"),
                ("templates/ci_triage.md", "| accuracy problem: yes / no |")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)


class FeaturePerformanceTest(unittest.TestCase):
    """G5 is part of every feature (knowledge/validation_doctrine.md, G5 for a feature): whoever reviews a new
    feature asks what it does to accuracy and to speed, so it is measured against the baseline whether it claims
    a gain or not. With a claim the gain shows; without one, or on InferPilot's client, the feature is no slower
    than the baseline. So a feature names its client as a perf task does, and the roles and documents say so."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_every_feature_names_the_client_g5_measures_it_with(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("if ((mode === 'perf' || mode === 'feature') && !a.client_script) {\n", src,
                      "a feature without a workload starts without a client, and G5 has nothing to measure it with")
        self.assertNotIn("(mode === 'feature' && a.workload)", src, "a feature's client still depends on its having a workload")
        self.assertIn("const gaps = isTemplate(a.client_script) ? templateLoadGaps(a) : [];", src)
        self.assertIn("if ((mode === 'feature' || (mode === 'perf' && a.workload)) && gaps.length) {\n    ask('workload',", src,
                      "InferPilot's client would measure a task on lengths or a concurrency nobody chose")
        fields = (ROOT / "templates" / "task_definition.md").read_text(encoding="utf-8")
        row = [line for line in fields.splitlines() if line.startswith("| `client_script` |")]
        self.assertEqual(len(row), 1)
        self.assertIn("| required: G5 measures every feature |", row[0], "templates/task_definition.md: a feature's client")
        workload = [line for line in fields.splitlines() if line.startswith("| `workload` |")]
        self.assertIn("required with `client_script: template`", workload[0])
        for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
            row = [line for line in text.splitlines() if line.startswith("| `client_script` |")]
            self.assertEqual(len(row), 1, name)
            self.assertRegex(row[0], r"required for `feature` and `perf`|`feature` 和 `perf` 必填", "%s: the client_script row" % name)
            self.assertNotRegex(row[0], r"a feature with a `workload`|给了 `workload` 的 feature", name)

    def test_the_whole_of_the_load_inferpilots_client_runs_is_the_tasks(self):
        """A workload that names a part of it would leave the rest to the feature's source or to the template: the
        three the check asks of the task are the ones scripts/harness.py takes from a workload."""
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        harness = (ROOT / "scripts" / "harness.py").read_text(encoding="utf-8")
        takes = dict(re.findall(r'"(\w+)": "(\w+)"', re.search(r"^WORKLOAD = \{(.*?)\}$", harness, re.M).group(1)))
        ours = re.search(r"\nconst TEMPLATE_LOAD = \{(.*?)\};\n", src)
        self.assertIsNotNone(ours, "inferpilot.js does not say what a task that takes the client template gives")
        self.assertEqual(dict(re.findall(r"(\w+): \['(\w+)'", ours.group(1))), takes,
                         "inferpilot.js asks for other dimensions than scripts/harness.py takes from a workload")
        self.assertIn("function templateLoadGaps(a) {", src)
        for path, said in (("templates/task_definition.md", "gives the whole of that workload, both lengths and the concurrency (in "
                                                            "`workload`, or in `harness`), and is asked for what it leaves out"),
                           ("roles/intake.md", "a task that takes the template gives the whole `workload` it runs: both lengths and "
                                               "the concurrency")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_feature_without_a_claimed_gain_is_judged_as_no_slower_than_the_baseline(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("const NO_SLOWER = \"no gain is claimed: no slower than the baseline beyond the noise band, on the run's client\";",
                      src)
        self.assertIn("const ours = fallback || isTemplate(A.client_script);\n"
                      "  const claimOf = (c, cost) => (ours && cost !== true ? '' : String(c || '').trim()) || NO_SLOWER;",
                      src, "a feature without a claimed gain, or on InferPilot's client, is measured and nothing is judged")
        self.assertEqual(src.count("claimOf("), 3, "the first run and the resumed ones read the claim the same way")
        for call in ("claimOf(spec.perf_claim, spec.perf_cost)", "claimOf(approved.perf_claim, approved.perf_cost)",
                     "claimOf(restored, rs.perf_cost)"):
            self.assertIn(call, src, "a cost the user stated is lost on the way to Performance")
        self.assertEqual(src.count("perf_cost: bool,"), 2,
                         "the spec and the approved design both say whether the claim is a cost the user stated")
        self.assertIn("  perf_cost: { type: ['boolean', 'null'] }, // feature: the claim is a cost the user stated, as its spec says; null: it does not say\n",
                      src, "a run resumed from Verify says whether the claim is a cost, or that its spec does not say")
        self.assertIn("`perf_cost` (`feature`): `true` when that claim is a cost the user stated",
                      " ".join((ROOT / "roles" / "director.md").read_text(encoding="utf-8").split()),
                      "a run resumed from Verify is not told to restore whether its claim is a cost")
        note = [i for i in items("knowledge/validation_doctrine.md") if i.startswith("- **G5 for a feature.**")]
        self.assertEqual(len(note), 1, "knowledge/validation_doctrine.md does not say that every feature is measured")
        for said in ("Every feature is measured against the baseline, whether it claims a gain or not",
                     "what it does to accuracy and to speed", "G2 and G5",
                     "One that claims none is no slower than the baseline beyond the noise band",
                     "on which the source's gain is never the claim",
                     "A cost the user states in the request or `goal`", "no role states one for the user",
                     "stops the task at Performance for a human, and nothing is rolled back",
                     "a feature task names its client as it names its server"):
            self.assertIn(said, note[0])
        gates = [line for line in (ROOT / "knowledge" / "validation_doctrine.md").read_text(encoding="utf-8").splitlines()
                 if line.startswith("| G5 performance |")]
        self.assertEqual(len(gates), 1)
        self.assertIn("a change that claims none is no slower there", gates[0])
        for path, said in (("knowledge/acceptance.md", "**Without a claimed gain** a feature is measured all the same"),
                           ("knowledge/acceptance.md", "a feature that claims no gain is no slower when that median lies no further below "
                                                       "the baseline than the noise band"),
                           ("knowledge/perf_evaluation.md", "A feature is measured whether it claims a gain or not"),
                           ("knowledge/perf_evaluation.md", "or a slowdown beyond the noise band where no gain is claimed"),
                           ("knowledge/dev_methodology.md", "a feature that claims none is no slower than the baseline"),
                           ("knowledge/pr_playbook.md", "A feature that claims no gain gives the same table"),
                           ("roles/perf_engineer.md", "that the change is no slower than the baseline beyond the noise band: a feature "
                                                      "that claims no gain or is measured with InferPilot's client"),
                           ("roles/perf_engineer.md", "`no slower than the baseline` is met when the median lies no further below the "
                                                      "baseline than the noise band"),
                           ("roles/perf_engineer.md", "the claim still holds: a gain still beyond the noise band, no slowdown still none"),
                           ("roles/director.md", "**Without a claimed gain there is no gap.**"),
                           ("roles/director.md", "G5 runs either way"),
                           ("roles/director.md", "an empty claim is judged as no slower than the baseline beyond the noise band"),
                           ("roles/director.md", "returned with `perf_cost: true`; never state one yourself"),
                           ("roles/director.md", "It stays the claim on InferPilot's client: only a gain of the source's is never "
                                                 "claimed there"),
                           ("roles/director.md", "`perf`, and every feature: the run's `client_script`, with the task's `workload` "
                                                 "when it gives one, is the fixed benchmark"),
                           ("roles/director.md", "A feature's are recorded whether it claims a gain or not"),
                           ("roles/architect.md", "`perf_claim` and `perf_cost` copied from `RUN_DIR/feature_spec.md`"),
                           ("roles/architect.md", "and `perf_cost` with it: true when the claim is a cost the user stated"),
                           ("knowledge/validation_doctrine.md", "on the user's client and on InferPilot's alike"),
                           ("roles/perf_engineer.md", "A cost the user stated (`at most 5% below the baseline`) is met when the "
                                                      "median lies within that bound"),
                           ("roles/perf_engineer.md", "`RUN_DIR/run.json` in `perf`, in `feature`"),
                           ("templates/feature_spec.md", "a cost the user stated in `goal`: no more than it, on either client"),
                           ("roles/director.md", "the source's gain is never the claim on it: G5 judges there only that the feature is "
                                                 "no slower than the baseline"),
                           ("roles/intake.md", "A feature needs its client as a perf task does, whether it claims a gain or not"),
                           ("templates/task_definition.md", "G5 measures every feature against the baseline with it"),
                           ("templates/task_definition.md", "G5 judges on it only that the feature is no slower than the baseline"),
                           ("templates/feature_spec.md", "no claimed gain, or InferPilot's client: no slower than the baseline beyond the "
                                                         "noise band"),
                           ("templates/validation_report.md", "where none is claimed, no slower than the baseline")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        acceptance = (ROOT / "knowledge" / "acceptance.md").read_text(encoding="utf-8")
        row = [line for line in acceptance.splitlines()
               if line.startswith("| Performance | ") and "when the issue is a performance problem" in line]
        self.assertEqual(len(row), 1, "knowledge/acceptance.md §2 has no Performance row")
        self.assertIn("| Performance | required: the gain the feature claims, or, where it claims none, no slower than the baseline",
                      row[0])
        self.assertNotIn("when the feature claims a gain", row[0], "the profile still leaves a feature's G5 to its claim")
        for path in ("roles/perf_engineer.md", "roles/director.md", "templates/task_definition.md", "knowledge/perf_evaluation.md"):
            self.assertNotRegex(self.flat(path), r"reported, never a claim|reported, never claimed|true when `claim` is empty",
                                "%s still says that nothing is judged without a claimed gain" % path)


BUNDLE = "RUN_DIR/branch.bundle"
SIDE = "refs/inferpilot/restored/<slug>"


def doc_command(path, start):
    """The backquoted command in a role file that begins with `start`, its line breaks undone."""
    text = re.sub(r"\s+", " ", (ROOT / path).read_text())
    m = re.search(r"`(%s[^`]*)`" % re.escape(start), text)
    return m.group(1) if m else None


class EarlierRunStillRunningTest(unittest.TestCase):
    """A run resumed from Verify looks, before its smoke, for what a call that timed out left running: the
    documented command names the processes another runner started, each with its tag, and none of this
    run's."""

    def test_the_documented_command_lists_another_runs_processes_and_none_of_this_runs(self):
        cmd = doc_command("roles/director.md", "for f in $(grep -l -s -z '^INFERPILOT_RUN_TAG='")
        self.assertIsNotNone(cmd, "director.md gives no command that finds what an earlier run left running")
        mine, theirs = "resumed-%d" % os.getpid(), "earlier-%d" % os.getpid()
        procs = [subprocess.Popen(["sleep", "30"], env=dict(os.environ, INFERPILOT_RUN_TAG=tag)) for tag in (mine, theirs)]
        try:
            for proc in procs:
                for _ in range(200):
                    if Path("/proc/%d/cmdline" % proc.pid).read_bytes().startswith(b"sleep"):
                        break
                    time.sleep(0.05)
            out = subprocess.run(["bash", "-c", cmd], env=dict(os.environ, INFERPILOT_RUN_TAG=mine), capture_output=True,
                                 text=True, timeout=60)
            lines = out.stdout.splitlines()
            self.assertIn("/proc/%d INFERPILOT_RUN_TAG=%s" % (procs[1].pid, theirs), lines, out.stderr)
            self.assertEqual([line for line in lines if line.endswith("=" + mine)], [], "a process of this run is listed")
        finally:
            for proc in procs:
                proc.kill()
                proc.wait()
        doc = re.sub(r"\s+", " ", (ROOT / "roles/director.md").read_text())
        self.assertIn("lists the processes a runner other than this run's started, each with its tag", doc)
        self.assertIn("Stop nothing: it may be writing the run's results", doc)

    def test_the_documented_command_lists_what_a_launch_left_running_with_its_log(self):
        """A round that returned nothing may have left what it launched, in a run no runner tagged as well: every
        launch gives its processes its log's path, and the resumed Setup, which has launched nothing yet, lists the
        processes that still have one."""
        cmd = doc_command("roles/director.md", "for f in $(grep -l -s -z '^INFERPILOT_LAUNCH='")
        self.assertIsNotNone(cmd, "director.md gives no command that finds what a run's launches left running")
        with tempfile.TemporaryDirectory() as tmp:
            log, own = str(Path(tmp).resolve() / "logs" / "server_1.log"), str(Path(tmp).resolve() / "logs" / "own.log")
            env = {k: v for k, v in os.environ.items() if k != "INFERPILOT_LAUNCH"}
            procs = [subprocess.Popen(["sleep", "30"], env=dict(env, **extra))
                     for extra in ({"INFERPILOT_LAUNCH": log}, {"NOT_INFERPILOT_LAUNCH": log}, {}, {"INFERPILOT_LAUNCH": own})]
            try:
                for proc in procs:
                    for _ in range(200):
                        if Path("/proc/%d/cmdline" % proc.pid).read_bytes().startswith(b"sleep"):
                            break
                        time.sleep(0.05)
                out = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, timeout=60)
                lines = out.stdout.splitlines()
                self.assertIn("/proc/%d INFERPILOT_LAUNCH=%s" % (procs[0].pid, log), lines, out.stderr)
                self.assertIn("/proc/%d INFERPILOT_LAUNCH=%s" % (procs[3].pid, own), lines, out.stderr)
                for proc, whose in zip(procs[1:3], ("a variable of another name", "a process of no launch")):
                    self.assertEqual([line for line in lines if line.startswith("/proc/%d " % proc.pid)], [], "%s is listed" % whose)
                # a Setup that runs inside a launch itself is not what an earlier run left: its own launch is not listed
                inside = subprocess.run(["bash", "-c", cmd], env=dict(env, INFERPILOT_LAUNCH=own), capture_output=True, text=True,
                                        timeout=60).stdout.splitlines()
                self.assertIn("/proc/%d INFERPILOT_LAUNCH=%s" % (procs[0].pid, log), inside)
                self.assertEqual([line for line in inside if line.endswith("=" + own)], [], "the launch this command runs in is listed")
                procs[0].kill()
                procs[0].wait()
                after = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, timeout=60).stdout.splitlines()
                self.assertEqual([line for line in after if line.endswith("=" + log)], [], "a launch that has ended is still listed")
            finally:
                for proc in procs:
                    proc.kill()
                    proc.wait()
        doc = re.sub(r"\s+", " ", (ROOT / "roles/director.md").read_text())
        self.assertIn("lists the processes of the launches that still run, each with its log", doc)
        self.assertIn("Any process it lists fails this check as well, in a run that was tagged and in one that was not", doc)
        # the launches are marked as the command reads them, and their logs lie where the text says
        # (env_hygiene.md, Servers; scripts/stop_launch.py)
        hygiene = re.sub(r"\s+", " ", (ROOT / "knowledge/env_hygiene.md").read_text())
        self.assertIn('INFERPILOT_LAUNCH="$(realpath <log>)" setsid nohup bash -c', hygiene)
        self.assertIn("under RUN_DIR when the container sees RUN_DIR at that path and under its `/tmp` otherwise", hygiene)
        self.assertIn('MARK = b"INFERPILOT_LAUNCH="', (ROOT / "scripts/stop_launch.py").read_text())



class CiOnMainTest(unittest.TestCase):
    """A red CI job says what one image saw of one commit. Before a ci run classifies or fixes anything, main is
    judged in the environment of the lane that failed (knowledge/ci_triage.md §2): a test that passes there has
    nothing to fix, one this machine cannot run as that lane does is handed over, and only a failure main shows
    there is classified."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_the_run_ends_at_classify_when_main_passes_or_the_lane_cannot_be_matched(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        body = re.search(r"\nconst CLASSIFY = S\(\{(.*?)\n\}, \[(.*?)\]\);", src, re.S)
        self.assertIn("on_main: { type: 'string', enum: ['fails', 'passes', 'not_run'] },", body.group(1))
        self.assertIn("fixed_by: str,", body.group(1))
        self.assertIn("unchecked: str,", body.group(1))
        self.assertNotIn("'failure_class'", body.group(2), "a failure main no longer shows has no class to give")
        self.assertNotIn("'failing_test_cmd'", body.group(2), "nor a command to verify a fix with: the answer would be rejected for lacking it")
        for said, why in (
                ("const onMain = String(cl.on_main || 'fails').trim().toLowerCase();", "an answer without on_main is not a failure of main"),
                ("return finish(fixedBy ? 'fixed_on_main' : 'not_reproduced', 'Classify');", "a test that passes on main still goes on to a fix"),
                ("if (onMain === 'not_run' && !handOver) {", "a lane this machine cannot be is classified from a run elsewhere"),
                ("if (onMain === 'passes' && !handOver) {", "a green rerun here ends a failure of the CI's own as nothing to fix"),
                ("if (unchecked) C.unchecked = R.unchecked = unchecked;", "an exit before the fix loses the part of the task that was not run"),
                ("const unchecked = String(cl.unchecked || '').trim();", "a task of which a part was not run is called resolved"),
                ("inputs({ time_limit_min: minutes(timeoutFor('ci_guardian', 'classify')) }), CLASSIFY);",
                 "the classification is not told its limit, and a large cluster loses its answer to the timeout"),
                ("if (!cl.failure_class) {", "a failure of main without a class goes on to the bisect")):
            self.assertIn(said, src, why)
        order = [src.index(x) for x in ("const onMain = ", "if (!handOver && !failingCmd) {", "const perfFailure = ")]
        self.assertEqual(order, sorted(order), "main is judged before anything only a fix needs is asked for")

    def test_the_documents_say_how_main_is_judged(self):
        for path, said in (
                ("knowledge/ci_triage.md", "**First: does main still fail, on the lane's own image?**"),
                ("knowledge/ci_triage.md", "that lane's newest image, its GPU model and its node count"),
                ("knowledge/ci_triage.md", "the run ends with no fix and no reply"),
                ("knowledge/ci_triage.md", "the lane is supported, so the test or the code has to run on it"),
                ("knowledge/ci_triage.md", "no conclusion is drawn, in either direction"),
                ("knowledge/ci_triage.md", "The newest image is established, not assumed"),
                ("knowledge/ci_triage.md", "for every test of the task on every lane it failed on"),
                ("knowledge/ci_triage.md", "each test run as the job ran it, in the job's order, three times"),
                ("knowledge/ci_triage.md", "is `flaky`, not passing"),
                ("knowledge/ci_triage.md", "sets `stop_after=Classify`: it needs no model and no client"),
                ("roles/ci_guardian.md", "**Which image is the newest is established, not assumed.**"),
                # the variant is the ROCm and the GPU together: the newest tag of the ROCm alone can be the other GPU family's
                ("roles/ci_guardian.md", "The variant is the ROCm and the GPU of the tag together (`rocm720-mi35x`, `rocm724-mi30x`)"),
                ("roles/ci_guardian.md", "the newest tag of the ROCm alone can be the other family's, which this lane never ran"),
                ("roles/ci_guardian.md", "It is the newest tag of the lane's variant and release in the registry"),
                # the image of the lane's latest run is a floor only where that run had the same base
                ("roles/ci_guardian.md", "where the lane's latest run on main had the same base, no older than the one that run pulled, which its "
                                         "log names. A lane whose base has changed since can take an image dated before that one"),
                ("knowledge/ci_triage.md", "and no older than the one the lane's latest run on main pulled where that run had the same base"),
                ("roles/ci_guardian.md", "`python3 <inferpilot_dir>/scripts/latest_image.py --variant <rocm>-<gpu>` names the newest of a variant "
                                         "for a lane that runs the daily sglang image, by the date and whatever the release"),
                # the lane takes the newest date of one base tag (the release too): the newest of the variant can be another release's
                ("roles/ci_guardian.md", "The lane goes by its base tag, the release with the ROCm and the GPU (`v0.5.23-rocm720-mi35x`): the base "
                                         "its workflow passes, or the framework's newest release, and of that exact base the newest date among "
                                         "the days it looks back"),
                ("roles/ci_guardian.md", "sglang's is `<framework_dir>/scripts/ci/amd/amd_ci_start_container.sh`, which looks at today and the six "
                                         "days before"),
                ("roles/ci_guardian.md", "An older release built on a later day, or a release and its `.post1` built on one day, give the two "
                                         "different answers"),
                ("roles/ci_guardian.md", "So ask for the lane's own, with the base as the lane resolves it now and the days its start script looks "
                                         "back: `latest_image.py --base <release>-<rocm>-<gpu> --days 7`"),
                ("roles/ci_guardian.md", "The image of the lane's latest run on main shows the base that run had"),
                # the lane looks back only so many days, then falls back to another release: an older image of the base is not its image
                ("roles/ci_guardian.md", "Where that base has no image of those days (a release cut since the last build, or a base last built "
                                         "before them), an older image of the base is not the lane's: the lane's is what its start script falls "
                                         "back to"),
                ("roles/ci_guardian.md", "sglang's falls back first to a build of the variant's newest date among those days, whatever the "
                                         "release: `--variant <rocm>-<gpu> --days 7` names that date"),
                # several releases on that date: the lane takes the first its own query lists now, not what an earlier run's log shows
                ("roles/ci_guardian.md", "Where more than one release was built on it, the lane takes the one its start script's query lists "
                                         "first: ask the registry as the script does, now, and do not go by the lane's log, which shows an "
                                         "earlier answer"),
                # the script's last branches: a runner's cached image, a fixed tag
                ("roles/ci_guardian.md", "Where those days have no build of the variant either, the script goes on, to an image its runner has "
                                         "cached and, for some variants, to a fixed tag: follow it to the branch that applies"),
                ("roles/ci_guardian.md", "An image that only a runner's cache holds cannot be seen from here, and the lane's image is not "
                                         "established then"),
                ("roles/ci_guardian.md", "Where you cannot establish a lane's image, its base included, that lane was not run (below)"),
                ("knowledge/ci_triage.md", "and of the lane's base tag (its release too, `v0.5.23-rocm720-mi35x`: the lane takes the newest date of "
                                           "that one base among the days it looks back, and falls back to another release only where the base "
                                           "has none of them; an older release can have a later build)"),
                # a lane on another family of images (MILES) has a newest tag of its own, which that script skips
                ("roles/ci_guardian.md", "the MILES nightly runs `miles-<rocm>-<gpu>-<date>`, which `latest_image.py` skips, and resolves it "
                                         "in its workflow"),
                ("roles/ci_guardian.md", "Take such a lane's image from its workflow and its latest run on main, never the sglang image of the "
                                         "same ROCm and GPU"),
                ("knowledge/ci_triage.md", "the newest tag of the lane's variant in the registry (its ROCm and its GPU together, "
                                           "`rocm720-mi35x`: the other GPU family has a build of its own)"),
                ("roles/ci_guardian.md", "one that only matches the failed job's can be as old as it"),
                ("roles/ci_guardian.md", "**Every test of the task, on every lane it failed on.**"),
                ("roles/ci_guardian.md", "**A pass that holds.**"),
                ("roles/ci_guardian.md", "a failure can depend on the test before it"),
                ("roles/ci_guardian.md", "`unchecked` naming that part"),
                ("roles/ci_guardian.md", "run them on main: the commit `origin/main` names after a `git fetch origin`"),
                ("roles/ci_guardian.md", "Where the task worktree's base is that commit, run them there"),
                ("roles/ci_guardian.md", "A failure found there is run on the task worktree as well: the fix is made on that tree"),
                ("roles/ci_guardian.md", "The tests fail on main and pass on the task worktree: the failure came in after the task's base"),
                ("roles/ci_guardian.md", "`failing_test_cmd` runs the task worktree, never `RUN_DIR/main`"),
                ("roles/ci_guardian.md", "the run fixes what fails, and says that the fix does not answer for the rest"),
                ("roles/ci_guardian.md", "keep a quarter of the time to it, at most 15 minutes"),
                ("knowledge/ci_triage.md", "where the rest fails, the run fixes what fails and names what it did not check"),
                ("roles/director.md", "With `unchecked` (a ci task of which a part is outside what the run answers for"),
                # on the newest image of its variant, a package main rejects does not stop a ci task at Setup
                ("roles/director.md", "That is said of an image that is not the newest of its variant"),
                # the newest is the very image the script prints: current by the date is not enough, and a named image counts too
                ("roles/director.md", "The newest is the image `python3 <inferpilot_dir>/scripts/latest_image.py --variant <the image's variant>` "
                                      "prints, and this container's has to be that very image, whether the task named it or left it to you"),
                ("roles/director.md", "`current` from `--compare` is not enough, since it goes by the date, and an older version built the same "
                                      "day passes it"),
                ("roles/director.md", "Where the script cannot say (Docker Hub is not readable, or the image is no daily one), the image is not "
                                      "shown to be the newest: the baseline fails"),
                # every task returns what was rejected: the result keeps it whole, whatever becomes of the baseline
                ("roles/director.md", "On the newest image, return what was rejected and by which import in `import_rejected`, whatever the "
                                      "task: the result keeps it whole, where a line of the record is cut short"),
                ("roles/director.md", "report `baseline_status: \"skip\"` there, and the run goes on to Classify, which is given the field"),
                ("roles/director.md", "A ci task blocked here would never reach the classification that names a dependency's failure"),
                # any other task still stops: nothing of it would run in that image, and a server that does not start reads as a fix
                ("roles/director.md", "Any other task fails the baseline, and `baseline` says that the newest image does not run the worktree"),
                ("roles/director.md", "a server that does not start for this reason would read as a problem that is gone"),
                ("roles/director.md", "The run holds to that: with `import_rejected`, only a ci task goes on"),
                ("roles/director.md", "A task on the newest image of its variant adds `\"import_rejected\"` where the worktree rejects a "
                                      "package of that image (step 3), whatever its mode"),
                ("knowledge/env_hygiene.md", "On the newest image of its variant it is neither: the worktree and its newest image disagree"),
                ("knowledge/env_hygiene.md", "A ci task goes on to Classify, which makes the lane's own environment before it judges main; any "
                                             "other task stops at Setup and says so"),
                # the guardian makes the lane's environment before it judges: a raw-image rejection is not yet a failure of main
                ("roles/ci_guardian.md", "That is not yet a failure of main: the lane's setup step may replace that package before its tests run"),
                # every later run needs the lane's environment, each for its own tree: the image's own package is the rejected one
                ("roles/ci_guardian.md", "Every later run of the task needs that environment too, each for its own tree and the base included: "
                                         "the unit checks, the fix's gate and the servers of G2 and G5 would meet the rejected package on the "
                                         "image as it ships"),
                ("roles/ci_guardian.md", "Write in the triage record how it is made for a given tree, so that the fix is verified in the lane's "
                                         "environment and not in the image's; `failing_test_cmd` stays the test's own command"),
                ("roles/ci_guardian.md", 'Where you cannot make it, this machine could not be that lane (above): `on_main: "not_run"`, with the '
                                         "step that is missing in `evidence`"),
                ("roles/ci_guardian.md", "No fix is planned for an import failure the lane does not have"),
                # a green rerun here does not make a failure of the CI's own go away
                ("roles/ci_guardian.md", "**A failure that is the CI's own is handed over, whatever the test does here.**"),
                ("roles/ci_guardian.md", "unless the failure was the CI's own: then `failure_class` is `infrastructure`, and the run hands it over"),
                # the lane's own runs of one commit on one image are evidence of an intermittent failure; three passes here are not its end
                ("roles/ci_guardian.md", "So a test that passes all three times here fails all the same where the lane's own runs of that commit on "
                                         "that image show it failing in some and passing in others"),
                ("roles/ci_guardian.md", 'It is `on_main: "fails"` with `failure_class: "flaky"`, and `evidence` names those runs and their rate'),
                ("knowledge/ci_triage.md", "So is one that passes all three here while the lane's own runs of that commit on that image show it "
                                           "failing in some and passing in others"),
                ("knowledge/ci_triage.md", "A failure that was the CI's own (a runner, an image pull, a disk) is `infrastructure` and is handed over"),
                # intermittent is said of one commit, lane and image, not of the tracker's counts
                ("roles/ci_guardian.md", "intermittent means some runs fail and some pass on one commit, one lane and one image"),
                ("roles/ci_guardian.md", "The tracker's counts are no such evidence: they span commits and images"),
                ("knowledge/ci_triage.md", "Intermittent is said of one commit, one lane and one image"),
                ("roles/ci_guardian.md", "**A cluster of both.**"),
                # what the lane's setup installs over its image is part of the lane's environment
                ("roles/ci_guardian.md", "**What the lane's setup installs is part of its environment.**"),
                ("roles/ci_guardian.md", "`<framework_dir>/scripts/ci/amd/amd_ci_install_dependency.sh` rebuilds AITER in some cases and keeps "
                                         "the image's in others, and installs a pinned `openai` whatever it decides for AITER"),
                # the setup's own decisions are followed, for each tree and every package, against the image and the job's flags
                ("roles/ci_guardian.md", "What the setup puts in effect is decided by the tree it tests, and by the setup's own rules"),
                ("roles/ci_guardian.md", "So take, for each tree you run, main and the task worktree, the decisions that tree's setup script "
                                         "takes against the image you run in, with the flags and the overrides the lane's workflow gives the "
                                         "job, for every package it installs or replaces"),
                ("roles/ci_guardian.md", "follow the script branch by branch, and put no rule of your own in its place"),
                ("roles/ci_guardian.md", "It decides on the version the image's package reports (`pip show amd-aiter`), which names the commit it "
                                         "was built from only where the version carries one: decide on what it reads, as it does"),
                ("roles/ci_guardian.md", "an override of the pin forces a rebuild, even at the commit the image has"),
                ("roles/ci_guardian.md", "any other dev build is kept, whatever the pin"),
                ("roles/ci_guardian.md", "Where the setup keeps the image's package, so do you: the pin's build would replace what the lane runs"),
                # a rebuild is the setup's build, patches and tree files included: the commit alone is not the package
                ("roles/ci_guardian.md", "Where it rebuilds, the lane's package is that build, not the commit alone: the patches the setup applies "
                                         "again and the files it takes from the tested tree are part of it"),
                # the lane's directory goes after the tree's own code, ahead of the image's packages: never in front of the code under test
                ("roles/ci_guardian.md", "Build it as the setup does, into a directory of the run's own that goes on `PYTHONPATH` after the tree's "
                                         "own code and ahead of the image's packages, never in place"),
                ("roles/ci_guardian.md", "The tree stays first: what the lane installs must not stand in front of the code under test"),
                ("roles/ci_guardian.md", "It tested another tree: what it installed is evidence, and not what to install for these"),
                # the lane's environment is carried to the later phases as a script that makes it for a given tree, written
                # wherever the setup can install over the image: another tree may need what Classify's trees did not
                ("roles/ci_guardian.md", "The lane's environment holds for every later run of the task, and each tree has its own"),
                ("roles/ci_guardian.md", "So wherever the lane's setup can install or replace a package, also where it leaves the image as it is "
                                         "for the trees you run, write it as a script of the run, `RUN_DIR/lane_env.sh`"),
                ("roles/ci_guardian.md", "given a tree, it takes the setup's decisions for that tree, builds what they call for where the run has "
                                         "not built it yet, and prints the directory to put on `PYTHONPATH`, after the tree's own code and ahead "
                                         "of the image's packages, or nothing where the setup leaves the image as it is for that tree"),
                # jobs whose setups differ are different environments: the script takes the job, and a test runs in its own job's
                ("roles/ci_guardian.md", "Jobs of the task whose flags or overrides differ have different environments: the script then takes "
                                         "the job as well (`lane_env.sh <tree> <job>`), and each test runs in the environment of its own job"),
                ("roles/ci_guardian.md", "The triage record names the script, the setup step with each job's flags and overrides as the workflow "
                                         "runs it, which tests go with which job, and what the script resolved for each tree you ran"),
                ("roles/ci_guardian.md", "Every later run of the task is made in that environment: Bisect, the unit checks, Verify, the check on "
                                         "the latest main and the pull request's command call the script for the tree they run, the base "
                                         "included, and take what it prints"),
                ("roles/ci_guardian.md", "No tree is given the build Classify made for another"),
                # the command stays the test's own: it goes in the pull request as written, and the lane's environment is put around it
                ("roles/ci_guardian.md", "The command is the test's own, with no path of the run in it: the pull request gives it as written"),
                ("roles/ci_guardian.md", "Where the lane has a setup step, whoever runs the command puts the lane's environment around it, for "
                                         "the tree it runs: what `RUN_DIR/lane_env.sh` prints goes on `PYTHONPATH`, after the tree's own code "
                                         "and ahead of the image's packages"),
                ("roles/pr_engineer.md", "A CI fix on a lane whose setup installs over its image is run the same way: the lane's environment is in "
                                         "effect for that run, as the triage record's script makes it for the final tree"),
                ("roles/pr_engineer.md", "the body gives the lane's setup step with the command, as the lane's workflow runs it: the script in the "
                                         "repository and the job's flags, and no path of this run"),
                ("roles/ci_guardian.md", "Each commit runs in the lane's environment for its own tree: where the triage record names "
                                         "`RUN_DIR/lane_env.sh`, every step calls it for the worktree at that commit"),
                ("roles/ci_guardian.md", "A commit whose environment cannot be made is skipped (exit 125), never taken for good or bad"),
                ("roles/ci_guardian.md", "on the failing lane's image, each of the two in the lane's environment for its tree"),
                ("roles/verify_engineer.md", "For a ci task whose triage record names the lane's setup (`RUN_DIR/lane_env.sh`: `ci_guardian.md`, "
                                             "PHASE=classify), what a tree calls for is what that setup puts in effect for it, and the image's "
                                             "package is no tree's"),
                ("roles/verify_engineer.md", "call the script for every tree the round runs, the fix, the base and any other commit"),
                ("roles/verify_engineer.md", "That goes for the fix's gate and for every server the round launches. Where the record names several "
                                             "jobs, a test runs in the environment of its own"),
                ("roles/verify_engineer.md", "Never give a tree the build made for another: the fix can move the pin, and the script decides for "
                                             "each tree"),
                ("roles/verify_engineer.md", "main's environment is what that setup puts in effect for main's tree: call the script for the recheck "
                                             "worktree"),
                ("knowledge/validation_doctrine.md", "On a CI lane whose setup step installs over its image, what a tree calls for is what that "
                                                     "setup puts in effect for it (`ci_triage.md` §2): the image's package is then no tree's, "
                                                     "the base's included, and the triage record names the script that makes the lane's "
                                                     "environment for a given tree (`RUN_DIR/lane_env.sh`)"),
                ("knowledge/ci_triage.md", "Every tree the task runs later gets the lane's environment resolved for itself, by the script the "
                                           "triage record names: the commits of a bisect, the fix and its base, main at the last check"),
                ("templates/ci_triage.md", "| the lane's setup | none: the lane runs its image as it is / <the setup step that installs over the "
                                           "image, with each job's flags and overrides as the workflow runs it; `RUN_DIR/lane_env.sh`, which "
                                           "makes the lane's environment for a given tree (and job, where they differ); which tests go with "
                                           "which job; what it resolved for each tree that was run, also where that was nothing over the image>"),
                # a lane whose setup cannot be made here is one this machine could not be: the rest of the task is still judged
                ("roles/ci_guardian.md", "That lane is then one this machine could not be (below): named in `unchecked` where another part of "
                                         'the task was judged, and `on_main: "not_run"` only where no part of it was'),
                # two jobs of one commit whose setups differ ran two environments: no evidence of an intermittent failure
                ("roles/ci_guardian.md", "The lane's runs count there only where their setup put the same packages in effect"),
                ("knowledge/ci_triage.md", "The lane's environment is also what its setup step installs over the image (AITER rebuilt or "
                                           "kept, and whatever else it installs, as the setup of the tested tree decides against the image and "
                                           "the job's flags)"),
                ("knowledge/ci_triage.md", "So are two of the lane's own jobs on one commit whose setups differ"),
                # the image is read where the tests run
                ("roles/ci_guardian.md", "The image the tests run in must be that image, read where they run"),
                # a lane this machine cannot be is outside what the gate shows
                ("knowledge/ci_triage.md", "A lane this machine cannot be stays `unchecked`: the gate is judged on the lanes that were run"),
                ("roles/verify_engineer.md", "passes on every lane it failed on that this machine can run"),
                ("roles/ci_guardian.md", "`scan_ci.py` lists ten tests and three job links of a cluster"),
                ("roles/ci_guardian.md", "**Within your limit.**"),
                ("roles/ci_guardian.md", "What you did not reach is `unchecked`, like any part you could not run"),
                ("knowledge/ci_triage.md", "the commit `origin/main` names now, which the task's worktree is only when the task began there"),
                ("roles/ci_guardian.md", "leave `failure_class` and `failing_test_cmd` out"),
                ("roles/ci_guardian.md", "**Main first, on the lane's own image.**"),
                ("roles/ci_guardian.md", '`on_main: "passes"`'), ("roles/ci_guardian.md", '`on_main: "fails"`'),
                ("roles/ci_guardian.md", '`on_main: "not_run"`'), ("roles/ci_guardian.md", "`fixed_by` names that pull request or commit"),
                # a fix is named on proof, as for an issue: a change that only looks like the fix is a candidate
                ("roles/ci_guardian.md", "`fixed_by` names that pull request or commit only where you showed that it is the fix, on the lane's "
                                         "image, each run as the job ran it. Four things show it, in this order"),
                # ancestry comes first, before anything of the job's commit runs: a pull request's code runs only on the user's word
                ("roles/ci_guardian.md", "First, the job's commit is an ancestor of the main you ran (`git merge-base --is-ancestor <the job's "
                                         "commit> <main>`), and you check that before you run anything of it"),
                ("roles/ci_guardian.md", "A job of a pull request's branch failed on code that is its author's, which runs on this machine only "
                                         "on the user's word (`ci_triage.md` §2): run none of it"),
                ("roles/ci_guardian.md", "The two histories have no range for a fix to lie in, so say that they diverge and name no fix; what "
                                         "main showed stands"),
                # the job's own commit has to fail on this image; a pass there is a failure not reproduced, and nothing more
                ("roles/ci_guardian.md", "Second, that commit fails here as the job failed: the same error, or the same measurement short of its "
                                         "threshold"),
                ("roles/ci_guardian.md", "Where it passes here, the failure is not reproduced on that commit, and nothing more: the job may have "
                                         "run another image than this one (compare the two, as the job's log and this container name them), or "
                                         "the failure may be intermittent"),
                ("roles/ci_guardian.md", "No change of main is shown to be the fix then"),
                # the parent has to fail as the job failed: another failure shows nothing of the change
                ("roles/ci_guardian.md", "Third, the change lies in that range, the test fails on the change's parent as the job failed, and passes "
                                         "on the change"),
                ("roles/ci_guardian.md", "A parent that fails another way (an import, a test that is not collected) shows nothing of that change"),
                # the same error can have another cause: the change has to address this failure, or pass when replayed on the job's commit
                ("roles/ci_guardian.md", "Fourth, the change is the fix of this failure, and the main you ran still has it"),
                ("roles/ci_guardian.md", "It addresses this failure, the same error on the same path, as step 4 asks of an open pull request: a "
                                         "later regression with the same error that another change repaired passes the parent's test too"),
                # a change reverted since fixed an earlier main: it is not why this one passes
                ("roles/ci_guardian.md", "And nothing since has reverted it or replaced what it changed: one that was reverted fixed an earlier "
                                         "main, and is not why this one passes"),
                ("roles/ci_guardian.md", "Where the tree does not show that, revert the change on main in a throwaway worktree and run the test: "
                                         "it has to fail as the job failed"),
                ("roles/ci_guardian.md", "Where its diff does not show that, apply the change to the job's commit and run the test there, or leave "
                                         "it a candidate"),
                ("roles/ci_guardian.md", "The first two show that a fix lies between the job's commit and main, not which change it is"),
                # a cluster can have been fixed by several changes: a fix is named for the tests and lanes it was shown on
                ("roles/ci_guardian.md", "The four are shown test by test and lane by lane, each against the commit of its own failing job"),
                ("roles/ci_guardian.md", "a fix confirmed on one test of one lane is not thereby the fix of the rest"),
                ("roles/ci_guardian.md", "`fixed_by` names a change only for what it was shown on: where that is not every test and lane you ran, "
                                         "it says which (`#50231: test_a on rocm720; #50240: test_b`), and the triage record keeps each confirmed "
                                         "fix with its tests and lanes"),
                ("roles/director.md", "Name a confirmed fix, from the record or from `fixed_by`, as the fix of the tests and lanes it was "
                                      "confirmed on, and of nothing else"),
                # the check on the latest main before the pull request names a fix on the same proof, for a ci task and an issue alike
                ("roles/verify_engineer.md", "`fixed_by` names the pull request or the commit that fixed it only where you showed that it did, "
                                             "within this check's time"),
                ("roles/verify_engineer.md", "`<base>` is an ancestor of `main` (`git merge-base --is-ancestor`), and the change lies between the "
                                             "two"),
                # each of the two runs in the environment its own files call for: main's would give the parent the change it is tested without
                ("roles/verify_engineer.md", "The gate fails on that change's parent as it failed on the base, and passes on the change, each in the "
                                             "environment its own files call for. Step 3's environment is main's: a parent run in it would "
                                             "already have a dependency the change brought in, and would pass for that"),
                ("roles/verify_engineer.md", "And the change addresses this failure, the same error on the same path"),
                ("roles/verify_engineer.md", "Where its diff does not show that, apply the change to `<base>` and run the gate there, or leave it a "
                                             "candidate"),
                ("roles/verify_engineer.md", "And `main` still has it: nothing since has reverted it or replaced what it changed, or it fixed an "
                                             "earlier main and is not why this one passes"),
                ("roles/verify_engineer.md", "Where the tree does not show that, revert the change on the recheck worktree and run the gate: it has "
                                             "to fail as it failed on the base"),
                ("roles/verify_engineer.md", "The log of main since `<base>` shows candidates, not the fix"),
                ("roles/verify_engineer.md", "Where `<base>` is no ancestor of `main` (a task that began on a branch), there is no such range: say "
                                             "in `evidence` that the two diverge, in those words, and the report gives none"),
                # the report gives a range only where there is one: histories that diverge have none
                ("roles/director.md", "That range is there only where the first is an ancestor of the second"),
                ("roles/director.md", "Where the check says that the two diverge (`recheck.evidence`), or a job's commit and main do (the triage "
                                      "record), give no range and say that: the failure was a branch's, and main passing shows no fix of it"),
                ("roles/verify_engineer.md", '"fixed_by": "<#n or sha you showed to be the fix (fails on its parent, passes on it), when main '
                                             'passes because of it>"'),
                # a candidate is kept where it is not cut short: the run record keeps only the start of the evidence
                ("roles/ci_guardian.md", "A change short of the four is a candidate: name it in `evidence` and in the triage record, marked as not "
                                         "confirmed (the run record keeps only the start of `evidence`, the triage record all of it), and "
                                         "keep it out of `fixed_by`, which names confirmed fixes alone"),
                # a candidate for one test does not empty the field for the test whose fix is confirmed
                ("roles/ci_guardian.md", "Where one test or lane has a confirmed fix and another only a candidate, `fixed_by` keeps the first with "
                                         "what it was shown on, and `evidence` and the triage record say which tests and lanes have no "
                                         "confirmed fix"),
                ("roles/ci_guardian.md", "Where none has one, `fixed_by` stays empty: the run then ends as not reproduced on main, which is all it "
                                         "showed, and names no fix it did not confirm"),
                # the report reads the triage record for every ending of a task that passed on main, a scoped fix included
                ("roles/director.md", "For a ci task whose tests passed on main at Classify (`fixed_on_main` or `not_reproduced` there, or "
                                      "`handed_off` where part of the task was not run), read its triage record: a change it holds as a "
                                      "candidate for the fix is named as one, and as not confirmed"),
                ("roles/director.md", "Where a fix is confirmed for some of them only (`fixed_on_main` with a `fixed_by` that says which), the "
                                      "run's status speaks for those alone: list the tests and lanes that have no confirmed fix as well, "
                                      "each with the candidate the record holds for it, or as passing on main with no change named"),
                # a confirmed fix of the part that was run is not lost where the rest of the task is handed over
                ("roles/director.md", "A fix the record holds as confirmed is named too where the run handed the task over with a part not run: "
                                      "the result has no `fixed_by` then"),
                ("templates/ci_triage.md", "the fix that merged where the runs confirmed it, with the tests and lanes it was confirmed on: the "
                                           "job's commit and the change's parent fail on this image, the change passes; a change that only looks "
                                           "like the fix as a candidate, marked not confirmed; the tests and lanes that have no "
                                           "confirmed fix"),
                ("roles/ci_guardian.md", '"fixed_by": "<the merged PR or commit you showed to be the fix: the job\'s commit and its parent fail '
                                         'here, it passes; with its tests and lanes where it is not the fix of all that ran>"'),
                ("roles/ci_guardian.md", "Never conclude from a run in another environment, in either direction"),
                ("templates/ci_triage.md", "| on main, in the lane's own environment |")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        for name, text in (("README.md", EN), ("README.zh-CN.md", ZH)):
            row = [line for line in text.splitlines() if line.startswith("| `ci` |")]
            self.assertEqual(len(row), 1, name)
            self.assertRegex(row[0], r"nothing to fix when main passes on the lane's own image|通过时不用修", name)


class BranchBundleTest(unittest.TestCase):
    """What an attempt committed outlives its container: every role that moves the branch refreshes the
    bundle; a retry starts from the base and takes its commits from a side ref, a resume gets its branch
    back. The documented commands do that on a real repository."""

    def test_every_role_that_moves_the_branch_names_the_bundle(self):
        implementer = (ROOT / "roles/implementer.md").read_text()
        for phase in ("## PHASE=implement", "## PHASE=rollback"):
            body = implementer.split(phase, 1)[1].split("\n## ", 1)[0]
            self.assertIn(BUNDLE, body, "implementer %s does not refresh the bundle" % phase)
        for path in ("roles/director.md", "roles/pr_engineer.md", "knowledge/env_hygiene.md"):
            self.assertIn(BUNDLE, (ROOT / path).read_text(), "%s does not name %s" % (path, BUNDLE))
        self.assertIn(SIDE, implementer, "the implementer does not take a retry's commits from %s" % SIDE)
        director = (ROOT / "roles/director.md").read_text()
        self.assertIn("`base_commit`", director, "Setup does not write the base_commit a retry reads")
        self.assertIn("update-ref -d " + SIDE, re.sub(r"\s+", " ", director),
                      "Setup does not drop a side ref no bundle backs, so a retry could take rolled-back commits")

    def test_the_documented_commands_keep_a_retry_on_the_base_and_give_a_resume_its_branch(self):
        create = doc_command("roles/implementer.md", "git -C <worktree> bundle create")
        retry = doc_command("roles/director.md", "git -C <framework_dir> fetch %s +" % BUNDLE)
        resume = doc_command("roles/director.md", "git -C <framework_dir> fetch %s inferpilot/" % BUNDLE)
        for name, cmd in (("bundle create", create), ("retry's side-ref fetch", retry), ("resume's restore", resume)):
            self.assertIsNotNone(cmd, "the roles give no %s command" % name)

        def run(cmd, **subs):
            for k, v in subs.items():
                cmd = cmd.replace(k, v)
            return subprocess.run(cmd.split(), capture_output=True, text=True)

        def git(*args, cwd):
            out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                                 check=True, capture_output=True, text=True)
            return out.stdout.strip()

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            origin, old, run_dir = d / "origin", d / "old", d / "run"
            run_dir.mkdir()
            git("init", "-q", "-b", "main", str(origin), cwd=d)
            git("commit", "-q", "--allow-empty", "-m", "base", cwd=origin)
            base = git("rev-parse", "HEAD", cwd=origin)
            git("clone", "-q", str(origin), str(old), cwd=d)
            git("checkout", "-q", "-b", "inferpilot/t", cwd=old)
            # WP1 applies a PR: the author's commit, then the package's own
            for name, subject in (("pr", "the PR author's change"), ("WP1", "WP1: goal of WP1"),
                                  ("WP2", "WP2: goal of WP2")):
                (old / name).write_text(name)
                git("add", name, cwd=old)
                git("commit", "-q", "-m", subject, cwd=old)
            wp1 = git("rev-parse", "HEAD~1", cwd=old)
            subs = {"RUN_DIR": str(run_dir), "<worktree>": str(old), "<base>": base, "<slug>": "t"}
            side = SIDE.replace("<slug>", "t")

            def fresh(name):  # a new container: the image's checkout, fetched, nothing of the task's
                git("clone", "-q", str(origin), str(d / name), cwd=d)
                return {**subs, "<framework_dir>": str(d / name)}

            made = run(create, **subs)
            self.assertEqual(made.returncode, 0, made.stderr)

            # resume: the branch it stopped with comes back as it was
            r = fresh("resume")
            got = run(resume, **r)
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertEqual(git("rev-parse", "inferpilot/t", cwd=d / "resume"), git("rev-parse", "HEAD", cwd=old))

            # retry: the branch starts from the base; the commits wait on the side ref for their packages
            r = fresh("retry")
            git("checkout", "-q", "-b", "inferpilot/t", base, cwd=d / "retry")
            got = run(retry, **r)
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertEqual(git("rev-parse", "HEAD", cwd=d / "retry"), base, "a retry's earlier phases see the fix")
            found = git("log", "--reverse", "--format=%H %s", "%s..%s" % (base, side), cwd=d / "retry").splitlines()
            upto = [line.split(" ", 1)[1] for line in found].index("WP1: goal of WP1")
            for line in found[:upto + 1]:  # WP1 is the first package: everything after the base up to it
                git("cherry-pick", line.split()[0], cwd=d / "retry")
            self.assertEqual(git("rev-parse", "HEAD^{tree}", cwd=d / "retry"), git("rev-parse", wp1 + "^{tree}", cwd=old))

            # the second commit conflicts: --abort keeps the first, the recorded HEAD takes it back out
            git("checkout", "-q", "-b", "other", base, cwd=origin)
            (origin / "WP1").write_text("someone else's WP1")
            git("add", "WP1", cwd=origin)
            git("commit", "-q", "-m", "another WP1", cwd=origin)
            git("checkout", "-q", "main", cwd=origin)
            r = fresh("conflict")
            git("checkout", "-q", "-b", "inferpilot/t", "origin/other", cwd=d / "conflict")
            self.assertEqual(run(retry, **r).returncode, 0)
            recorded = git("rev-parse", "HEAD", cwd=d / "conflict")
            picks = git("log", "--reverse", "--format=%H", "%s..%s" % (base, side), cwd=d / "conflict").split()
            git("cherry-pick", picks[0], cwd=d / "conflict")
            bad = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "cherry-pick", picks[1]],
                                 cwd=d / "conflict", capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0, "the test meant a conflict")
            git("cherry-pick", "--abort", cwd=d / "conflict")
            self.assertNotEqual(git("rev-parse", "HEAD", cwd=d / "conflict"), recorded)
            git("reset", "-q", "--hard", recorded, cwd=d / "conflict")
            self.assertEqual(git("rev-parse", "HEAD", cwd=d / "conflict"), recorded)

            # a kernel rolled back with revert: the message the implementer looks for is git's own
            (d / "conflict" / "kernel").write_text("k")
            git("add", "kernel", cwd=d / "conflict")
            git("commit", "-q", "-m", "WP3: a kernel", cwd=d / "conflict")
            k = git("rev-parse", "HEAD", cwd=d / "conflict")
            git("revert", "--no-edit", k, cwd=d / "conflict")
            self.assertIn("This reverts commit %s" % k, git("log", "-1", "--format=%B", cwd=d / "conflict"))
            self.assertIn("This reverts commit", re.sub(r"\s+", " ", (ROOT / "roles/implementer.md").read_text()))

            # main moved on and merged the PR: its commit comes up empty and is skipped, WP1 still applies
            (origin / "pr").write_text("pr")
            git("add", "pr", cwd=origin)
            git("commit", "-q", "-m", "the PR, merged", cwd=origin)
            r = fresh("moved")
            git("checkout", "-q", "-b", "inferpilot/t", cwd=d / "moved")
            self.assertEqual(run(retry, **r).returncode, 0)
            picks = git("log", "--reverse", "--format=%H", "%s..%s" % (base, side), cwd=d / "moved").split()
            empty = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "cherry-pick", picks[0]],
                                   cwd=d / "moved", capture_output=True, text=True)
            self.assertNotEqual(empty.returncode, 0, "a change the base already has was picked again")
            git("cherry-pick", "--skip", cwd=d / "moved")
            git("cherry-pick", picks[1], cwd=d / "moved")
            self.assertEqual(sorted(git("ls-files", cwd=d / "moved").split()), ["WP1", "pr"])

            # rollback of WP2, bundle refreshed: a retry finds only WP1
            git("reset", "-q", "--hard", wp1, cwd=old)
            self.assertEqual(run(create, **subs).returncode, 0)
            r = fresh("after_rollback")
            self.assertEqual(run(retry, **r).returncode, 0)
            self.assertEqual(git("log", "--format=%s", "%s..%s" % (base, side), cwd=d / "after_rollback"),
                             "WP1: goal of WP1\nthe PR author's change")

            # rollback of ALL: nothing beyond the base, which implementer.md says git refuses to bundle
            git("reset", "-q", "--hard", base, cwd=old)
            self.assertNotEqual(run(create, **subs).returncode, 0, "an empty bundle was written")


def alive(pid):
    """Whether pid runs: a zombie nobody has reaped yet does not."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        return Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


class TriageCasesTest(unittest.TestCase):
    """Two cases the triage of an issue left open (knowledge/issue_triage.md §4): a report of a failure that
    another open issue already has is answered and not worked on twice, and a report with several problems is
    several tasks, each with its own reproduction, fix and gates."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_a_duplicate_ends_at_triage_with_its_original_and_its_reply(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("enum: ['reproduce', 'push_existing_pr', 'close_fixed', 'needs_info', 'not_amd', 'plan', 'duplicate'] },", src)
        self.assertIn("duplicate_of: str,", src)
        self.assertIn("if (['needs_info', 'not_amd', 'plan', 'duplicate'].includes(tri.action)) return finish('triaged', 'Triage');", src,
                      "a duplicate goes on to a reproduction")
        self.assertIn("const duplicateOf = tri.action === 'duplicate' ? issueRef(tri.duplicate_of) : '';", src,
                      'any word names the original: "unknown" would end the run with no issue to follow')
        guard = "if (tri.action === 'duplicate' && (!duplicateOf || !String(tri.reply_draft_path || '').trim())) {"
        self.assertIn(guard, src, "a duplicate is accepted without the issue it duplicates, or without a reply")
        self.assertLess(src.index(guard), src.index("return finish('triaged', 'Triage');"), "the check comes before the run ends as triaged")
        table = [line for line in (ROOT / "knowledge" / "issue_triage.md").read_text(encoding="utf-8").splitlines()
                 if line.startswith("| `duplicate` |")]
        self.assertEqual(len(table), 1, "knowledge/issue_triage.md §4 has no row for a duplicate")
        for path, said in (("knowledge/issue_triage.md", "**A duplicate is answered, not worked on twice.**"),
                           ("knowledge/issue_triage.md", "when the signature and the path that fails are the same, not when the titles are alike"),
                           ("knowledge/issue_triage.md", "One of them is the original: the one the maintainers already call so (a label, a comment), "
                                                         "else the one opened first"),
                           ("knowledge/issue_triage.md", "so that two reports are never each the other's"),
                           ("knowledge/issue_triage.md", "whose triage searches for its duplicates and takes what they add into its record"),
                           ("roles/issue_triager.md", "For a `duplicate`, return `duplicate_of` (`#<n>`, the original)"),
                           ("roles/issue_triager.md", "Then search the open issues for the same failure, by its error signature and the path that fails"),
                           ("roles/issue_triager.md", "the one the maintainers call so (a label, a comment), and only where they name none, the one "
                                                      "opened first"),
                           ("roles/issue_triager.md", "Where that is another report, this one is a `duplicate`"),
                           ("roles/issue_triager.md", "read them, since the state of an issue is not what it reports"),
                           ("roles/issue_triager.md", "needs_info | not_amd | plan | duplicate"),
                           ("roles/issue_triager.md", '"duplicate_of": "<with duplicate: #n, the original>"'),
                           ("templates/issue_triage.md", "/ plan / duplicate (of #<n>) |")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_report_with_several_problems_is_several_tasks(self):
        for path, said in (("knowledge/issue_triage.md", "**A report with several problems is several tasks.**"),
                           ("knowledge/issue_triage.md", "what its pull request changes decides its gates one by one"),
                           ("knowledge/issue_triage.md", "each with its priority and the fix PRs that are its own"),
                           ("knowledge/issue_triage.md", "A run takes one, the one `task` names or else the most urgent, and says which in `reason`"),
                           ("knowledge/issue_triage.md", "the run's priority, category, action and existing fix PRs are that problem's"),
                           ("knowledge/issue_triage.md", "for each of the others its known state (a fix linked to it, open or merged, or nothing yet) "
                                                         "and that this run did not cover it"),
                           ("knowledge/issue_triage.md", "Each of them starts as a run of its own"),
                           ("roles/issue_triager.md", "A report with several problems is several tasks"),
                           ("roles/issue_triager.md", "`priority`, `category`, `action` and `existing_prs` are then that problem's and no other's"),
                           ("roles/issue_triager.md", "a fix PR for another problem of the report is listed in the triage record only"),
                           ("roles/issue_triager.md", "Return the others as `other_problems`"),
                           ("knowledge/issue_triage.md", "the run's result offers those runs (`next.start`)"),
                           ("knowledge/issue_triage.md", "and with the operator's settings this run was given"),
                           ("knowledge/issue_triage.md", "A run that has a model takes a problem on that model and configuration"),
                           ("knowledge/issue_triage.md", "where the task itself names such a problem, the run stops before Reproduce and asks for them"),
                           ("knowledge/issue_triage.md", "A task without a model, one that stops before its fix, takes the most urgent problem of all"),
                           ("roles/issue_triager.md", "Where the task has a `model_path`, \"the most urgent\" is said of the problems on that model and "
                                                      "configuration"),
                           ("roles/issue_triager.md", "a problem the report puts on another model is one of the others, however urgent"),
                           ("roles/issue_triager.md", "A task without a model (one that stops before its fix) takes the most urgent of all"),
                           ("roles/issue_triager.md", "`task` itself names a problem on another model or configuration than the task's"),
                           # a task that names the issue alone has a problem to take even where none is on its model
                           ("roles/issue_triager.md", "Or `task` names the issue alone and none of its problems is on the task's: take the most "
                                                      "urgent of all then"),
                           ("roles/issue_triager.md", "one without a model that pins two GPUs does not fit a problem at TP8 either"),
                           ("roles/issue_triager.md", "Where the task pins none of them, it is what Setup chose for the run before the problem was "
                                                      "known, the `gpu_ids` you are given"),
                           ("roles/issue_triager.md", "for the problem's model where the task has one, otherwise for each input it pins, and where "
                                                      "it pins none for the GPUs, never for a model the task has no use for"),
                           ("knowledge/issue_triage.md", "It is then asked for those inputs, each of them, and not for a model"),
                           ("knowledge/issue_triage.md", "A task that names no model and pins nothing was set up by Setup alone, before the run knew "
                                                         "which problem it takes"),
                           ("knowledge/issue_triage.md", "the run stops as well and asks for the GPUs, since Reproduce uses the ones the run is set up "
                                                         "with and no others"),
                           ("knowledge/issue_triage.md", "So it does where the task names the issue alone and no problem of the report is on the "
                                                         "run's model and configuration"),
                           ("knowledge/issue_triage.md", "what it pins all the same (its GPUs, its scripts) has to fit that problem"),
                           ("roles/issue_triager.md", "one with a `model` asks for its own model, scripts and GPUs instead of taking this run's"),
                           # the rule is for the problem taken, whether or not another would fit
                           ("roles/issue_triager.md", "Whichever problem you take, hold it against what the task is set up with, and return "
                                                      "`model_mismatch` (its model and configuration) whenever it is not on that"),
                           ("roles/issue_triager.md", "Or the task has no model, and the most urgent of all is not on what it pins although a less "
                                                      "urgent one is"),
                           ("roles/issue_triager.md", "the P0 is still the one you take, with `model_mismatch`, and the P1 is one of the others, "
                                                      "offered on this run's GPUs"),
                           ("knowledge/issue_triage.md", "or the run stops before Reproduce in the same way, whether or not a less urgent problem "
                                                         "would fit: that one is offered as a follow-up"),
                           # a difference in the workload alone is another configuration
                           ("roles/issue_triager.md", "its `model` where the report gives it another model, launch configuration or workload than "
                                                      "this run's"),
                           ("roles/issue_triager.md", "A difference in the workload alone counts"),
                           # the marker is whole: the follow-up has none of this run's settings to read "the same" against
                           ("roles/issue_triager.md", "Say the marker whole, as the report puts it, and never by reference to this run: the model, "
                                                      "the launch flags and the workload (`DeepSeek-V4.1, --tp-size 8, 32k input`)"),
                           ("roles/issue_triager.md", "The follow-up starts without this run's model and settings, which may have come from the "
                                                      "caller and not from the report, and has nothing to read \"the same\" against"),
                           ("roles/issue_triager.md", "So it is with `model_mismatch`"),
                           ("knowledge/issue_triage.md", "A problem the report puts on another one, were it another workload alone (32k input where "
                                                         "the run measures 8k), is offered as a follow-up"),
                           # Setup works before Triage: the run after a mismatch, and a follow-up, tell it the configuration
                           ("roles/issue_triager.md", "The run after it is given your `model_mismatch` as `reported_on`, as a run on one of the "
                                                      "others is given its `model`"),
                           ("roles/issue_triager.md", "So say it as the report does, the launch flags with the model"),
                           ("roles/director.md", "With `reported_on` (the model and launch configuration the report puts the task's problem on; "
                                                 "the result of an earlier run gives it, where that run was set up for another one), the task "
                                                 "needs what that configuration needs"),
                           ("roles/director.md", "a problem at TP8 takes eight GPUs, whatever the run before this one chose"),
                           ("roles/director.md", "Where the report gives several commands, it is the one for the problem `task` names, and with "
                                                 "`reported_on` the one for that configuration"),
                           ("roles/intake.md", "`reported_on` (issue): the model and launch configuration the report puts the task's problem on"),
                           ("roles/intake.md", "never fill it yourself"),
                           ("knowledge/issue_triage.md", "is told which one the problem is on (`reported_on`): Setup works before Triage, and one "
                                                         "left to choose again takes the GPUs that configuration needs, not the same ones"),
                           ("templates/task_definition.md", "| `reported_on` | the model and launch configuration the report puts the task's "
                                                            "problem on"),
                           ("README.md", "| `reported_on` | `issue`: the model and launch configuration the report puts the task's problem on"),
                           ("README.zh-CN.md", "| `reported_on` | `issue`：报告里这个问题所在的模型和启动配置"),
                           ("AGENTS.md", "(a scan's top tasks, the other problems of an issue's report)"),
                           ("README.md", "a scan's top tasks, the other problems of an issue's report"),
                           ("README.zh-CN.md", "scan 排在前面的任务，issue 报告里的其他问题"),
                           ("templates/issue_triage.md", "| problems in the report |")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        for said, why in (
                ("const issue = issueOf(def.task);", "a follow-up of a follow-up names two problems"),
                ("const task = p.task || `${issue}: ${p.problem}`;", "a follow-up takes the task as it stands"),
                ("args: { inferpilot_dir: INFERPILOT, ...pick(RAW, OPERATOR_KEYS), ...own, mode: 'issue', task, ...words } };",
                 "a follow-up loses the operator's settings, or the model the report names for it"),
                ("  'gpu_ids', 'output_script', 'text_model'];", "a problem on another configuration is pinned to this run's GPUs, or takes "
                                                                  "the output comparison of this run's model or the user's word on it"),
                ("const pinned = MEASURED_WITH.filter((k) => !['model_path', 'text_model'].includes(k) && A[k]); // a word pins nothing\n"
                 "  if (elsewhere) {\n    R.model_mismatch = elsewhere;",
                 "a problem on another model or configuration is reproduced on what the run is set up with, whoever chose it"),
                # a task without a model is asked for what it pins, not for a model; one that pins nothing, for the GPUs Setup chose
                (": pinned.length ? pinned.map((k) => ({ field: k, question: `The task's ${k} (${given(k)}) is another `",
                 "a task without a model is asked for a model"),
                (": [{ field: 'gpu_ids', question: `Which GPUs should the run use for ${elsewhere} (HIP numbers)? Setup chose ${C.gpu_ids} `",
                 "a run Setup alone set up for another configuration reproduces on GPUs that do not fit"),
                # an input given as an object is shown as it was given
                ("const given = (k) => JSON.stringify((typeof A[k] === 'string' ? A[k] : JSON.stringify(A[k])).slice(0, 120));",
                 "a workload or a harness given as an object is shown as [object Object]"),
                ("  } else if (status === 'needs_input' && R.model_mismatch) {\n", "the result of a mismatch on what a task pins (its GPUs alone) "
                                                                                 "does not say what to give, or how to run again"),
                ("if (R.model_mismatch) afterMismatch(out, at, last, report);", "the rerun after a mismatch brings the old configuration back"),
                # the rerun clears what the task measured with as a field and as an earlier answer, and names the problem's configuration
                ("Object.fromEntries(MEASURED_WITH.filter((k) => A[k] != null && A[k] !== '').map((k) => [k, ''])),",
                 "the rerun keeps the task's own model, scripts or GPUs, or a word on the model that is false"),
                ("out.rerun_with.answers = { ...Object.fromEntries(MEASURED_WITH.filter((k) => k in earlier).map((k) => [k, null])), "
                 "...out.rerun_with.answers };", "an earlier answer brings the old configuration back into the rerun"),
                ("{ request: `${R.task_def.task}. The report puts this problem on ${R.model_mismatch}: ", "the rerun keeps the request of the old configuration"),
                # the configuration is a field of its own too, which Setup is given: it works before Triage
                ("\"this task are that configuration's, not those of the run that stopped.\", reported_on: R.model_mismatch });",
                 "a Setup left to choose again is not told the configuration, and takes the same GPUs"),
                ("'of this task are that configuration\\'s, not those of the run that offered it.', reported_on: p.model } : {};",
                 "the Setup of a follow-up on another configuration is not told which"),
                ("  reported_on: String(A.reported_on || '').trim(),\n", "the roles are not given the configuration the task names"),
                ("'bisect_fixed', 'confirm_leads', 'reported_on'];", "the configuration is not part of the definition a rerun carries"),
                ("pick(R.task_def, TASK_KEYS.filter((k) => !MEASURED_WITH.includes(k) && k !== 'apply_prs')),",
                 "the rerun loses the rest of the task, or makes an inferred apply_prs the caller's"),
                ("const own = p.model ? Object.fromEntries(Object.entries(def).filter(([k]) => !MEASURED_WITH.includes(k))) : def;",
                 "a problem on another model is measured with this run's model and scripts")):
            self.assertIn(said, src, why)
        self.assertNotIn("says for each of the others that it is not yet worked on", self.flat("knowledge/issue_triage.md"),
                         "another problem may have a fix already: the reply gives its known state")


class TriageEvidenceTest(unittest.TestCase):
    """What the priority and the answer of an issue rest on (knowledge/issue_triage.md §2, §4): the cookbook
    recipe a configuration is graded against, the priority the experiments show where it is not the one Triage
    gave, and a cause outside AMD code, which says where the fix belongs and not that AMD is unaffected."""

    @staticmethod
    def flat(path):
        return " ".join((ROOT / path).read_text(encoding="utf-8").split())

    def test_default_or_cookbook_is_read_in_the_recipe(self):
        for path, said in (
                ("knowledge/issue_triage.md", "Default or cookbook is read in the cookbook, not in the report"),
                ("knowledge/issue_triage.md", "The triage record cites the recipe (its file and launch flags) and names what the failure "
                                              "needs that the recipe does not have"),
                ("knowledge/issue_triage.md", "where there is no recipe for that model and platform, it says so"),
                ("knowledge/issue_triage.md", "A new triage of an issue named here reads the recipe again: recipes change."),
                ("roles/issue_triager.md", "Default or cookbook against specific is read in the framework's cookbook (§2)"),
                ("templates/issue_triage.md", "the cookbook recipe compared (file, launch flags), or that there is none")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_priority_the_experiments_show_otherwise_is_taken_with_its_reason(self):
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        diag = src[src.index("const DIAG = S({"):src.index("const CLASSIFY = S({")]
        self.assertIn("priority: { type: 'string', enum: ['P0', 'P1', 'P2', ''] },", diag, "Diagnose cannot return a priority")
        self.assertIn("priority_reason: str,", diag, "Diagnose cannot say why")
        self.assertIn("priority_cmd: str,", diag, "Diagnose cannot give the experiment a raise is verified on")
        for path, said in (
                ("knowledge/issue_triage.md", "**The priority follows what the experiments show.**"),
                ("knowledge/issue_triage.md", "the rest of the run goes by it, the workaround a component's defect gets (§5) included"),
                ("knowledge/issue_triage.md", "The run record keeps both."),
                ("roles/investigator.md", "return `priority` with `priority_reason`: the rule, and the experiment that shows it"),
                # the priority Diagnose is given is not always Triage's: an open fix PR that failed may have changed it
                ("roles/investigator.md", "Leave them out where the experiments agree with the `priority` you are given, which is "
                                          "Triage's, or the one without a usable fix PR (`priority_without_pr`)"),
                ("roles/investigator.md", "Then by `priority` (the one you return, where you return one)"),
                ("roles/investigator.md", '"priority_reason": "<the rule, and the experiment that shows it>"'),
                # a regrade the run did not take also leaves a `priority` entry in phases: the reply goes by the record
                ("roles/issue_triager.md", "`priority_regrade` (where the run took Diagnose's regrade: `from`, `to`, `reason`)"),
                ("roles/issue_triager.md", "Where the run took Diagnose's regrade (`priority_regrade`), its *priority* row gives both"),
                ("roles/issue_triager.md", "A `priority` entry in `phases` without it is a regrade the run did not take: the row keeps "
                                           "its grade."),
                ("templates/issue_triage.md", "where Diagnose regraded it, both, with the experiment")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_raise_is_verified_on_the_experiment_it_rests_on(self):
        # a workaround a raise to P0 brings serves the configuration that made it a P0, so the fix is checked there
        src = (ROOT / "inferpilot.js").read_text(encoding="utf-8")
        self.assertIn("gates.push({ gate: 'regrade_repro', cmd, expect: 'fixed' })", src, "the raise's experiment is no gate")
        for path, said in (
                ("knowledge/issue_triage.md", "A raise comes with that experiment's command, and the fix is verified on it as well as on "
                                              "the reproduction (`regrade_repro`)"),
                ("knowledge/issue_triage.md", "and so does the experiment a raise of the priority rests on (`regrade_repro`, §2)"),
                ("roles/investigator.md", "For a raise, also `priority_cmd`, that experiment's command: the fix is verified on it as "
                                          "well (`regrade_repro`), and a raise without it is not taken."),
                ("roles/investigator.md", "where you raise the issue to P0, the one `priority_cmd` runs (each package's `test` covers both)"),
                ("roles/investigator.md", '"priority_cmd": "<for a raise: the command of that experiment>"'),
                ("roles/investigator.md", "Never for a gate of the fix's own, in an issue or a ci task: `issue_repro`, `regrade_repro`, "
                                          "`failing_test`, `accuracy_claim`"),
                ("roles/verify_engineer.md", "`regrade_repro` (the same for the experiment Diagnose raised the priority on"),
                ("roles/verify_engineer.md", "and `regrade_repro` where Diagnose raised the priority"),
                ("roles/reviewer.md", "its command (`priority_regrade.cmd`) fails under the configuration §2 grades P0")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_workaround_a_regrade_brings_is_said_and_checked(self):
        # the agent's own regrade is what unlocks a workaround for a component's defect: the PR says so and the
        # reviewer checks the experiment, or nothing stops a priority raised to get one
        for path, said in (
                ("knowledge/issue_triage.md", "A workaround that exists only because Diagnose raised the issue to P0 says so in its pull "
                                              "request, with the reason, and the reviewer checks the experiment that reason names"),
                ("roles/pr_engineer.md", "With `component_issue` and `priority_regrade` the change is a workaround that exists only "
                                         "because Diagnose raised the issue to P0"),
                ("roles/pr_engineer.md", "the Motivation says so in one sentence, with what `priority_regrade.reason` shows"),
                ("roles/reviewer.md", "`component_issue` and `priority_regrade` where the run has them"),
                ("roles/reviewer.md", "the ledger entry `priority_regrade.reason` names exists, and its command "
                                      "(`priority_regrade.cmd`) fails under the configuration §2 grades P0"),
                ("roles/reviewer.md", "it is a `blocker` finding and the verdict is `blocked`: the workaround rests on a priority "
                                      "the run did not show")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)

    def test_a_cause_outside_amd_code_is_not_amd_being_unaffected(self):
        rows = [line for line in (ROOT / "knowledge" / "issue_triage.md").read_text(encoding="utf-8").splitlines()
                if line.startswith("| `not_amd` |")]
        self.assertEqual(len(rows), 1, "knowledge/issue_triage.md §4 has no row for not_amd")
        for said in ("the fix belongs to the framework's generic code or a third-party library",
                     "says whether AMD users are affected, from whether that code runs on AMD and, where it does, whether the "
                     "failing path was shown there (or does not depend on the platform) or only may be hit",
                     "on AMD, what ran or that nothing did; a reproduction someone else reported is named as theirs",
                     "where that code runs on AMD, the offer to check a fix there"):
            self.assertIn(said, rows[0], "the reply for not_amd does not say it")
        # flashinfer is a third-party library that runs on CUDA alone: AMD users do not hit what is wrong in it
        self.assertNotIn("likely affected", rows[0])
        for path, said in (
                ("knowledge/issue_triage.md", "A root cause outside AMD code says where the fix belongs, not that AMD users are unaffected. "
                                              "Where that code does not run on AMD (a CUDA-only library), they are not."),
                # code that runs on AMD is not yet a failure shown there: the reply says which of the two it is
                ("knowledge/issue_triage.md", "they are affected where the failing path ran on AMD or does not depend on the platform, and "
                                              "may be where nothing has shown it there. The reply says which"),
                ("roles/issue_triager.md", "`not_amd` says where the fix belongs; whether AMD users are affected is for its reply to say (§4)"),
                ("roles/issue_triager.md", "A diagnosis that puts the cause outside AMD code (`not_amd_side`) is answered as `not_amd` is"),
                ("roles/issue_triager.md", "whether AMD users are affected, from whether that code runs on AMD and, where it does, whether "
                                           "the failing path was shown there or only may be hit"),
                ("roles/investigator.md", "`root_cause` names the code or library and whether it runs on AMD, and whether the failing "
                                          "path ran there or does not depend on the platform")):
            self.assertIn(said, self.flat(path), "%s does not say it" % path)
        for path in ("knowledge/issue_triage.md", "roles/issue_triager.md"):
            self.assertNotIn("they hit the failure as well", self.flat(path), "a cause in a CUDA-only library is not one AMD users hit")
            self.assertNotIn("they hit it wherever that code runs on AMD", self.flat(path),
                             "code that runs on AMD is not a failure shown there")


class DetachedRunTest(unittest.TestCase):
    """A run longer than one tool call starts detached, and a later tool shell cannot wait for it: the
    documented launcher leaves the run's PID and exit status where that shell reads them, whatever the
    script does with quotes of its own, `exit`, `exec` or `set -e`, and in a shell with job control; no
    other launch shares its log and records, a wrapper that has exited is gone though nobody reaped it, and
    the stop ends every process the launch gave its mark to, and no other."""

    # (the script, its arguments, the status it ends with, what its log has)
    SCRIPTS = (
        ("EXTRA_ARGS='--foo 1' sh -c 'echo \"results written $EXTRA_ARGS\"'\nexec sh -c 'exit 3'\necho never\n", [],
         "3", "results written --foo 1"),
        ("set -e\necho results written\nfalse\necho never\n", [], "1", "results written"),
        ("echo results written\nexit 4\necho never\n", [], "4", "results written"),
        ('printf "%s|" "$#" "$@"; echo\n', ["gsm8k", "two words"], "0", "2|gsm8k|two words|"),
    )

    def setUp(self):
        self.launch = doc_command("knowledge/env_hygiene.md", 'INFERPILOT_LAUNCH="$(realpath <log>)" setsid nohup')
        self.assertIsNotNone(self.launch, "env_hygiene.md gives no detached launcher")
        if not shutil.which("setsid"):
            self.skipTest("no setsid here")
        self.doc = re.sub(r"\s+", " ", (ROOT / "knowledge/env_hygiene.md").read_text())

    def start(self, d, body, args=(), job_control=False):
        """Launch body with the documented launcher, from a directory whose name has a space; its log."""
        (Path(d) / "a run").mkdir()
        script, log = Path(d) / "a run" / "run.sh", Path(d) / "a run" / "run.log"
        script.write_text(body)
        cmd = (self.launch.replace("<log>", shlex.quote(str(log))).replace("<script>", shlex.quote(str(script)))
               .replace("[<arg>...]", " ".join(shlex.quote(a) for a in args)))
        subprocess.run(["bash", "-c", ("set -m; " if job_control else "") + cmd], check=True, timeout=30)
        return log

    @staticmethod
    def read(path):
        """What path holds once it holds something; None when it is still empty after 10 s."""
        for _ in range(200):
            if path.exists() and path.read_text().strip():
                return path.read_text().strip()
            time.sleep(0.05)
        return None

    def test_a_run_that_writes_its_results_and_fails_is_seen_to_fail(self):
        for body, args, code, output in self.SCRIPTS:
            with self.subTest(script=body), tempfile.TemporaryDirectory() as d:
                log = self.start(d, body, args)
                self.assertEqual(self.read(Path("%s.exit" % log)), code)
                self.assertIn(output, log.read_text())
                self.assertNotIn("never", log.read_text())
        self.assertIn("A run is done when `<log>.exit` has its status, and passed only when that is 0", self.doc)
        self.assertIn("The script runs in a shell of its own, so an `exit`, an `exec` or `set -e` in it ends that "
                      "shell and the status is still written", self.doc)

    def test_the_pid_it_records_is_the_run_s_in_a_shell_with_job_control(self):
        with tempfile.TemporaryDirectory() as d:
            log = self.start(d, "sleep 2\n", job_control=True)
            pid = self.read(Path("%s.pid" % log))
            self.assertIsNotNone(pid, "the wrapper wrote no PID")
            pid = int(pid)
            self.assertTrue(alive(pid), "the recorded PID is gone while its run goes on")
            self.assertEqual((os.getsid(pid), os.getpgid(pid)), (pid, pid), "the recorded PID leads no session and group of its own")
            self.assertEqual(self.read(Path("%s.exit" % log)), "0")
        self.assertIn("The run's PID is the one in `<log>.pid`, once the file has it, not `$!`", self.doc)

    def test_a_run_stopped_with_its_wrapper_leaves_no_status(self):
        with tempfile.TemporaryDirectory() as d:
            log = self.start(d, "sleep 30\n")
            pid = int(self.read(Path("%s.pid" % log)))
            os.killpg(pid, signal.SIGTERM)
            for _ in range(200):
                if not alive(pid):
                    break
                time.sleep(0.05)
            self.assertFalse(alive(pid), "the wrapper outlived its group")
            self.assertFalse(Path("%s.exit" % log).exists(), "a wrapper stopped with its run wrote a status")
        self.assertIn("A wrapper that is gone with no status in `<log>.exit`, read once it is gone, was stopped with its run", self.doc)

    def test_two_launches_in_one_second_get_records_of_their_own(self):
        make = doc_command("knowledge/env_hygiene.md", "mktemp RUN_DIR/logs/")
        self.assertIsNotNone(make, "env_hygiene.md gives no command that makes a launch's log")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "logs").mkdir()
            cmd = make.replace("RUN_DIR", shlex.quote(d)).replace("<tag>", "arm").replace("<time>", "20261125-010203Z")
            logs = [subprocess.run(["bash", "-c", cmd], check=True, capture_output=True, text=True, timeout=30).stdout.strip()
                    for _ in range(2)]
            self.assertNotEqual(logs[0], logs[1])
            self.assertTrue(all(Path(p).is_file() and p.endswith(".log") and "/logs/arm_20261125-010203Z_" in p for p in logs), logs)
        self.assertIn("a launch in the same second as another, a retry's among them, still gets a log of its own", self.doc)

    def test_a_wrapper_that_has_exited_is_gone_though_nobody_reaped_it(self):
        check = doc_command("knowledge/env_hygiene.md", "grep -qs '^State:")
        self.assertIsNotNone(check, "env_hygiene.md gives no check that a wrapper still runs")

        def runs(pid):
            return subprocess.run(["bash", "-c", check.replace("<pid>", str(pid))], timeout=30).returncode == 0

        live, done = subprocess.Popen(["sleep", "30"]), subprocess.Popen(["true"])
        try:
            for _ in range(200):
                if Path("/proc/%d/stat" % done.pid).read_text().rsplit(")", 1)[1].split()[0] == "Z":
                    break
                time.sleep(0.05)
            self.assertTrue(runs(live.pid), "a process that runs is not seen to")
            self.assertFalse(runs(done.pid), "a zombie is seen to run")
            done.wait()
            self.assertFalse(runs(done.pid), "a process that is gone is seen to run")
        finally:
            live.kill()
            live.wait()
            done.wait()
        self.assertIn("Not `kill -0 <pid>`: it succeeds for a wrapper that has exited and that nobody has reaped", self.doc)

    @staticmethod
    def stop(*logs, stdin=False, env=None, grace="1"):
        """scripts/stop_launch.py on logs, with a second of grace: its exit status and what it printed."""
        script = ROOT / "scripts" / "stop_launch.py"
        cmd = [sys.executable, "-" if stdin else str(script)] + [str(log) for log in logs] + ["--grace", grace]
        with open(script, encoding="utf-8") as program:
            out = subprocess.run(cmd, stdin=program if stdin else subprocess.DEVNULL, capture_output=True, text=True,
                                 timeout=60, env=dict(os.environ, **(env or {})))
        return out.returncode, out.stdout + out.stderr

    def pids(self, *paths):
        got = [self.read(Path(p)) for p in paths]
        self.assertNotIn(None, got, "the run did not start what it was to")
        return [int(p) for p in got]

    @staticmethod
    def kill(pids):
        for p in pids:
            if alive(p):
                os.kill(p, signal.SIGKILL)

    def test_a_stop_ends_every_process_of_the_launch(self):
        # A worker that ignores SIGTERM; one whose parent has exited and that leads a session of its own,
        # which only its environment still ties to the launch; and one with no environment, below the script.
        body = ('bash -c \'trap "" TERM; exec sleep 60\' &\necho $! > "$1/stubborn"\n'
                '(setsid sleep 60 & echo $! > "$1/away")\n'
                'env -i sleep 60 &\necho $! > "$1/bare"\nsleep 60\n')
        with tempfile.TemporaryDirectory() as d:
            log = self.start(d, body, [str(Path(d) / "a run")])
            pids = self.pids("%s.pid" % log, "%s/a run/stubborn" % d, "%s/a run/away" % d, "%s/a run/bare" % d)
            try:
                self.assertNotEqual(os.getsid(pids[2]), pids[0], "the worker that left the session is still in it")
                code, out = self.stop(log)
                self.assertEqual(code, 0, out)
                self.assertEqual([p for p in pids if alive(p)], [], "a process of the launch outlived its stop")
            finally:
                self.kill(pids)
        self.assertIn("every process whose environment holds `INFERPILOT_LAUNCH` with one of these logs, whatever became of "
                      "its parent, its session or the wrapper, and what those started", self.doc)
        self.assertIn("SIGKILLs those still there after `--grace` seconds (30 unless given), and exits 0 once none is left", self.doc)

    def test_a_stop_ends_what_a_wrapper_that_exited_left_and_reads_no_pid_from_a_file(self):
        with tempfile.TemporaryDirectory() as d:
            log = self.start(d, 'sleep 60 &\necho $! > "$1/left"\n', [str(Path(d) / "a run")])
            wrapper, left = self.pids("%s.pid" % log, "%s/a run/left" % d)
            # Another process has the recorded PID now, and the log among its arguments.
            stranger = subprocess.Popen(["tail", "-f", str(log)], stdout=subprocess.DEVNULL)
            try:
                self.assertEqual(self.read(Path("%s.exit" % log)), "0")
                for _ in range(200):
                    if not alive(wrapper):
                        break
                    time.sleep(0.05)
                Path("%s.pid" % log).write_text("%d\n" % stranger.pid)
                code, out = self.stop(log, stdin=True)
                self.assertEqual(code, 0, out)
                self.assertFalse(alive(left), "what the wrapper left outlived the stop")
                self.assertTrue(alive(stranger.pid), "a stop signalled the process that has the recorded PID now")
                self.assertEqual(self.stop(Path(d) / "another.log")[0], 2, "a log that does not exist is taken for a stopped launch")
                self.assertEqual(self.stop(log, grace="-1")[0], 2, "a grace below 0 is taken")
            finally:
                stranger.kill()
                stranger.wait()
                self.kill([left])
        self.assertIn("not by a PID read later", self.doc)
        self.assertIn("2 for a log that does not exist", self.doc)
        self.assertIn("`docker exec -i <container> python3 - <log>... < <inferpilot_dir>/scripts/stop_launch.py`", self.doc)

    def test_a_stop_takes_the_launches_it_is_given_together_and_no_other(self):
        with tempfile.TemporaryDirectory() as d:
            logs, pids = [], []
            for name in ("a", "b", "c"):
                (Path(d) / name).mkdir()
                logs.append(self.start(str(Path(d) / name), 'bash -c \'trap "" TERM; exec sleep 60\'\n'))
                pids += self.pids("%s.pid" % logs[-1])
            try:
                code, out = self.stop(logs[0], logs[1])
                self.assertEqual(code, 0, out)
                self.assertEqual([alive(p) for p in pids], [False, False, True], "the stop ended another launch, or left one of its own")
            finally:
                self.stop(*logs)  # the third launch, and what its wrapper started
                self.kill(pids)
        self.assertIn("All the launches of a call go in one command, which takes little more than twice the grace", self.doc)

    def test_a_stop_started_from_a_shell_of_the_launch_ends_the_launch_not_itself(self):
        with tempfile.TemporaryDirectory() as d:
            log = self.start(d, "sleep 60\n")
            pids = self.pids("%s.pid" % log)
            try:
                code, out = self.stop(log, env={"INFERPILOT_LAUNCH": os.path.realpath(log)})
                self.assertEqual(code, 0, out)
                self.assertFalse(alive(pids[0]), "the launch outlived its stop")
            finally:
                self.kill(pids)

    def test_a_stop_that_exits_0_has_not_reached_a_process_with_no_mark_and_no_parent_and_the_gpus_are_checked(self):
        # Started with an empty environment by a shell that exits once the test lets it go: until then its parent ties
        # it to the launch, and a stop would reach it; after that nothing does. Each process of the run stays only while
        # the test's directory is there, and 1200 looks of its own, a minute, at the most: once the test is over, however
        # it ends, they exit by themselves, and it signals none by a number that may be another process's by then.
        stay = 'n=0; while [ -d "$1" ]%s && [ $n -lt 1200 ]; do n=$((n + 1)); sleep 0.05; done'
        body = ('(echo $BASHPID > "$1/shell"\n'
                ' env -i setsid sh -c \'echo $$ > "$1/gone"; %s\' _ "$1" &\n'
                ' %s) &\n'
                '%s\n' % (stay % "", stay % ' && [ ! -e "$1/go" ]', stay % ""))
        with tempfile.TemporaryDirectory() as d:
            log = self.start(d, body, [str(Path(d) / "a run")])
            wrapper, shell, gone = self.pids("%s.pid" % log, "%s/a run/shell" % d, "%s/a run/gone" % d)
            # The shell is let go once it was seen to be the parent, so there is a parent to wait for however slow the
            # machine. Then the wait is until the parent is another: told by its number, not by its environment, since
            # of init, which adopts the process on a host, a user may read none, and a parent that is starting another
            # program shows none for a moment.
            seen = False
            for _ in range(200):
                if int(Path("/proc/%d/stat" % gone).read_text().rsplit(")", 1)[1].split()[1]) != shell:
                    break
                if not seen:
                    seen = True
                    (Path(d) / "a run" / "go").touch()
                time.sleep(0.05)
            else:
                self.fail("the shell that started it is still its parent ten seconds after it was let go")
            self.assertTrue(seen, "the shell that started it was never seen to be its parent: there was nothing to wait for")
            code, out = self.stop(log)
            self.assertEqual(code, 0, out)
            self.assertFalse(alive(wrapper), "the launch outlived its stop")
            self.assertTrue(alive(gone), "the stop reaches such a process: what the documents say of it is out of date")
        self.assertIn("Its exit 0 says the processes it could find are gone, not that the GPUs are free", self.doc)
        self.assertIn("`python3 <inferpilot_dir>/scripts/gpu_status.py --check <gpu_ids>`, where the servers run, before the "
                      "call's first launch and again once the stop exits 0", self.doc)
        self.assertIn("A GPU idle at the first and in use at the second is held by something the call started and the stop did "
                      "not reach", self.doc)
        script = re.sub(r"\s+", " ", (ROOT / "scripts" / "stop_launch.py").read_text())
        self.assertIn("So 0 says the processes it could find are gone, not that the GPUs are free", script)


if __name__ == "__main__":
    unittest.main()
