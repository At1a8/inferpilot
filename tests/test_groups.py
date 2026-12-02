"""The tests split in step with the code (tests/groups.py): every dry-run scenario and every unit test is in
basic or a task group, everything tests/groups.json names exists, inferpilot.js splits into whole
statements, and a change reaches the groups it should. What CI runs side by side adds up: the shards of
the unit tests are all of them, each test in one, and the parts of tests/run_all.sh are all of it. Offline.

    python3 -m unittest discover -s tests
"""
import contextlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import groups as G
from test_readme import ROOT

ALL = set(G.TASKS)


def scenario_names():
    """The name of every scenario of tests/dry_run.mjs: the string that opens its ['name', async () => {...}]
    entry in the scenarios table."""
    src = (ROOT / "tests" / "dry_run.mjs").read_text(encoding="utf-8")
    return re.findall(r"^  \['((?:[^'\\\n]|\\.)*)', async \(\) => \{$", src, re.M)


def scenario_prefixes():
    """What the dry run's --only matches: a scenario's name up to its first colon, whatever is in it. A prefix
    of several words is a prefix like any other: when no group names it, its scenarios run in no group."""
    return {name.split(":")[0] for name in scenario_names()}


def discovered():
    """The name of every unit test there is: module.Class.test."""
    def flat(suite):
        for t in suite:
            yield from flat(t) if isinstance(t, unittest.TestSuite) else [t]
    loader = unittest.TestLoader()
    return [t.id() for t in flat(loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT / "tests")))]


def test_classes():
    return {".".join(name.split(".")[:2]) for name in discovered()}


class PlacementTest(unittest.TestCase):
    def test_every_dry_run_scenario_is_in_exactly_one_group(self):
        placed = {}
        for g in G.GROUPS:
            for p in G.GROUPS[g]["dry_run"]:
                placed.setdefault(p, []).append(g)
        self.assertEqual({}, {p: gs for p, gs in placed.items() if len(gs) > 1}, "in more than one group")
        # Every entry of the table is read, whatever its prefix is made of: one this check passed over would be
        # run by no group, and missed by nobody.
        src = (ROOT / "tests" / "dry_run.mjs").read_text(encoding="utf-8")
        start = src.index("\nconst scenarios = [\n")
        table = src[start:src.index("\n];\n", start)]
        self.assertEqual(len(re.findall(r"^  \[", table, re.M)), len(scenario_names()),
                         "a scenario whose name this check cannot read: write it ['prefix: ...', async () => {")
        self.assertEqual([], [n for n in scenario_names() if ": " not in n], "scenarios without a prefix")
        self.assertEqual([], sorted(scenario_prefixes() - set(placed)), "scenarios no group runs (tests/groups.json)")
        self.assertEqual([], sorted(set(placed) - scenario_prefixes()), "groups.json names scenarios there are none of")

    def test_every_unit_test_is_placed_and_every_placed_one_exists(self):
        classes = test_classes()
        modules = {c.split(".")[0] for c in classes}
        listed = {t for g in G.GROUPS for t in G.GROUPS[g]["unittest"]}
        self.assertEqual([], sorted(t for t in listed if t not in classes | modules), "groups.json names tests there are none of")
        self.assertEqual([], sorted(c for c in classes if c not in listed and c.split(".")[0] not in listed),
                         "tests no group lists: put them in basic or a task group in tests/groups.json")

    def test_every_entry_point_is_in_inferpilot_js(self):
        js = G.script()
        self.assertEqual([], ["%s: %s" % (g, e) for g in G.TASKS for e in G.GROUPS[g]["code"] if e not in js.index])

    def test_a_script_reaches_the_groups_with_its_unit_test(self):
        js = G.script()
        for g in G.TASKS:
            for t in G.GROUPS[g]["unittest"]:
                if t.startswith("test_scripts."):
                    name = re.sub(r"(?<!^)(?=[A-Z])", "_", t.split(".")[1][:-len("Test")]).lower()
                    scripts = sorted((ROOT / "scripts").glob(name + ".*"))
                    self.assertTrue(scripts, "%s is not named after a script (scripts/%s.*)" % (t, name))
                    self.assertIn(g, G.reached("scripts/" + scripts[0].name, None, js), t)

    def test_a_module_reaches_the_groups_with_the_unit_tests_of_the_scripts_that_import_it(self):
        js = G.script()
        for p in sorted((ROOT / "scripts").glob("*.py")):
            for importer in G.importers(p.stem):
                for g in G.TASKS:
                    if G.unit_test_of(importer) in G.GROUPS[g]["unittest"]:
                        self.assertIn(g, G.reached("scripts/" + p.name, None, js), "%s imports %s" % (importer, p.stem))

    def test_inferpilot_js_splits_into_whole_statements(self):
        js = G.script()
        for s in js.stmts:
            for a, b in ("{}", "()", "[]"):
                self.assertEqual(s["code"].count(a), s["code"].count(b), "the statement at line %d is cut" % s["first"])
        lines = (ROOT / "inferpilot.js").read_text(encoding="utf-8").count("\n") + 1
        self.assertEqual(list(range(js.stmts[0]["first"], lines + 1)),
                         [n for s in js.stmts for n in range(s["first"], s["last"] + 1)], "a line in no statement or two")


def workflow_jobs():
    """.github/workflows/tests.yml as {job: its text}."""
    wf = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    parts = re.split(r"^  ([a-z-]+):\n", wf.split("\njobs:\n", 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


class WorkflowTest(unittest.TestCase):
    """.github/workflows/tests.yml: a check per task group, run when the change reaches it, a job that splits
    its unit tests runs every shard of them, and tests-finish waits for every job."""

    def setUp(self):
        self.jobs = workflow_jobs()

    def test_a_job_per_task_group_that_runs_it_when_the_change_reaches_it(self):
        for g in G.TASKS:
            job = self.jobs.get(g, "")
            self.assertIn("name: 'group: %s'" % g, job, "no job for the task group %s" % g)
            self.assertIn("if: contains(fromJSON(needs.changes.outputs.groups), '%s')" % g, job, g)
            self.assertIn("dry-run --only %s)" % g, job, g)
            self.assertRegex(job, r"unittest --only %s( --shard \$\{\{ matrix\.shard \}\})?\n" % g, g)

    def test_a_job_that_splits_its_unit_tests_runs_every_shard_of_them(self):
        split = []
        for name, job in self.jobs.items():
            listed = re.search(r"^ {8}shard: \[(.*?)\]", job, re.M)
            shards = re.findall(r"'([^']*)'", listed.group(1)) if listed else []
            taken = re.findall(r"unittest.*? --shard (.*)", job)
            if not shards and not taken:
                continue
            split.append(name)
            # A shard the matrix leaves out is a part of the tests no check runs, and nothing else says so.
            self.assertEqual(shards, ["%d/%d" % (k, len(shards)) for k in range(1, len(shards) + 1)],
                             "%s: its shards are not 1/n to n/n, each once" % name)
            self.assertGreater(len(shards), 1, name)
            self.assertEqual(taken, ["${{ matrix.shard }}"] * len(re.findall(r"groups\.py unittest", job)),
                             "%s: a unit-test command of a split job that does not take the job's shard" % name)
            # The group's dry run is not split: one shard runs it, and that shard is one of the matrix's.
            dry_runs = re.findall(r"^ {6}- (?:if: (.*)\n {8})?run: node tests/dry_run\.mjs", job, re.M)
            self.assertEqual(dry_runs, ["matrix.shard == '%s'" % shards[0]] * len(dry_runs), name)
        self.assertIn("unit", split, "basic's unit tests are no longer split")
        self.assertIn("      - run: python3 -B tests/groups.py unittest --shard ${{ matrix.shard }}\n", self.jobs["unit"])
        # With fail-fast a failed shard cancels the others, and what they would have shown is lost.
        for name in split + ["oldest"]:
            self.assertIn("      fail-fast: false\n", self.jobs[name], name)

    def test_tests_finish_waits_for_every_job(self):
        needs = re.search(r"needs: \[([^\]]*)\]", self.jobs["finish"]).group(1).split(", ")
        self.assertEqual(sorted(needs), sorted(j for j in self.jobs if j != "finish"))
        self.assertIn("if: always()", self.jobs["finish"])


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.js = G.script()

    def in_js(self, name):
        s = self.js.stmts[self.js.index[name]]
        return G.reached("inferpilot.js", {s["last"]}, self.js)

    def test_inferpilot_js_code_reaches_the_tasks_that_run_it(self):
        self.assertEqual(self.in_js("runScan"), {"scan"})
        self.assertEqual(self.in_js("COLLECT"), {"scan"})
        self.assertEqual(self.in_js("TRIAGE"), {"issue"})
        self.assertEqual(self.in_js("CLASSIFY"), {"ci"})
        self.assertEqual(self.in_js("SPEC"), {"feature", "perf", "kernel"}, "perf and kernel scenarios run feature tasks")
        self.assertEqual(self.in_js("implementAll"), ALL - {"scan"})
        self.assertEqual(self.in_js("deliver"), ALL - {"scan"})

    def test_what_the_main_flow_or_every_task_runs_reaches_every_group(self):
        for name in ("ROUTES", "RUNNERS", "S", "intakeStage", "meta", "finish"):
            self.assertEqual(self.in_js(name), ALL, name)
        last = (ROOT / "inferpilot.js").read_text(encoding="utf-8").count("\n")
        self.assertEqual(G.reached("inferpilot.js", {last}, self.js), ALL)
        self.assertEqual(G.reached("inferpilot.js", None, self.js), ALL)

    def test_files_reach_the_tasks_that_read_them(self):
        cases = {
            "README.md": set(), "README.zh-CN.md": set(), "docs/design.md": set(), "AGENTS.md": set(),
            "inferpilot/bootstrap.py": set(), "tests/test_bootstrap.py": set(), "tests/backend_parity.mjs": set(),
            "roles/scout.md": {"scan"}, "scripts/scan_upstream.py": {"scan"}, "scripts/_github.py": {"issue", "ci", "scan"},
            "knowledge/feature_skills/some-skill/SKILL.md": {"feature"}, "knowledge/kernels/some/x.md": {"kernel"},
            # The dashboard's table, which no role names by its path: a scan's tests read it, and a change to it,
            # the curator's pull request or an edit by hand, runs them. (The curator gives the scan's dashboard to
            # the script that proposes the table, and does not name the file: every task ends with the curator, and
            # the table would reach them all.)
            "knowledge/model_support.json": {"scan"}, "knowledge/model_support.md": {"scan"},
            "roles/intake.md": ALL, "runtime/engine.mjs": ALL, "tests/dry_run.mjs": ALL, "tests/fixtures/answers.mjs": ALL,
            ".github/workflows/tests.yml": ALL, ".github/actions/setup/action.yml": ALL, "tests/groups.json": ALL,
        }
        for path, want in cases.items():
            self.assertEqual(G.reached(path, None, self.js), want, path)
        self.assertLessEqual({"ci", "scan"}, G.reached("tests/test_scripts.py", None, self.js))

    def test_what_changed_comes_from_git_with_its_lines(self):
        def git(*args):
            if args[0] == "merge-base":
                return "abc\n"
            if args[0] == "ls-files":
                return "new notes.txt\0"
            if "--name-only" in args:  # -z: names as they are, however odd
                return "inferpilot.js\0gone.md\0docs/说明 b/x.md\0img.png\0"
            return "\n".join(["diff --git a/inferpilot.js b/inferpilot.js", "--- a/inferpilot.js", "+++ b/inferpilot.js",
                              "@@ -10,2 +10,3 @@ x", "@@ -40 +41,0 @@ y"])
        with mock.patch.object(G, "git", git):
            got = G.changes("origin/main")
        self.assertEqual(got, {"inferpilot.js": {10, 11, 12, 41, 42}, "gone.md": None, "docs/说明 b/x.md": None,
                               "img.png": None, "new notes.txt": None})

    def test_basic_tests_always_run_and_a_groups_only_with_it(self):
        ids = lambda groups: {".".join(t.id().split(".")[:2]) for t in G.unit_tests(groups)}
        none, scan = ids([]), ids(["scan"])
        self.assertIn("test_readme.ReadmeTest", none)
        self.assertNotIn("test_scripts.ScanUpstreamTest", none)
        self.assertIn("test_scripts.ScanUpstreamTest", scan)
        self.assertNotIn("test_scripts.FindSkillTest", scan)
        self.assertEqual(G.dry_run_prefixes(["scan"]), G.GROUPS["basic"]["dry_run"] + ["scan"])
        self.assertEqual(G.dry_run_prefixes(["scan"], only=True), ["scan"])
        self.assertEqual({".".join(t.id().split(".")[:2]) for t in G.unit_tests(["scan"], only=True)}, set(G.GROUPS["scan"]["unittest"]))


class ShardTest(unittest.TestCase):
    """groups.py unittest --shard: the parts of the unit tests CI runs side by side."""

    def test_the_shards_are_all_of_the_tests_each_in_one_and_spread_a_class_over_them(self):
        ids = lambda tests: [t.id() for t in tests]
        every = list(G.unit_tests(G.TASKS))
        self.assertEqual(sorted(ids(every)), sorted(discovered()), "basic's and every group's unit tests are not all of the tests")
        for n in (1, 2, 3, 4, 7):
            parts = [ids(G.shard(every, k, n)) for k in range(1, n + 1)]
            self.assertEqual(sorted(t for part in parts for t in part), sorted(ids(every)), "%d parts: a test in none or in two" % n)
            # The tests that take long are few and in few classes: no part gets two more of a class than another.
            for cls in sorted({".".join(t.split(".")[:2]) for t in ids(every)}):
                sizes = [sum(t.startswith(cls + ".") for t in part) for part in parts]
                self.assertLessEqual(max(sizes) - min(sizes), 1, "%d parts: %s is spread %s" % (n, cls, sizes))
        self.assertEqual(ids(G.shard(every[::-1], 2, 3)), ids(G.shard(every, 2, 3)), "the parts depend on the order the tests come in")

    def test_a_shard_is_taken_of_the_tests_that_were_asked_for(self):
        ids = lambda tests: [t.id() for t in tests]
        for groups, only in (([], False), (["scan"], False), (["feature"], True)):
            whole = list(G.unit_tests(groups, only))
            parts = [ids(G.unit_tests(groups, only, (k, 2))) for k in (1, 2)]
            self.assertEqual(parts, [ids(G.shard(whole, k, 2)) for k in (1, 2)], (groups, only))
            self.assertEqual(sorted(parts[0] + parts[1]), sorted(ids(whole)), (groups, only))

    def main(self, *argv):
        """groups.py's exit status, the unit tests it would have run, and what it said."""
        err = io.StringIO()
        with mock.patch.object(G, "unit_tests", return_value=unittest.TestSuite()) as asked, contextlib.redirect_stderr(err):
            code = G.main(list(argv))
        return code, [tuple(c.args) for c in asked.call_args_list], err.getvalue()

    def test_the_command_takes_the_shard_with_the_groups(self):
        self.assertEqual(self.main("unittest", "--shard", "2/3")[:2], (0, [([], False, (2, 3))]))
        self.assertEqual(self.main("unittest", "scan", "ci", "--shard", "1/2")[:2], (0, [(["scan", "ci"], False, (1, 2))]))
        self.assertEqual(self.main("unittest", "--shard", "3/3", "--only", "feature")[:2], (0, [(["feature"], True, (3, 3))]))
        self.assertEqual(self.main("unittest", "--only", "scan")[:2], (0, [(["scan"], True, None)]))

    def test_a_shard_that_is_no_part_stops_it_before_any_test_runs(self):
        form = "groups.py: --shard takes <k>/<n>, the k-th of n parts, k from 1 to n: "
        once = "groups.py: --shard is given once, for one part"
        dry = "groups.py: --shard splits the unit tests: it goes with unittest, not dry-run"
        # Each is told what is wrong with it: a shard given twice is no group, and the dry run's has no wrong form.
        for argv, said in ((["unittest", "--shard"], form + "none given"), (["unittest", "--shard", "0/3"], form + "not 0/3"),
                           (["unittest", "--shard", "4/3"], form + "not 4/3"), (["unittest", "--shard", "1/0"], form + "not 1/0"),
                           (["unittest", "--shard", "2"], form + "not 2"), (["unittest", "--shard", "1/3/5"], form + "not 1/3/5"),
                           (["unittest", "--shard", "-1/3"], form + "not -1/3"), (["unittest", "--shard", "1/3 "], form + "not 1/3 "),
                           (["unittest", "--only", "scan", "--shard", "scan"], form + "not scan"),
                           (["unittest", "scan", "--shard", "--only"], form + "not --only"),
                           (["unittest", "--shard", "1/2", "--shard", "2/2"], once), (["unittest", "--shard", "--shard", "1/2"], once),
                           (["unittest", "scan", "--shard", "1/2", "--only", "--shard"], once),
                           (["dry-run", "--shard", "1/2"], dry), (["dry-run", "scan", "--shard"], dry),
                           (["dry-run", "--only", "scan", "--shard", "4/3"], dry)):
            code, asked, out = self.main(*argv)
            self.assertEqual((code, asked, out.rstrip("\n")), (2, [], said), argv)


FAKE_TOOL = """#!/bin/sh
printf '%%s\\n' "%(name)s $*" >> "$CALLS"
case "$*" in
  *"groups.py select --all") echo "%(groups)s" ;;
  *"groups.py select --changed "*) echo "scan" ;;
  *"groups.py select --group "*) echo "perf kernel" ;;
  *"groups.py dry-run "*) echo "setup,scan" ;;
esac
[ -z "$FAKE_FAIL" ] || case "$*" in *"$FAKE_FAIL"*) echo "it failed here"; exit 1 ;; esac
"""


TOOLS = ("bash", "date", "dirname", "grep", "sed", "tail")  # what tests/run_all.sh and tests/syntax.sh themselves call


@unittest.skipUnless(all(shutil.which(tool) for tool in TOOLS), "needs " + ", ".join(TOOLS))
class RunAllTest(unittest.TestCase):
    """tests/run_all.sh with a python3, a node and a shellcheck that only record how they were called: the
    steps --step leaves, the part of the unit tests --shard takes, and the parts CI runs on the oldest
    versions, which are together all of it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin, self.calls = Path(tmp.name) / "bin", Path(tmp.name) / "calls"
        self.bin.mkdir()
        for tool in TOOLS:  # by its full path: one from the current directory, as PATH may give, leads nowhere from this one
            (self.bin / tool).symlink_to(Path(shutil.which(tool)).resolve())
        for name in ("python3", "node", "shellcheck"):
            (self.bin / name).write_text(FAKE_TOOL % {"name": name, "groups": " ".join(G.TASKS)})
            (self.bin / name).chmod(0o755)

    def run_all(self, *args, fail=""):
        """Its exit status, the steps it ran as (ok or FAIL, name), the commands of those steps, and its output."""
        self.calls.write_text("")
        r = subprocess.run(["bash", str(ROOT / "tests" / "run_all.sh"), *args], capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL, env={"PATH": str(self.bin), "CALLS": str(self.calls), "FAKE_FAIL": fail})
        steps = re.findall(r"^(ok|FAIL) +(.*?) +(?:\d+\.\d s|exit \d+)", r.stdout, re.M)
        calls = [c for c in self.calls.read_text().splitlines() if re.match(r"(node tests/|python3 -B .*unittest|shellcheck )", c)]
        return r.returncode, steps, calls, r.stdout + r.stderr

    def test_a_tool_path_names_from_the_current_directory_is_linked_by_its_full_path(self):
        found = shutil.which
        with mock.patch.object(shutil, "which", lambda tool: os.path.relpath(found(tool))):  # as PATH=tools:/usr/bin gives it
            self.setUp()
        for tool in TOOLS:  # a link reads its target from its own directory: only a full path leads from there to the tool
            self.assertTrue(os.path.isabs(os.readlink(self.bin / tool)), "%s -> %s" % (tool, os.readlink(self.bin / tool)))
            self.assertTrue(os.path.samefile(self.bin / tool, found(tool)), tool)
        self.assertEqual(self.run_all("--step", "runner")[:2], (0, [("ok", "runner (tests/runtime_selftest.mjs)")]))

    def test_without_step_it_runs_every_step(self):
        code, steps, calls, out = self.run_all()
        self.assertEqual(code, 0, out)
        self.assertEqual(steps, [("ok", name) for name in (
            "syntax: inferpilot.js, runtime, tests", "syntax: shell scripts", "syntax: Python", "shellcheck: shell scripts",
            "runner (tests/runtime_selftest.mjs)", "both backends (tests/backend_parity.mjs)", "dry run: all (tests/dry_run.mjs)",
            "unit tests: all")])
        self.assertEqual([c for c in calls if not c.startswith("shellcheck ")],
                         ["node tests/runtime_selftest.mjs", "node tests/backend_parity.mjs", "node tests/dry_run.mjs",
                          "python3 -B -m unittest discover -s tests"])
        self.assertIn("all 8 steps passed", out)

    def test_every_step_it_takes_runs_when_named_and_the_steps_named_one_by_one_are_the_whole_run(self):
        names = re.search(r'^STEPS="(.*)"$', (ROOT / "tests" / "run_all.sh").read_text(encoding="utf-8"), re.M).group(1).split()
        self.assertGreater(len(names), 1)
        _, whole, _, _ = self.run_all()
        ran = []
        for name in names:
            code, steps, _, out = self.run_all("--step", name)
            self.assertEqual(code, 0, out)
            self.assertTrue(steps, "--step %s is taken and runs nothing" % name)
            ran += steps
        self.assertEqual(sorted(ran), sorted(whole), "a step no name runs, or one that two names run")
        self.assertEqual(self.run_all("--step", ",".join(names))[1], whole)

    def test_step_leaves_only_the_steps_it_names_whichever_groups_run(self):
        code, steps, calls, out = self.run_all("--step", "unit,runner")
        self.assertEqual((code, [name for _, name in steps]), (0, ["runner (tests/runtime_selftest.mjs)", "unit tests: all"]), out)
        for between in (" ", "\t", "\n", ",\t", " , ", ",,"):  # however they are kept apart, the names checked are the names run
            self.assertEqual(self.run_all("--step", "unit%srunner" % between)[:2], (0, steps), repr(between))
        code, steps, calls, out = self.run_all("--group", "perf,kernel", "--step", "dry-run")
        self.assertEqual((code, steps), (0, [("ok", "dry run: basic and those groups")]), out)
        self.assertEqual(calls, ["node tests/dry_run.mjs --only setup,scan"])
        self.assertIn("the step passed", out)
        code, steps, calls, out = self.run_all("--step", "syntax,shellcheck", "--changed")
        self.assertEqual((code, len(steps), calls[1:]), (0, 4, []), out)
        self.assertIn("what changed since origin/main:", out)

    def test_shard_takes_a_part_of_the_unit_tests_of_the_groups_that_run(self):
        every = " ".join(G.TASKS)
        some = "unit tests: basic and those groups"
        for args, name, command in (
                (["--step", "unit", "--shard", "2/3"], "unit tests: all, part 2/3", "unittest %s --shard 2/3" % every),
                (["--changed", "base", "--step", "unit", "--shard", "1/3"], some + ", part 1/3", "unittest scan --shard 1/3"),
                (["--shard", "2/2", "--step", "unit", "--group", "perf,kernel"], some + ", part 2/2", "unittest perf kernel --shard 2/2"),
                (["--changed", "--step", "unit"], some, "unittest scan")):
            code, steps, calls, out = self.run_all(*args)
            self.assertEqual((code, steps, calls), (0, [("ok", name)], ["python3 -B tests/groups.py " + command]), out)

    def test_a_step_that_fails_fails_it_and_the_others_still_run(self):
        code, steps, _, out = self.run_all("--step", "runner,backends,dry-run", fail="runtime_selftest")
        self.assertEqual(code, 1, out)
        self.assertEqual([status for status, _ in steps], ["FAIL", "ok", "ok"], out)
        self.assertIn("      it failed here", out)
        self.assertIn("1 of 3 steps failed: runner (tests/runtime_selftest.mjs)", out)

    def test_what_it_cannot_do_as_asked_stops_it_before_any_step(self):
        usage, unit = "the steps: syntax shellcheck runner backends dry-run unit", "give it with --step unit"
        for args, said in ((["--step", "nope"], "no step nope; " + usage), (["--step", "runner,units"], "no step units; " + usage),
                           (["--step", "unit\trunne"], "no step runne; " + usage), (["--step", "*"], "no step *; " + usage),
                           (["--step", ","], usage), (["--step", " \t\n"], usage), (["--step"], usage),
                           (["--step", "unit", "--step", "runner"], usage),
                           (["--shard", "1/3"], unit), (["--step", "runner", "--shard", "1/3"], unit),
                           (["--step", "unit", "--shard", "1/3", "--shard", "2/3"], usage), (["--step", "unit", "--shard"], usage),
                           (["--group"], usage), (["--group", "perf", "--changed"], usage), (["--changed", "base", "--group", "perf"], usage),
                           (["--all"], usage), (["perf"], usage)):
            code, steps, calls, out = self.run_all(*args)
            self.assertEqual((code, steps, calls), (2, [], []), args)
            self.assertIn(said, out, args)
        # What it prints of its own use is taken from the lines at its head by their numbers: these are those lines.
        self.assertEqual([line.split("#")[0].strip() for line in self.run_all("--all")[3].splitlines()],
                         ["tests/run_all.sh", "tests/run_all.sh --changed [<base>]", "tests/run_all.sh --group perf,kernel",
                          "... --step runner,unit", "... --step unit --shard 2/3", usage])

    def test_a_run_of_no_step_fails(self):
        (self.bin / "shellcheck").unlink()
        code, steps, _, out = self.run_all("--step", "shellcheck")
        self.assertEqual((code, steps), (1, []), out)
        self.assertIn("no step ran", out)
        code, steps, _, out = self.run_all("--step", "shellcheck,runner")
        self.assertEqual((code, steps), (0, [("ok", "runner (tests/runtime_selftest.mjs)")]), out)

    def test_the_parts_ci_runs_on_the_oldest_versions_are_together_all_of_it(self):
        job = workflow_jobs()["oldest"]
        parts = re.findall(r"^ {10}- '(.*)'$", job.split("        part:", 1)[1].split("\n    steps:\n")[0], re.M)
        self.assertGreater(len(parts), 1, "run_all.sh on the oldest versions is no longer split")
        self.assertIn('          tests/run_all.sh "$@" ${{ matrix.part }}\n', job)
        self.assertIn('then set -- --changed "origin/$BASE"; else set --; fi\n', job)
        for select in ([], ["--changed", "base"]):  # a push to main, and a pull request
            _, whole, _, out = self.run_all(*select)
            ran, shards = [], []
            for part in parts:
                code, steps, _, out = self.run_all(*select, *part.split())
                self.assertEqual(code, 0, "%s: %s" % (part, out))
                for _, name in steps:
                    name, _, shard = name.partition(", part ")
                    ran.append(name)
                    shards += [shard] if shard else []
            unit = whole[-1][1]
            self.assertEqual(sorted(name for name in ran if name != unit), sorted(name for _, name in whole[:-1]),
                             "a step no part runs, or one that two run")
            self.assertEqual((sorted(shards), ran.count(unit)),
                             (sorted("%d/%d" % (k, len(shards)) for k in range(1, len(shards) + 1)), len(shards)),
                             "the unit tests' parts are not 1/n to n/n, each once")
            self.assertGreater(len(shards), 1)


if __name__ == "__main__":
    unittest.main()
