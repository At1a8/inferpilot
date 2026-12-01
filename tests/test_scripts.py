"""Offline unit tests for the scan and audit scripts (no network, no GPU).

    python3 -m unittest discover -s tests -p 'test_*.py'
"""
import argparse
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import audit_host_syncs  # noqa: E402
import audit_platform_gates  # noqa: E402
import baseline_cache  # noqa: E402
import check_framework_skills  # noqa: E402
import latest_image  # noqa: E402
import daily_report  # noqa: E402
import leak_scan  # noqa: E402
import model_support  # noqa: E402
import find_skill  # noqa: E402
import gpu_status  # noqa: E402
import harness  # noqa: E402
import propose_knowledge  # noqa: E402
import retry  # noqa: E402
import run_lock  # noqa: E402
import scan_ci  # noqa: E402
import scan_issues  # noqa: E402
import scan_upstream  # noqa: E402
import share_daily_report  # noqa: E402
import weekly_report  # noqa: E402


def dashboard(store=None):
    """The model support dashboard as a scan's daily report carries it: the repository's, written with no network.
    It says when it was made, so no two of them are the same text."""
    dash, state = model_support.refresh(store or model_support.load_store(), github=False)
    return model_support.render(state, dash)


class CheckFrameworkSkillsTest(unittest.TestCase):
    INDEX = textwrap.dedent("""\
        | Role | Phase | Skills | When to read |
        |---|---|---|---|
        | implementer | implement | `write-sglang-test`, `gone-skill` | a `not-a-skill` flag in this column is ignored |
        | investigator | investigate | `debug-cuda-crash` | crashes |

        Not used by InferPilot: `cookbook-migrate-model`.
        """)

    def test_drift(self):
        with tempfile.TemporaryDirectory() as d:
            for rel in (".agents/skills/write-sglang-test", ".agents/skills/debug-cuda-crash",
                        ".agents/skills/cookbook-migrate-model", ".agents/skills/new-skill",
                        "python/sglang/multimodal_gen/.agents/skills/sglang-diffusion-add-model"):
                Path(d, rel).mkdir(parents=True)
                Path(d, rel, "SKILL.md").write_text("---\nname: x\n---\n")
            Path(d, ".agents/skills/no-skill-md").mkdir(parents=True)
            self.assertEqual(check_framework_skills.table_names(self.INDEX),
                             ["debug-cuda-crash", "gone-skill", "write-sglang-test"])
            r = check_framework_skills.check(self.INDEX, d)
            self.assertEqual(r["missing"], ["gone-skill"])
            self.assertEqual(r["unindexed"], ["new-skill", "sglang-diffusion-add-model"])
            self.assertEqual(r["present"], 5)
            # A check for whoever keeps the index ends with 1 when a named skill is missing. For a scan the drift
            # is a result it collects: a step that does not end with 0 is run again and then ends the scan, which a
            # finding must not do. What cannot be read is an error either way.
            index, out = Path(d, "skills.md"), Path(d, "drift.json")
            index.write_text(self.INDEX)

            def run(*args):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                    return check_framework_skills.main(["--framework-dir", d, "--index", str(index), "--out", str(out), *args]), err.getvalue()

            self.assertEqual(run()[0], 1)
            self.assertEqual((run("--report")[0], json.loads(out.read_text())["missing"]), (0, ["gone-skill"]))
            index.write_text(self.INDEX.replace("`gone-skill`", "`new-skill`"))
            self.assertEqual((run()[0], run("--report")[0]), (0, 0), "nothing missing")
            for flags in ((), ("--report",)):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(check_framework_skills.main(["--framework-dir", str(Path(d, "gone")), "--index", str(index), *flags]), 2)
                    self.assertEqual(check_framework_skills.main(["--framework-dir", d, "--index", str(Path(d, "no_index.md")), *flags]), 2)
                self.assertIn("is no directory", err.getvalue())


class FindSkillTest(unittest.TestCase):
    INDEX = textwrap.dedent("""\
        # comment
        schema: {id, file, tags, match, depends_on, validation_status}

        skills:
        - id: fly-dspark
          file: fly-dspark/SKILL.md
          tags: [fly, speculative decoding, dspark]
          match:
            framework: sglang
            feature: fly_speculative_verification
            model_arch: [deepseek_v4]      # DeepSeek-V4.1
            platforms: [rocm-gfx950]
          depends_on: [vllm-project/vllm#53987]
          validation_status: draft
        - id: hisparse-v2
          file: hisparse-v2/SKILL.md
          tags: [hisparse, sparse attention, speculative decoding]
          match:
            feature: hisparse_v2
            model_arch: [deepseek_v4]
          validation_status: validated
        """)

    def find(self, query):
        with tempfile.TemporaryDirectory() as d:
            index = Path(d, "index.yaml")
            index.write_text(self.INDEX)
            Path(d, "fly-dspark").mkdir()
            Path(d, "fly-dspark", "SKILL.md").write_text('---\nid: fly-dspark\ntitle: "FLy on DSPARK"\n---\n')
            return find_skill.find(query, index)

    def test_parse(self):
        with tempfile.TemporaryDirectory() as d:
            index = Path(d, "index.yaml")
            index.write_text(self.INDEX)
            fly = find_skill.load_index(index)[0]
        self.assertEqual(fly["tags"], ["fly", "speculative decoding", "dspark"])
        self.assertEqual(fly["feature"], "fly_speculative_verification")
        self.assertEqual(fly["model_arch"], ["deepseek_v4"])
        self.assertEqual(fly["depends_on"], ["vllm-project/vllm#53987"])

    def test_tags_id_and_feature_find_a_skill(self):
        for query in ("FLy", "DSPARK verify", "bring fly_speculative_verification to AMD", "Fly-DSpark"):
            with self.subTest(query=query):
                found = self.find(query)
                self.assertEqual([s["id"] for s in found], ["fly-dspark"])
                self.assertEqual(found[0]["title"], "FLy on DSPARK")
        self.assertEqual([s["id"] for s in self.find("HiSparse_V2 port")], ["hisparse-v2"])

    def test_whole_words_and_no_match_on_model_alone(self):
        self.assertEqual(self.find("a flywheel for sparse attentions"), [])
        self.assertEqual(self.find("DeepSeek-V4.1 decode is slow on rocm-gfx950"), [])

    def test_order(self):
        # Both have one feature hit; the model breaks no tie here, the status does.
        self.assertEqual([s["id"] for s in self.find("speculative decoding")], ["hisparse-v2", "fly-dspark"])
        found = self.find("speculative decoding with FLy for DeepSeek-V4")
        self.assertEqual([s["id"] for s in found], ["fly-dspark", "hisparse-v2"])
        self.assertEqual(found[0]["matched"], ["fly", "speculative decoding", "deepseek_v4"])

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as d:
            index = Path(d, "index.yaml")
            index.write_text(self.INDEX)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(find_skill.main(["--index", str(index), "--json", "DSPARK"]), 0)
            self.assertEqual([s["id"] for s in json.loads(out.getvalue())], ["fly-dspark"])
            out = io.StringIO()
            with redirect_stdout(out):
                find_skill.main(["--index", str(index), "nothing", "here"])
            self.assertIn("no feature skill matches", out.getvalue())

    def test_the_real_index(self):
        skills = find_skill.load_index(find_skill.INDEX)
        self.assertTrue(skills)
        for entry in skills:
            with self.subTest(skill=entry["id"]):
                self.assertTrue(entry.get("tags"), "every skill needs tags")
                front = (find_skill.INDEX.parent / entry["file"]).read_text(encoding="utf-8").split("\n---", 1)[0]
                tags = re.search(r"^tags: \[(.*)\]", front, re.M)
                self.assertIsNotNone(tags, "the SKILL.md frontmatter needs the same tags")
                self.assertEqual([t.strip() for t in tags[1].split(",")], entry["tags"])
        self.assertIn("hisparse-v2", [s["id"] for s in find_skill.find("sparse attention")])


class LatestImageTest(unittest.TestCase):
    TAGS = [  # as Docker Hub lists them, newest push first
        {"name": "v0.5.23-rocm720-mi30x-20261104", "last_updated": "2026-11-04T12:40:00Z"},
        {"name": "miles-rocm10-mi35x", "last_updated": "2026-11-04T11:31:00Z"},
        {"name": "miles-rocm10-mi35x-20261104", "last_updated": "2026-11-04T11:30:58Z"},
        {"name": "v0.5.23-rocm10-mi35x-20261103", "last_updated": "2026-11-03T12:00:52Z"},
        {"name": "v0.5.23-rocm10-mi30x-20261103", "last_updated": "2026-11-03T11:44:58Z"},
        {"name": "v0.5.22-rocm10-mi35x-20261021", "last_updated": "2026-11-03T09:00:00Z"},  # re-pushed
        {"name": "v0.5.22.post1-rocm10-mi35x-20261103", "last_updated": "2026-11-03T08:00:00Z"},
        {"name": "v0.5.23-rocm10-mi35x-20261103-debug", "last_updated": "2026-11-03T13:00:00Z"},
    ]

    def test_newest_daily_build_of_the_variant(self):
        self.assertEqual(latest_image.pick(self.TAGS, "rocm10-mi35x"), "v0.5.23-rocm10-mi35x-20261103")
        self.assertEqual(latest_image.pick(self.TAGS, "rocm10-mi30x"), "v0.5.23-rocm10-mi30x-20261103")
        self.assertEqual(latest_image.pick(self.TAGS, "rocm720-mi30x"), "v0.5.23-rocm720-mi30x-20261104")

    def test_miles_and_other_tags_never_count(self):
        miles = [t for t in self.TAGS if t["name"].startswith("miles")]
        self.assertEqual(latest_image.pick(miles, "rocm10-mi35x"), "")
        self.assertIsNone(latest_image.daily_key("v0.5.23-rocm10-mi35x-20261103-debug", "rocm10-mi35x"))
        self.assertIsNone(latest_image.daily_key("v0.5.23-rocm10-mi35xx-20261103", "rocm10-mi35x"))
        self.assertEqual(latest_image.daily_key("v0.5.22.post1-rocm10-mi35x-20261103", "rocm10-mi35x"),
                         ("20261103", (0, 5, 22)))

    def test_newest_date_of_one_exact_base(self):
        # A CI lane takes the newest date of its own base tag (release, ROCm and GPU). The newest of the variant
        # goes by the date: an older release built later wins it, and is an image the lane never ran.
        tags = self.TAGS + [{"name": "v0.5.22-rocm10-mi35x-20261104", "last_updated": "2026-11-04T09:00:00Z"},
                            {"name": "v0.5.23-rocm10-mi35x-20261101", "last_updated": "2026-11-05T12:00:00Z"}]  # re-pushed
        self.assertEqual(latest_image.pick(tags, "rocm10-mi35x"), "v0.5.22-rocm10-mi35x-20261104", "by the date, whatever the release")
        self.assertEqual(latest_image.pick_base(tags, "v0.5.23-rocm10-mi35x"), "v0.5.23-rocm10-mi35x-20261103")
        self.assertEqual(latest_image.pick_base(tags, "v0.5.22-rocm10-mi35x"), "v0.5.22-rocm10-mi35x-20261104")
        # a release and its .post1 are two bases, and a tag with something after the date is no daily one
        self.assertEqual(latest_image.pick_base(tags, "v0.5.22.post1-rocm10-mi35x"), "v0.5.22.post1-rocm10-mi35x-20261103")
        self.assertIsNone(latest_image.base_date("v0.5.22.post1-rocm10-mi35x-20261103", "v0.5.22-rocm10-mi35x"))
        self.assertIsNone(latest_image.base_date("v0.5.23-rocm10-mi35x-20261103-debug", "v0.5.23-rocm10-mi35x"))
        self.assertIsNone(latest_image.base_date("v0.5.23-rocm10-mi35x", "v0.5.23-rocm10-mi35x"))
        self.assertIsNone(latest_image.base_date("v0.5.23-rocm10-mi35xx-20261103", "v0.5.23-rocm10-mi35x"), "the base whole, not a prefix")
        self.assertEqual(latest_image.pick_base(tags, "v0.5.24-rocm10-mi35x"), "", "the registry has no image of that base")

    def test_the_command_answers_for_a_base_or_for_a_variant(self):
        tags = self.TAGS + [{"name": "v0.5.22-rocm10-mi35x-20261104", "last_updated": "2026-11-04T09:00:00Z"}]
        asked = []

        def fetch(repo, name, timeout, pages=2, since=""):
            asked.append((name, since))
            return tags

        def run(*argv):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(latest_image, "fetch", fetch), redirect_stdout(out), redirect_stderr(err), \
                    mock.patch.object(latest_image, "today", lambda: latest_image.dt.date(2026, 11, 10)):
                code = latest_image.main(list(argv))
            return code, out.getvalue().strip(), err.getvalue().strip()

        self.assertEqual(run("--variant", "rocm10-mi35x"), (0, "rocm/sgl-dev:v0.5.22-rocm10-mi35x-20261104", ""))
        self.assertEqual(run("--base", "v0.5.23-rocm10-mi35x"), (0, "rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261103", ""))
        self.assertEqual(asked, [("rocm10-mi35x", ""), ("v0.5.23-rocm10-mi35x", "")], "the registry is asked for the tags of the base")
        code, out, err = run("--base", "v0.5.24-rocm10-mi35x")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no rocm/sgl-dev tag of the base v0.5.24-rocm10-mi35x", err)
        # A lane looks for its base among today and the six days before, and then falls back to another release:
        # on 2026-11-10 the base's last build, of 2026-11-03, is no answer, and the variant's newest of those days is.
        code, out, err = run("--base", "v0.5.23-rocm10-mi35x", "--days", "7")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no rocm/sgl-dev tag of the base v0.5.23-rocm10-mi35x dated in the last 7 days", err)
        self.assertEqual(run("--base", "v0.5.23-rocm10-mi35x", "--days", "8"), (0, "rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261103", ""))
        self.assertEqual(run("--variant", "rocm10-mi35x", "--days", "7"), (0, "rocm/sgl-dev:v0.5.22-rocm10-mi35x-20261104", ""))
        self.assertEqual(asked[-1], ("rocm10-mi35x", "2026-11-03"), "and the pages are read back to the day before the first of them")
        # A tag dated after today is one a lane does not look for: it probes today and the days before.
        tags.append({"name": "v0.5.23-rocm10-mi35x-20261111", "last_updated": "2026-11-10T20:00:00Z"})
        self.assertEqual(run("--base", "v0.5.23-rocm10-mi35x"), (0, "rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261111", ""))
        code, out, err = run("--base", "v0.5.23-rocm10-mi35x", "--days", "7")
        self.assertEqual((code, out), (1, ""), "tomorrow's tag is no answer within the days a lane looks back")
        self.assertEqual(run("--variant", "rocm10-mi35x", "--days", "7"), (0, "rocm/sgl-dev:v0.5.22-rocm10-mi35x-20261104", ""))
        tags.pop()
        code, out, err = run("--variant", "rocm10-mi35x", "--days", "6")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no daily rocm/sgl-dev tag for rocm10-mi35x dated in the last 6 days", err)
        # A base given blank is an unresolved base: never the default variant's image with exit 0. Nothing is looked up.
        lookups = len(asked)
        for argv in (("--base", ""), ("--base", "  "), ("--days", "0"), ("--base", "v0.5.23-rocm10-mi35x", "--days", "-1")):
            with self.assertRaises(SystemExit) as stop:
                run(*argv)
            self.assertEqual(stop.exception.code, 2, argv)
        self.assertEqual(len(asked), lookups)

    def test_only_the_days_a_lane_looks_back_count(self):
        tags = self.TAGS + [{"name": "v0.5.22-rocm10-mi35x-20261104", "last_updated": "2026-11-04T09:00:00Z"}]
        self.assertEqual(latest_image.pick_base(tags, "v0.5.23-rocm10-mi35x", "20261103"), "v0.5.23-rocm10-mi35x-20261103")
        self.assertEqual(latest_image.pick_base(tags, "v0.5.23-rocm10-mi35x", "20261104"), "", "its last build is older")
        self.assertEqual(latest_image.pick(tags, "rocm10-mi35x", "20261104"), "v0.5.22-rocm10-mi35x-20261104")
        self.assertEqual(latest_image.pick(tags, "rocm10-mi35x", "20261105"), "")
        # the newest date that counts is today's: a later one is not looked for
        self.assertEqual(latest_image.pick(tags, "rocm10-mi35x", "20261101", "20261103"), "v0.5.23-rocm10-mi35x-20261103")
        self.assertEqual(latest_image.pick_base(tags, "v0.5.22-rocm10-mi35x", "20261101", "20261103"), "")
        self.assertEqual(latest_image.pick_base(tags, "v0.5.22-rocm10-mi35x", "20261101", "20261104"), "v0.5.22-rocm10-mi35x-20261104")
        with mock.patch.object(latest_image, "today", lambda: latest_image.dt.date(2026, 11, 10)):
            self.assertEqual(latest_image.window(7), ("20261104", "20261110", "2026-11-03"),
                             "today and the six days before; pushes from the day before")
            self.assertEqual(latest_image.window(1), ("20261110", "20261110", "2026-11-09"))

    def test_every_page_that_holds_a_push_of_those_days_is_read(self):
        # Docker Hub lists tags by push time. Without --days two pages are read; with it, every page down to the
        # first push older than the window, and a list too long to read to that point fails: it is never cut short.
        def hub(pushed):  # one tag a page; the last page has no next
            return {"page%d" % n: {"results": [{"name": "v0.5.23-rocm10-mi35x-202611%02d" % n, "last_updated": day + "T12:00:00Z"}],
                                   "next": "page%d" % (n + 1) if n < len(pushed) else None}
                    for n, day in enumerate(pushed, 1)}

        def read(pages, **kw):
            served = []

            def urlopen(url, timeout=0):
                key = url if url in pages else "page1"
                served.append(key)
                return io.BytesIO(json.dumps(pages[key]).encode())

            with mock.patch.object(latest_image.urllib.request, "urlopen", urlopen):
                return [t["name"][-2:] for t in latest_image.fetch("rocm/sgl-dev", "v0.5.23-rocm10-mi35x", 1, **kw)], served

        days = ["2026-11-09", "2026-11-08", "2026-11-07", "2026-11-02", "2026-11-01"]
        self.assertEqual(read(hub(days)), (["01", "02"], ["page1", "page2"]), "two pages without a window")
        self.assertEqual(read(hub(days), since="2026-11-03"), (["01", "02", "03", "04"], ["page1", "page2", "page3", "page4"]),
                         "every page down to the first push older than the window")
        self.assertEqual(read(hub(days[:3]), since="2026-11-03")[1], ["page1", "page2", "page3"], "or to the end of the list")
        with mock.patch.object(latest_image, "MAX_PAGES", 3):
            self.assertEqual(read(hub(days[:3]), since="2026-11-03")[1], ["page1", "page2", "page3"], "a list that ends at the limit is whole")
            with self.assertRaisesRegex(ValueError, "more than 3 pages of tags pushed since 2026-11-03"):
                read(hub(days), since="2026-11-03")
            # the command says so and prints no image
            out, err = io.StringIO(), io.StringIO()
            pages = hub(days)
            with mock.patch.object(latest_image.urllib.request, "urlopen", lambda url, timeout=0: io.BytesIO(
                    json.dumps(pages[url if url in pages else "page1"]).encode())), redirect_stdout(out), redirect_stderr(err), \
                    mock.patch.object(latest_image, "today", lambda: latest_image.dt.date(2026, 11, 10)):
                code = latest_image.main(["--base", "v0.5.23-rocm10-mi35x", "--days", "7"])
            self.assertEqual((code, out.getvalue()), (1, ""))
            self.assertIn("the lookup would be cut short", err.getvalue())

    def test_compare_with_the_newest_of_the_same_variant(self):
        self.assertEqual(latest_image.parse_daily("rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261102"),
                         ("rocm/sgl-dev", "rocm10-mi35x", "20261102"))
        self.assertIsNone(latest_image.parse_daily("rocm/sgl-dev:miles-rocm10-mi35x-20261104"))
        self.assertIsNone(latest_image.parse_daily("my/custom:latest"))
        cmp = latest_image.compare
        self.assertEqual(cmp("rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261102", self.TAGS), "older rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261103")
        self.assertEqual(cmp("rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261103", self.TAGS), "current")
        self.assertEqual(cmp("rocm/sgl-dev:v0.5.23-rocm720-mi30x-20261104", self.TAGS), "current", "a variant against its own newest")
        self.assertEqual(cmp("rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261102", None), "unknown", "Docker Hub not readable")
        self.assertEqual(cmp("my/custom:latest", self.TAGS), "not-daily")


class WeeklyReportTest(unittest.TestCase):
    """scripts/weekly_report.py: the range and what the weekly report counts; GitHub and git are mocked."""

    NOW = weekly_report.dt.datetime(2026, 11, 24, 9, 57, tzinfo=weekly_report.UTC8)

    def test_by_default_from_seven_days_back_at_midnight_to_now(self):
        start, end = weekly_report.window(now=self.NOW)
        self.assertEqual((start.isoformat(), end), ("2026-11-17T00:00:00+08:00", self.NOW))

    def test_a_range_given_as_dates_or_times_in_utc8(self):
        start, end = weekly_report.window(now=self.NOW, since="2026-11-17", until="2026-11-23")
        self.assertEqual((start.isoformat(), end.isoformat()), ("2026-11-17T00:00:00+08:00", "2026-11-24T00:00:00+08:00"))
        start, end = weekly_report.window(now=self.NOW, since="2026-11-17 08:30", until="2026-11-24T10:00Z")
        self.assertEqual((start.isoformat(), end.isoformat()), ("2026-11-17T08:30:00+08:00", "2026-11-24T18:00:00+08:00"))

    def test_an_end_alone_takes_the_seven_days_before_it(self):
        start, end = weekly_report.window(now=self.NOW, until="2026-11-16")
        self.assertEqual((start.isoformat(), end.isoformat()), ("2026-11-10T00:00:00+08:00", "2026-11-17T00:00:00+08:00"))

    def test_an_empty_range_is_refused(self):
        with self.assertRaises(ValueError):
            weekly_report.window(now=self.NOW, since="2026-11-24 10:00")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(weekly_report.main(["--since", "2026-11-24", "--until", "2026-11-20"]), 2)
        self.assertIn("empty", err.getvalue())

    @staticmethod
    def pull(n, created, merged=None, closed=None, head="b", title="t", state=None):
        return {"number": n, "title": title, "user": {"login": "u"}, "html_url": "h%d" % n, "head": {"ref": head},
                "created_at": created, "merged_at": merged, "closed_at": closed or merged,
                "state": state or ("closed" if closed or merged else "open")}

    @staticmethod
    def events(**by_number):
        """Issue events by number: n7=[("closed", "2026-11-20T00:00:00Z"), ...]."""
        table = {int(k[1:]): [{"event": e, "created_at": t} for e, t in v] for k, v in by_number.items()}
        return lambda n: table.get(n, [])

    def test_a_pull_request_s_state_is_its_state_at_the_range_s_end(self):
        start, end = weekly_report.window(now=self.NOW)
        pulls = [self.pull(1, "2026-11-10T00:00:00Z", merged="2026-11-16T15:59:59Z"),  # 23:59:59 UTC+8, the day before
                 self.pull(2, "2026-11-10T00:00:00Z", merged="2026-11-16T16:00:00Z"),  # 00:00 UTC+8, the first second
                 self.pull(3, "2026-11-18T00:00:00Z", closed="2026-11-19T00:00:00Z"),
                 self.pull(4, "2026-11-23T00:00:00Z"),
                 self.pull(5, "2026-11-12T00:00:00Z", closed="2026-11-24T02:00:00Z"),  # closed after the end
                 self.pull(6, "2026-11-24T02:00:00Z"),                                 # opened after the end
                 self.pull(7, "2026-11-12T00:00:00Z"),                                 # closed in the range, reopened after
                 self.pull(8, "2026-11-12T00:00:00Z"),                                 # closed and reopened in the range
                 self.pull(9, "2026-11-12T00:00:00Z", merged="2026-11-24T03:00:00Z")]  # merged after the end
        events = self.events(n7=[("closed", "2026-11-20T00:00:00Z"), ("reopened", "2026-11-24T03:00:00Z")],
                             n8=[("closed", "2026-11-19T00:00:00Z"), ("reopened", "2026-11-21T00:00:00Z")])
        got = weekly_report.sort_pulls(pulls, start, end, events)
        self.assertEqual([[p["number"] for p in got[k]] for k in ("merged", "closed", "open")], [[2], [3, 7], [4, 5, 8, 9]])

    def test_main_at_a_time_along_its_first_parent_line_with_git_else_from_github(self):
        start, _ = weekly_report.window(now=self.NOW)
        calls = []
        with mock.patch.object(weekly_report, "git", side_effect=lambda *a: calls.append(a) or
                               subprocess.CompletedProcess(a, 0, "abc123\n", "")):
            self.assertEqual(weekly_report.main_at("o/r", start, True), ("abc123", "git"))
        self.assertEqual(calls, [("rev-list", "-1", "--first-parent", "--before=2026-11-17 00:00:00 +0800", "origin/main")])
        with mock.patch.object(weekly_report, "git", return_value=subprocess.CompletedProcess((), 128, "", "bad")), \
                mock.patch.object(weekly_report._github, "get", return_value=[{"sha": "def456"}]) as get:
            self.assertEqual(weekly_report.main_at("o/r", start, True), ("def456", "github"))
        self.assertEqual(get.call_args[0][1]["until"], "2026-11-16T16:00:00Z")

    def test_numstat_reads_renames_and_binary_files(self):
        self.assertEqual(weekly_report.numstat("5\t2\tREADME.md\0-\t-\timg.png\0" "3\t1\t\0old.py\0new.py\0"),
                         [(5, 2, "README.md"), (0, 0, "img.png"), (3, 1, "new.py")])

    def test_git_runs_under_the_c_locale(self):
        with mock.patch.object(weekly_report.subprocess, "run", return_value=subprocess.CompletedProcess((), 0, "", "")) as run:
            weekly_report.git("diff", "--numstat", "-z", "a", "b")
        self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")

    def test_the_change_from_git_and_from_github_only_when_git_cannot(self):
        with mock.patch.object(weekly_report, "git", return_value=subprocess.CompletedProcess((), 0, "40\t1\ta.py\0" "3\t1\tb.md\0", "")):
            got = weekly_report.change("o/r", "a1", "b2", True)
        self.assertEqual(got, {"files": 2, "insertions": 43, "deletions": 2, "counted_by": "git", "complete": True,
                               "paths": ["a.py", "b.md"]})
        many = {"files": [{"filename": "f%d" % i, "additions": 1, "deletions": 0} for i in range(300)]}
        for use_git, files, complete in ((False, many, False), (True, {"files": many["files"][:2]}, True)):
            with mock.patch.object(weekly_report, "git", return_value=subprocess.CompletedProcess((), 128, "", "")), \
                    mock.patch.object(weekly_report._github, "get", return_value=files):
                got = weekly_report.change("o/r", "a1", "b2", use_git)
            self.assertEqual((got["counted_by"], got["complete"], got["files"]), ("github", complete, len(files["files"])))

    def test_git_answers_only_in_a_checkout_of_the_repository(self):
        for url, ready in (("https://github.com/At1a8/inferpilot.git", True), ("git@github.com:at1a8/InferPilot.git", True),
                           ("https://github.com/At1a8/inferpilot-old.git", False), ("https://github.com/notAt1a8/inferpilot", False)):
            with mock.patch.object(weekly_report, "git", side_effect=lambda *a, u=url: subprocess.CompletedProcess(
                    a, 0, u + "\n" if a[0] == "remote" else "", "")):
                self.assertEqual(weekly_report.git_ready("At1a8/inferpilot"), ready, url)

    def test_a_range_from_before_the_first_commit_counts_from_an_empty_tree(self):
        calls = []
        with mock.patch.object(weekly_report, "git", side_effect=lambda *a: calls.append(a) or
                               subprocess.CompletedProcess(a, 0, "7\t0\tREADME.md\0", "")):
            got = weekly_report.change("o/r", "", "b2", True)
        self.assertEqual((got["files"], got["insertions"], got["complete"], calls[0][3]), (1, 7, True, weekly_report.EMPTY_TREE))
        got = weekly_report.change("o/r", "", "b2", False)
        self.assertEqual((got["counted_by"], got["complete"]), ("", False))
        self.assertTrue(weekly_report.change("o/r", "", "", True)["complete"])

    def test_ports_recorded_by_every_feature_skill_of_the_range_s_end(self):
        files = {"knowledge/feature_skills/pard2/SKILL.md": 'id: pard2\nreference_pr: "sgl-project/sglang#51465"\n',
                 "knowledge/feature_skills/other/SKILL.md": 'reference_pr: "vllm-project/vllm#123"\n',
                 "knowledge/feature_skills/_template/SKILL_TEMPLATE.md": 'reference_pr: "sgl-project/sglang#1"\n',
                 "knowledge/feature_skills/README.md": ""}

        def git(*a):
            if a[0] == "ls-tree":
                return subprocess.CompletedProcess(a, 0, "\n".join(files) + "\n", "")
            return subprocess.CompletedProcess(a, 0, files[a[1].split(":", 1)[1]], "")
        with mock.patch.object(weekly_report, "git", side_effect=git):
            self.assertEqual(weekly_report.recorded_ports("o/r", "sgl-project/sglang", "b2", True), {51465: "feature_skill:pard2"})
            self.assertEqual(weekly_report.recorded_ports("o/r", "vllm-project/vllm", "b2", True), {123: "feature_skill:other"})

    def test_no_skills_directory_means_no_recorded_ports(self):
        with mock.patch.object(weekly_report, "git", return_value=subprocess.CompletedProcess((), 0, "", "")), \
                mock.patch.object(weekly_report._github, "get") as get:
            self.assertEqual(weekly_report.recorded_ports("o/r", "o/s", "b2", True), {})
        get.assert_not_called()
        with mock.patch.object(weekly_report._github, "get",
                               side_effect=weekly_report.urllib.error.HTTPError("u", 404, "Not Found", {}, None)):
            self.assertEqual(weekly_report.recorded_ports("o/r", "o/s", "b2", False), {})

    def test_upstream_pulls_active_in_the_range_and_open_at_its_end(self):
        start, end = weekly_report.window(now=self.NOW)
        prs = {1: self.pull(1, "2026-11-01T00:00:00Z", head="inferpilot/50386-x"),
               2: self.pull(2, "2026-11-01T00:00:00Z", head="someone/x"),
               3: self.pull(3, "2026-11-01T00:00:00Z", head="inferpilot/9-idle"),
               4: self.pull(4, "2026-11-19T00:00:00Z", head="fangyuan/pard2", title="[Feat] [AMD] PARD2"),
               5: self.pull(5, "2026-11-18T00:00:00Z", head="inferpilot/7-late", merged="2026-11-25T00:00:00Z"),
               6: self.pull(6, "2026-11-01T00:00:00Z", head="inferpilot/8-reopened")}
        commits = {1: ["2026-11-20T00:00:00Z"], 3: ["2026-11-02T00:00:00Z"]}
        events = {6: [("closed", "2026-11-19T00:00:00Z"), ("reopened", "2026-11-20T00:00:00Z")]}

        def paginate(path, params=None, max_pages=20):
            n = int(path.split("/")[-2])
            if path.endswith("/commits"):
                return [{"commit": {"committer": {"date": d}}} for d in commits.get(n, [])]
            return [{"event": e, "created_at": t} for e, t in events.get(n, [])]
        with mock.patch.object(weekly_report._github, "search_issues", return_value=[{"number": n} for n in (1, 2, 3, 5, 6)]), \
                mock.patch.object(weekly_report._github, "get", side_effect=lambda path, params=None: prs[int(path.rsplit("/", 1)[1])]), \
                mock.patch.object(weekly_report._github, "paginate", side_effect=paginate):
            got = weekly_report.upstream_pulls("o/s", start, end, {4: "feature_skill:pard2"})
        self.assertEqual([(p["number"], p["state"], p["kind_hint"], p["source"]) for p in got["pulls"]],
                         [(1, "open", "issue", "branch"), (4, "open", "feature", "feature_skill:pard2"),
                          (5, "open", "issue", "branch"), (6, "open", "issue", "branch")])
        self.assertEqual([p["number"] for p in got["open_at_end"]], [1, 3, 4, 5, 6])

    def test_every_inferpilot_pull_request_is_read(self):
        start, end = weekly_report.window(now=self.NOW)
        with mock.patch.object(weekly_report, "git_ready", return_value=False), \
                mock.patch.object(weekly_report._github, "paginate", return_value=[]) as paginate, \
                mock.patch.object(weekly_report, "main_at", return_value=("", "github")), \
                mock.patch.object(weekly_report, "upstream_pulls", return_value={"pulls": [], "open_at_end": []}):
            weekly_report.collect("o/r", "o/s", start, end)
        args, kwargs = paginate.call_args_list[0]
        self.assertEqual((args[0], kwargs["max_pages"] >= 10000), ("/repos/o/r/pulls", True))

    def test_a_kind_from_the_branch_or_the_title(self):
        k = weekly_report.kind_hint
        self.assertEqual([k("inferpilot/133537752860-qwen35-encoder-sdpa", "[Fix] [AMD] x"),
                          k("inferpilot/50386-int8-w8a8-rocm", "[Fix] [AMD] x"), k("fangyuan/pard2", "[Feat] [AMD] PARD2: x"),
                          k("inferpilot/x", "[Perf] y"), k("inferpilot/gfx942-mla-fp8-ps0-startup", "[Fix] [AMD] aiter: x")],
                         ["ci", "issue", "feature", "perf", ""])

    def test_a_github_failure_exits_1(self):
        with mock.patch.object(weekly_report, "collect", side_effect=weekly_report.urllib.error.URLError("down")), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(weekly_report.main([]), 1)
        self.assertIn("down", err.getvalue())


class DailyReportTest(unittest.TestCase):
    """The scan's daily report: checked before it is shared, found again once shared. Read only."""

    def issue(self, number, date, created="T01:00:00Z", marker=True, author="OWNER", login="maintainer"):
        return {"number": number, "title": daily_report.title(date), "state": "open", "created_at": date + created,
                "html_url": "https://github.com/At1a8/inferpilot/issues/%d" % number, "author_association": author,
                "user": {"login": login}, "body": ("q\n" + daily_report.MARKER) if marker else "unrelated"}

    def github(self, issues, permissions=None, denied=0, owner="Organization"):
        """daily_report.get scripted: the repository's issues, a page of 100 at a time; whose it is (an
        organization's, or a person's: "User"); and what an account may do there (admin, write, read, none) for
        those GitHub answers for. `denied`: the HTTP status it gives a token that may not ask. What was asked for,
        apart from the issues, is listed."""
        asked = []

        def get(path):
            if "/issues?" in path:
                page = int(path.rsplit("page=", 1)[1])
                return issues[(page - 1) * 100:page * 100]
            if "/collaborators/" not in path:
                asked.append("whose")
                return {"full_name": "At1a8/inferpilot", "owner": {"login": "At1a8", "type": owner}}
            login = path.split("/collaborators/")[1].split("/")[0]
            asked.append(login)
            if denied or login not in (permissions or {}):
                raise daily_report.urllib.error.HTTPError("https://api.github.com", denied or 404, "no", {}, None)
            return {"permission": permissions[login], "user": {"login": login}}
        return get, asked

    def test_only_an_issue_of_an_account_that_can_write_is_a_report(self):
        """Anyone can open an issue in a public repository, titled and marked like a report, of any date, and change
        it afterwards. A scan's report takes the place of the day's, which is the issue it finds, and a later day's
        keeps it from being shared at all: an issue of an account that cannot write to the repository is no report,
        whatever it says.
        Who that is GitHub says: the owner; every collaborator of a repository a person owns; and in an
        organization's, of its members and the collaborators those it has given the right, which is not every one."""
        theirs = [self.issue(30, "2099-01-01", author="NONE", login="stranger"), self.issue(29, "2026-11-28", author="CONTRIBUTOR", login="helper"),
                  self.issue(28, "2026-11-27", author="FIRST_TIME_CONTRIBUTOR", login="newcomer"),
                  {k: v for k, v in self.issue(27, "2026-11-26").items() if k != "author_association"},
                  self.issue(26, "2026-11-25", author="MEMBER", login="colleague"),       # of the organization, with no right here
                  self.issue(25, "2026-11-24", author="COLLABORATOR", login="triager"),   # let in to triage
                  self.issue(24, "2026-11-23", author="COLLABORATOR", login="reader"),
                  {**self.issue(23, "2026-11-22", author="COLLABORATOR"), "user": None}]
        may = {"colleague": "none", "triager": "read", "reader": "read", "committer": "write", "admin": "admin"}
        self.assertEqual(sorted(daily_report.WRITERS), ["COLLABORATOR", "MEMBER", "OWNER"])
        for author, login, counts in (("OWNER", "owner", True), ("MEMBER", "committer", True), ("COLLABORATOR", "admin", True),
                                      ("COLLABORATOR", "committer", True), ("MEMBER", "unknown-to-github", False)):
            get, asked = self.github(theirs + [self.issue(8, "2026-11-21", author=author, login=login), self.issue(7, "2026-11-20")], may)
            with mock.patch.object(daily_report, "get", get):
                self.assertEqual(daily_report.latest("At1a8/inferpilot")["number"], 8 if counts else 7, (author, login))
            self.assertEqual(asked, ["whose", "colleague", "triager", "reader"] + ([] if author == "OWNER" else [login]),
                             "whose repository it is, once; the owner is not asked about, a stranger neither, and each of the others once")
        get, asked = self.github(theirs, may)
        with mock.patch.object(daily_report, "get", get):
            self.assertEqual(daily_report.latest("At1a8/inferpilot"), {}, "none of them is a report")
            self.assertEqual(daily_report.shared("At1a8/inferpilot"), [])
        # Asked once for each account, however many issues it opened.
        twice = [self.issue(9, "2026-11-22", author="MEMBER", login="committer"), self.issue(8, "2026-11-21", author="MEMBER", login="committer")]
        get, asked = self.github(twice, may)
        with mock.patch.object(daily_report, "get", get):
            self.assertEqual([r["number"] for r in daily_report.shared("At1a8/inferpilot")], [9, 8])
        self.assertEqual(asked, ["whose", "committer"])
        # A repository that a person owns has the owner and collaborators, who all can write: nobody is asked about,
        # with whatever token, or with none.
        mine = [self.issue(9, "2026-11-22", author="COLLABORATOR", login="triager"), self.issue(8, "2026-11-21", author="NONE", login="stranger"),
                self.issue(7, "2026-11-20")]
        for status in (0, 401, 403):
            get, asked = self.github(mine, may, status, owner="User")
            with mock.patch.object(daily_report, "get", get):
                self.assertEqual(([r["number"] for r in daily_report.shared("At1a8/inferpilot")], asked), ([9, 7], ["whose"]), status)
        # (Only a collaborator is taken so: whatever else GitHub calls an account there is asked about.)
        get, asked = self.github(mine + [self.issue(6, "2026-11-19", author="MEMBER", login="colleague")], may, owner="User")
        with mock.patch.object(daily_report, "get", get):
            self.assertEqual(([r["number"] for r in daily_report.shared("At1a8/inferpilot")], asked), ([9, 7], ["whose", "colleague"]))
        # GitHub answers a token that can itself write there. Without one it does not say: the account is not known
        # to write, its issue is not counted, and that is said once. The reading goes on; what is decided on such a
        # look is the caller's (`said`: the script that shares decides nothing on it).
        for status in (401, 403):
            get, asked = self.github(twice + [self.issue(5, "2026-11-19", author="COLLABORATOR", login="admin"), self.issue(4, "2026-11-18")], may, status)
            with mock.patch.object(daily_report, "get", get), redirect_stderr(io.StringIO()) as err:
                self.assertEqual([r["number"] for r in daily_report.shared("At1a8/inferpilot")], [4], status)
            self.assertEqual(err.getvalue().count("GitHub does not say what an account may do in At1a8/inferpilot (HTTP %d" % status), 1,
                             "said once, for however many accounts")
            self.assertIn("a member's or a collaborator's is not counted", err.getvalue())
            # A caller that has to know it (the dry run of share_daily_report.py, whose answer is done by hand) gives
            # the place the answers are kept in.
            kept = {}
            with mock.patch.object(daily_report, "get", get), redirect_stderr(io.StringIO()):
                self.assertEqual((daily_report.latest("At1a8/inferpilot", asked=kept)["number"], kept.get("said")), (4, True), status)
            get, asked = self.github(twice + [self.issue(4, "2026-11-18")], may)
            kept = {}
            with mock.patch.object(daily_report, "get", get):
                self.assertEqual((daily_report.latest("At1a8/inferpilot", asked=kept)["number"], "said" in kept), (9, False),
                                 "GitHub said what each may do")
            get, asked = self.github(twice, may, status)
            with mock.patch.object(daily_report, "get", get), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                self.assertEqual((daily_report.main(["latest", "--repo", "At1a8/inferpilot"]), out.getvalue().strip()), (0, "{}"),
                                 "the command answers: none that it can count")
        # Whatever an account is called: what was asked about it is kept apart from what was asked about the
        # repository, so that no account's name passes for an answer.
        for login in ("status", "owner", "account", "said"):
            named = [self.issue(9, "2026-11-22", author="MEMBER", login=login), self.issue(4, "2026-11-18")]
            for status in (401, 403):
                get, asked = self.github(named, may, status)
                with mock.patch.object(daily_report, "get", get), redirect_stderr(io.StringIO()):
                    self.assertEqual(daily_report.latest("At1a8/inferpilot")["number"], 4, (login, status))
            get, asked = self.github(named, {login: "read"})
            with mock.patch.object(daily_report, "get", get):
                self.assertEqual(daily_report.latest("At1a8/inferpilot")["number"], 4, login)
            get, asked = self.github(named, {login: "write"})
            with mock.patch.object(daily_report, "get", get):
                self.assertEqual(daily_report.latest("At1a8/inferpilot")["number"], 9, login)
        # Only a plain yes is a yes.
        for answer in ("write ", "WRITE", "maintain", 1, None):
            get, asked = self.github(named, {named[0]["user"]["login"]: answer})
            with mock.patch.object(daily_report, "get", get):
                self.assertEqual(daily_report.latest("At1a8/inferpilot")["number"], 4, answer)
        # GitHub that does not answer at all is no answer: the reports cannot be read.
        get, asked = self.github(twice, may, 502)
        with mock.patch.object(daily_report, "get", get), self.assertRaises(daily_report.urllib.error.HTTPError):
            daily_report.latest("At1a8/inferpilot")

    def test_the_last_reports_shared_are_given_newest_first_each_as_a_file(self):
        """The newest report is not always one a scan's dashboard can go on from: a scan whose Dispatch failed
        shares none, but a human may share what it left. The reports before it are there to fall back on."""
        def other(n, day):
            return {"number": n, "title": "a pull request", "pull_request": {}, "body": daily_report.MARKER, "created_at": "2026-11-%02dT00:00:00Z" % day}

        late = self.issue(120, "2026-11-20", created="T09:00:00Z")  # of the 20th, shared after the one of the 22nd
        late["created_at"] = "2026-11-24T09:00:00Z"
        issues = [late, self.issue(119, "2026-11-23")] + [other(1000 + k, 23) for k in range(98)] \
            + [self.issue(8, "2026-11-22"), self.issue(7, "2026-11-21", author="NONE", login="stranger")]
        get, asked = self.github(issues)
        with mock.patch.object(daily_report, "get", get):
            got = daily_report.shared("At1a8/inferpilot")
            self.assertEqual([(r["date"], r["number"]) for r in got], [("2026-11-23", 119), ("2026-11-22", 8), ("2026-11-20", 120)],
                             "every page, the latest date first")
            self.assertEqual([r["number"] for r in daily_report.shared("At1a8/inferpilot", 2)], [119, 8])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(daily_report, "get", get), redirect_stdout(io.StringIO()) as out:
            rc = daily_report.main(["shared", "--repo", "At1a8/inferpilot", "--out-dir", str(Path(d, "shared")), "--limit", "2"])
            listed = json.loads(out.getvalue())
            self.assertEqual((rc, [(r["date"], Path(r["path"]).name, "body" in r) for r in listed]),
                             (0, [("2026-11-23", "2026-11-23_119.md", False), ("2026-11-22", "2026-11-22_8.md", False)]))
            self.assertEqual(sorted(f.name for f in Path(d, "shared").iterdir()), ["2026-11-22_8.md", "2026-11-23_119.md"])
            self.assertEqual(Path(listed[0]["path"]).read_text(encoding="utf-8"), "q\n" + daily_report.MARKER)
        with mock.patch.object(daily_report, "get", side_effect=OSError("down")), redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual((daily_report.main(["shared", "--repo", "At1a8/inferpilot", "--out-dir", "/nowhere/at/all"]), out.getvalue()), (1, ""))
            self.assertIn("down", err.getvalue())

    def test_the_issues_are_read_as_far_as_a_report_among_the_last_can_be(self):
        """The issues come newest first, a hundred at a time, and a repository has any number of them. An issue
        opened before a day is no report of that day or of a later one: once the last reports asked for are found
        and the issues go back beyond the day of the oldest of them, no issue further on can be among them."""
        def other(n, day):
            return {"number": n, "title": "an issue", "body": "", "created_at": "2026-%02d-%02dT00:00:00Z" % (10 + (day > 0), day or 31)}

        calls = []

        def paged(issues):
            get, _asked = self.github(issues)
            return lambda path: calls.append(path) or get(path)

        # Two reports on the first page, then pages of other issues, all opened in November: for the last two reports
        # the first page is enough only when it goes back beyond the day of the older one.
        reports = [self.issue(9, "2026-11-25"), self.issue(8, "2026-11-24")]
        issues = reports + [other(1000 + k, 24) for k in range(98)] + [other(2000 + k, 23) for k in range(100)] + [other(3000 + k, 0) for k in range(150)]
        for limit, pages_read, numbers in ((2, 2, [9, 8]), (1, 1, [9]), (3, 4, [9, 8]), (0, 4, [9, 8])):  # (latest asks for one)
            del calls[:]
            with mock.patch.object(daily_report, "get", paged(issues)):
                self.assertEqual([r["number"] for r in daily_report.shared("At1a8/inferpilot", limit)], numbers, limit)
            self.assertEqual(len(calls), pages_read, "the last %d: %s" % (limit, calls))
        # A report shared late, opened after newer ones and dated before them, is found on the way: the reading does
        # not stop at the first page that holds a report of an older day.
        late = self.issue(120, "2026-11-20")
        late["created_at"] = "2026-11-26T09:00:00Z"
        with mock.patch.object(daily_report, "get", paged([late] + [other(1000 + k, 25) for k in range(99)] + reports)):
            self.assertEqual(daily_report.latest("At1a8/inferpilot")["number"], 9)
        # As many pages as it is given, and no more: what it found among them is the answer.
        del calls[:]
        with mock.patch.object(daily_report, "get", paged(issues)):
            self.assertEqual([r["number"] for r in daily_report.shared("At1a8/inferpilot", 3, pages=2)], [9, 8])
            self.assertEqual(len(calls), 2)
            self.assertEqual(daily_report.latest("At1a8/inferpilot", pages=1)["number"], 9)

    def test_repo_from_url(self):
        for url in ("https://github.com/At1a8/inferpilot.git", "git@github.com:At1a8/inferpilot.git", "https://github.com/At1a8/inferpilot"):
            self.assertEqual(daily_report.repo_from_url(url), "At1a8/inferpilot")
        self.assertEqual(daily_report.repo_from_url("https://gitlab.com/a/b.git"), "")

    def test_a_private_detail_stops_the_report(self):
        body = "| 1 | fix X | see rocm.docs.amd.com |\nlocal models `/data/models/some-model`\nhost gpu-node-7\nsee confluence"
        self.assertEqual([l.split(":")[0] for l in daily_report.leaks(body, "gpu-node-7")], ["2", "3", "4"])
        self.assertEqual(daily_report.leaks("| 1 | GLM crashes with --dcp-size 8 | #41299 |", "gpu-node-7"), [])

    def test_a_sibling_machine_and_a_storage_root_stop_the_report(self):
        body = "ran on gpu-node-8\nweights in /models/x\nok"
        self.assertEqual([l.split(":")[0] for l in daily_report.leaks(body, "gpu-node-7")], ["1", "2"])

    def test_a_pull_request_or_issue_by_its_number_alone_stops_the_report(self):
        body = "\n".join([
            "| [#48414](https://github.com/sgl-project/sglang/pull/48414) | 2026-11-16 | new CUDA-only gate |",
            "| [#46784](https://github.com/sgl-project/sglang/pull/46784) [Feat] DSA MTP draft prefill | 2026-11-22 |",
            "| [#41299](https://github.com/sgl-project/sglang/issues/41299) *new* | Qwen3.8-Flash-Next FP8, gfx950 |",
            "- [#41852](https://github.com/sgl-project/sglang/issues/41852): feature request (plan)",
            "- [#38710](https://github.com/sgl-project/sglang/issues/38710) [Bug] auto-enable commented out *new*: close",
            "| 6 | Kimi-K3.1 Day-0 branch (#48414) | [upstream](https://github.com/sgl-project/sglang/pull/48414) | L1 |",
            "- Priorities follow the roadmap ([#46462](https://github.com/sgl-project/sglang/issues/46462)).",
            "  | [#50842](https://github.com/sgl-project/sglang/pull/50842) | 2026-11-18 | CUDA-first feature |",
            "    - [#30599](https://github.com/sgl-project/sglang/issues/30599): tracking issue (hand over)",
            "+ [#40624](https://github.com/sgl-project/sglang/issues/40624): feature plan",
            "1. [#44304](https://github.com/sgl-project/sglang/issues/44304)",
            "| #52054 | 2026-11-21 | CUDA-first feature |",
            "| [#50620](https://github.com/sgl-project/sglang/pull/50620) :rocket: Fuse the draft softmax and sample | 2026-11-19 |",
            "2) #50124 [Perf] decode: Copy the top logprobs to the host once per step",
        ])
        self.assertEqual([l.split(":")[0] for l in daily_report.untitled(body)], ["1", "3", "4", "8", "9", "10", "11", "12"])

    def test_check_exit_codes(self):
        template = (Path(__file__).resolve().parent.parent / "templates" / "daily_report.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as d:
            leaky, untitled, long, bare, filled = (Path(d) / n for n in ("leaky.md", "untitled.md", "long.md", "bare.md", "filled.md"))
            leaky.write_text(daily_report.MARKER + "\nweights in /data/models/x\n" + dashboard())
            untitled.write_text(daily_report.MARKER + "\n| [#48414](https://github.com/sgl-project/sglang/pull/48414) | 2026-11-16 |\n"
                                + dashboard())
            long.write_text(daily_report.MARKER + "\n" + dashboard() + "\n" + "x" * (daily_report.ISSUE_LIMIT + 1))
            bare.write_text(template)
            undated = model_support.BLOCK.sub(lambda m: dashboard(), template)
            filled.write_text(undated.replace("# InferPilot daily report <YYYY-MM-DD>", "# InferPilot daily report 2026-11-30", 1)
                              .replace("| <the scan's start, YYYY-MM-DD HH:MM:SS> |", "| 2026-11-30 09:17:06 |", 1))
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(daily_report.main(["check", str(filled)]), 0,
                                 "the template is public-safe and titled, and with its dashboard written in and its day and "
                                 "its scan's start filled in it may be shared")
                filled.write_text(undated)
                self.assertEqual(daily_report.main(["check", str(filled)]), 9, "the template does not say when a scan started")
                self.assertEqual(daily_report.main(["check", str(leaky)]), 3)
                self.assertEqual(daily_report.main(["check", str(untitled)]), 5)
                self.assertEqual(daily_report.main(["check", str(bare)]), 7, "the template's block for the dashboard is not one")
                self.assertEqual(daily_report.main(["check", str(long)]), 4)
            self.assertIn('"marker": true', out.getvalue())
            self.assertIn("scripts/model_support.py render", err.getvalue(), "the report is told how to get its dashboard")

    def test_a_report_without_a_dashboard_that_reads_back_is_not_shared(self):
        whole = (daily_report.MARKER + "\n# InferPilot daily report 2026-11-30 — sglang main `6d7573d3bf`\n\n"
                 "| Scanned (UTC) | Image | Sources |\n|---|---|---|\n| 2026-11-30 09:17:06 | `img` | ci, issues, upstream |\n\n" + dashboard() + "\n")
        self.assertEqual((daily_report.check(whole)["dashboard"], daily_report.verdict(daily_report.check(whole))), ("", 0))
        row = next(line for line in whole.splitlines() if line.startswith("| ↳ AMD |"))
        cell = "[#44666](https://redirect.github.com/sgl-project/sglang/pull/44666)"
        for what, body in (("no dashboard", model_support.BLOCK.sub("", whole)),
                           ("its closing marker gone", whole.replace(model_support.CLOSE, "")),
                           ("a row of a table gone", whole.replace(row + "\n", "", 1)),
                           ("a cell rewritten in words", whole.replace(cell, "yes, since October", 1)),
                           ("the time it was read gone", whole.replace("pulls=2026-11-25T00:00:00Z ", ""))):
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(daily_report.verdict(daily_report.check(body)), 7, what)
            self.assertIn("model support dashboard", err.getvalue(), what)
        # what a reader may do to it: the words around the tables are not what the next scan reads
        reworded = whole.replace("Nothing is run for it.", "Nothing was run.")
        self.assertEqual(daily_report.verdict(daily_report.check(reworded)), 0)

    def test_an_issue_that_is_not_titled_as_a_report_is_none_and_nobody_is_asked_about_it(self):
        """The marker is a line of text, and an issue of another use may carry it: one that quotes a report, a
        question about one. It is no report, of no day, and what GitHub says of the account that opened it, or does
        not say, is nothing to the reports: the account is not asked about, and a dry run is not told on its
        account that the reports cannot be told apart."""
        others = [{**self.issue(31, "2026-11-28", author="MEMBER", login="colleague"), "title": "A question about the daily report"},
                  {**self.issue(30, "2026-11-28", author="COLLABORATOR", login="triager"), "title": "Re: InferPilot daily report 2026-11-28"},
                  {**self.issue(29, "2026-11-28", author="MEMBER", login="committer"), "title": "InferPilot daily report 2026-11-28 (draft)"}]
        for status in (0, 403):
            for before in ("", "2026-11-29"):
                get, asked_of = self.github(others + [self.issue(7, "2026-11-20")], {"committer": "write"}, status)
                asked = {}
                with mock.patch.object(daily_report, "get", get), redirect_stderr(io.StringIO()) as err:
                    self.assertEqual([r["number"] for r in daily_report.shared("At1a8/inferpilot", before=before, asked=asked)], [7], (status, before))
                self.assertEqual((asked_of, asked.get("said"), err.getvalue()), ([], None, ""), (status, before))
        # (an issue titled as one is asked about, as ever)
        get, asked_of = self.github([self.issue(31, "2026-11-28", author="MEMBER", login="colleague"), self.issue(7, "2026-11-20")], {}, 403)
        asked = {}
        with mock.patch.object(daily_report, "get", get), redirect_stderr(io.StringIO()):
            self.assertEqual([r["number"] for r in daily_report.shared("At1a8/inferpilot", asked=asked)], [7])
        self.assertEqual((asked_of, bool(asked.get("said"))), (["whose", "colleague"], True))

    def test_a_report_that_does_not_say_when_its_scan_started_is_not_shared(self):
        """Of two scans of a day the one that started later has the day's report, which the two reports say in their
        headers. A report that does not say when its own scan started, or says a time that cannot be it, could take
        the place of a later scan's: it does not pass the check."""
        def report(cell, day="2026-11-30"):
            return (daily_report.MARKER + "\n# InferPilot daily report %s — sglang main `6d7573d3bf`\n\n"
                    "| Scanned (UTC) | Image | Sources |\n|---|---|---|\n| %s | `img` | ci, issues, upstream |\n\n" % (day, cell) + dashboard() + "\n")

        for cell, at in (("2026-11-30 09:17:06", "2026-11-30T09:17:06Z"), ("2026-11-30T09:17:06Z", "2026-11-30T09:17:06Z"),
                         ("2026-11-30 00:00:00 UTC", "2026-11-30T00:00:00Z")):
            got = daily_report.check(report(cell))
            self.assertEqual((got["scan_at"], daily_report.verdict(got)), (at, 0), cell)
        for what, body in (("the template's words", report("<the scan's start, YYYY-MM-DD HH:MM:SS>")),
                           ("a day and no time", report("2026-11-30")),
                           ("the time of another day than the report's", report("2026-11-29 23:59:59")),
                           ("a time that is none", report("2026-11-30 24:61:00")),
                           ("a time that has not come", report("2099-11-30 09:17:06", "2099-11-30")),
                           ("no header", report("x").split("| Scanned")[0] + dashboard() + "\n"),
                           ("the time below the first section", report("x").replace("| x |", "| - |").replace(
                               "\n\n" + model_support.OPEN, "\n\n## Summary\n\n| 2026-11-30 09:17:06 | later |\n\n" + model_support.OPEN, 1))):
            got = daily_report.check(body)
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual((got["scan_at"], daily_report.verdict(got)), ("", 9), what)
            self.assertIn("does not say when its scan started", err.getvalue(), what)
            self.assertIn("YYYY-MM-DD HH:MM:SS (UTC), on the day the heading gives", err.getvalue(), what)
        # (what else is wrong with it is said first: this is the last thing a report is asked)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(daily_report.verdict(daily_report.check(model_support.BLOCK.sub("", report("x")))), 7)

    def test_latest_finds_the_newest_shared_report(self):
        items = [self.issue(9, "2026-11-07", marker=False), {"number": 4, "title": "a PR", "pull_request": {}, "body": daily_report.MARKER},
                 self.issue(8, "2026-11-06"), self.issue(6, "2026-11-05")]
        with mock.patch.object(daily_report, "get", return_value=items):
            got = daily_report.latest("At1a8/inferpilot")
        self.assertEqual((got["date"], got["number"], got["created_at"]), ("2026-11-06", 8, "2026-11-06T01:00:00Z"))
        self.assertIsInstance(got["age_hours"], float)
        now = daily_report.dt.datetime(2026, 11, 7, 0, 30, tzinfo=daily_report.dt.timezone.utc)
        self.assertEqual(daily_report.age_hours("2026-11-06T01:00:00Z", now), 23.5)
        with mock.patch.object(daily_report, "get", return_value=[]):
            self.assertEqual(daily_report.latest("At1a8/inferpilot"), {})

    def test_latest_reads_with_github_token_alone(self):
        seen = []

        def urlopen(req, timeout=0):
            seen.append(req.get_header("Authorization"))
            return io.BytesIO(b"[]")

        with mock.patch.object(daily_report.urllib.request, "urlopen", urlopen):
            for env in ({"GITHUB_TOKEN": "g", "GH_TOKEN": "h"}, {"GH_TOKEN": "h"}):
                with mock.patch.dict(os.environ, env, clear=True):
                    daily_report.latest("At1a8/inferpilot")
        self.assertEqual(seen, ["Bearer g", None])

    def test_a_root_this_machine_mounts_storage_on_is_local_whatever_its_name(self):
        with tempfile.TemporaryDirectory() as d:
            mounts = Path(d) / "mounts"
            mounts.write_text("overlay / overlay rw 0 0\nproc /proc proc rw 0 0\n/dev/sdb1 /lustre ext4 rw 0 0\n"
                              "/dev/sdb1 /etc/hosts ext4 rw 0 0\n/dev/sdc1 /var xfs rw 0 0\nnfs:/v /gpfs/x nfs rw 0 0\n"
                              "/dev/sdd1 /fast\\040disk ext4 rw 0 0\n")
            self.assertEqual(daily_report.mounted_roots(str(mounts)), ("fast disk", "gpfs", "lustre"),
                             "the kernel's \\040 read as the space it stands for; not the system's own: /etc, /proc, /var")
            self.assertEqual(daily_report.mounted_roots(str(Path(d) / "none")), ())
        local = daily_report.local_paths(("lustre", "fast disk"))
        for line in ("weights in /lustre/models/x", "weights in /" + "srv/models/x", "weights in /fast disk/x", "model_path=/lustre",
                     "model_path=/" + "data"):
            self.assertTrue(local.search(line), line)
        for line in ("logs in /var/log/x.log", "see /usr/lib/python3/x.py", "see /database/x", "huggingface.co/models", "a/b/data"):
            self.assertFalse(local.search(line), line)

    def test_a_secret_stops_the_report_and_is_listed_redacted(self):
        token = "ghp_" + "A1b2" * 9
        found = daily_report.leaks("ok\nCI said: export GITHUB_TOKEN=%s for the job\n" % token)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("2: ") and "<secret>" in found[0] and token not in found[0], found[0])
        self.assertEqual(daily_report.verdict(daily_report.check("a key %s here\n" % token)), 3)

    def test_latest_pages_until_a_report_and_takes_the_latest_date(self):
        prs = [{"number": 100 + k, "title": "a PR", "pull_request": {}, "body": daily_report.MARKER} for k in range(100)]
        late = self.issue(8, "2026-11-22", created="T09:00:00Z")
        newest = self.issue(7, "2026-11-23", created="T01:00:00Z")
        with mock.patch.object(daily_report, "get", side_effect=[prs, [late, newest]]) as get:
            got = daily_report.latest("At1a8/inferpilot")
        self.assertEqual(get.call_count, 2, "a page of pull requests alone holds no report: the next page is read")
        self.assertEqual((got["date"], got["number"]), ("2026-11-23", 7), "the latest date, though the older report was shared later")
        # Nor is the first page that holds a report the last word. The issues come in the order they were opened
        # in: a report of the 20th shared late sits before the one of the 22nd, a page further on.
        fill = [{"number": 100 + k, "title": "a PR", "pull_request": {}, "body": "", "created_at": "2026-11-24T00:00:00Z"} for k in range(99)]
        stale = {**self.issue(120, "2026-11-20"), "created_at": "2026-11-24T09:00:00Z"}
        with mock.patch.object(daily_report, "get", side_effect=[[stale] + fill, [newest, late]]) as get:
            got = daily_report.latest("At1a8/inferpilot")
        self.assertEqual((get.call_count, got["number"], got["date"]), (2, 7, "2026-11-23"))
        # (An issue that does not say when it was opened is none to stop at: the reading goes on.)
        undated = [{k: v for k, v in f.items() if k != "created_at"} for f in fill]
        with mock.patch.object(daily_report, "get", side_effect=[[stale] + undated, [newest, late]]) as get:
            self.assertEqual((daily_report.latest("At1a8/inferpilot")["number"], get.call_count), (7, 2))

    def test_latest_before_a_day_is_the_newest_report_of_an_earlier_day(self):
        """The newest report of no later day than a given one: how a day's own issue is looked for after a post
        GitHub did not answer, when another container may have shared the day after's by then
        (share_daily_report.py). No scan looks for an earlier report to go on from."""
        today, yesterday, older = self.issue(9, "2026-11-23"), self.issue(8, "2026-11-22"), self.issue(6, "2026-11-20")
        with mock.patch.object(daily_report, "get", return_value=[today, yesterday, older]):
            self.assertEqual(daily_report.latest("At1a8/inferpilot")["number"], 9)
            self.assertEqual(daily_report.latest("At1a8/inferpilot", before="2026-11-23")["number"], 8)
            self.assertEqual(daily_report.latest("At1a8/inferpilot", before="2026-11-24")["number"], 9, "a day without a report yet")
            self.assertEqual(daily_report.latest("At1a8/inferpilot", before="2026-11-20"), {}, "none of an earlier day")
        # A page whose only report is that day's is no answer: the page after it is read.
        prs = [{"number": 100 + k, "title": "a PR", "pull_request": {}, "body": ""} for k in range(99)]
        with mock.patch.object(daily_report, "get", side_effect=[[today] + prs, [yesterday]]) as get:
            got = daily_report.latest("At1a8/inferpilot", before="2026-11-23")
        self.assertEqual((get.call_count, got["number"], got["date"]), (2, 8, "2026-11-22"))
        # Nor is the first page that holds a report of an earlier day the last word. The issues come in the order
        # they were opened in: a report of the 20th shared late sits before the one of the 22nd, a page further on.
        late = self.issue(120, "2026-11-20", created="T09:00:00Z")
        for before in ("2026-11-23", ""):
            with mock.patch.object(daily_report, "get", side_effect=[[late] + prs, [yesterday, older]]) as get:
                got = daily_report.latest("At1a8/inferpilot", before=before)
            self.assertEqual((get.call_count, got["number"], got["date"]), (2, 8, "2026-11-22"), "before=%r" % before)
        with mock.patch.object(daily_report, "get", side_effect=[[late] + prs, [yesterday]]) as get:
            self.assertEqual(daily_report.latest("At1a8/inferpilot", pages=1)["number"], 120, "as many pages as it is given, and no more")
            self.assertEqual(get.call_count, 1)
        # An issue that carries the marker under a title without a date is no report of an earlier day.
        with mock.patch.object(daily_report, "get", return_value=[{**self.issue(7, "2026-11-21"), "title": "notes on the report"}]):
            self.assertEqual(daily_report.latest("At1a8/inferpilot", before="2026-11-23"), {})
        # Nor is one under another title that has a day in it: a report's issue has the report's title, and no other.
        for title in ("Incident notes 2026-11-21", "InferPilot daily report 2026-11-21 (old)", "Re: InferPilot daily report 2026-11-21",
                      "InferPilot daily report 2026-11-2", "inferpilot daily report 2026-11-21"):
            with mock.patch.object(daily_report, "get", return_value=[{**self.issue(7, "2026-11-21"), "title": title}, older]):
                self.assertEqual(daily_report.latest("At1a8/inferpilot")["number"], 6, title)
        with mock.patch.object(daily_report, "get", return_value=[{**self.issue(7, "2026-11-21"), "title": " InferPilot daily report 2026-11-21 "}]):
            self.assertEqual(daily_report.latest("At1a8/inferpilot")["date"], "2026-11-21", "the title as GitHub may give it, with a space around")
        self.assertEqual(daily_report.report_date({"title": daily_report.title("2026-11-21")}), "2026-11-21", "the title the script gives")
        # The commands look for no earlier day: no scan asks for one.
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            daily_report.main(["latest", "--repo", "At1a8/inferpilot", "--before", "2026-11-23"])

    def test_a_shared_report_is_as_old_as_its_scan_not_as_the_issue_it_is_in(self):
        """A later scan of a day puts its report in the place of that day's: the issue keeps the time it was opened
        at. A report opened at 08:00 and replaced at 23:00 is ten hours old at 09:00 the next day, not twenty-five.
        The report's header says when its scan started, which is also what two scans of a day are told apart by."""
        now = daily_report.dt.datetime(2026, 11, 23, 9, 0, tzinfo=daily_report.dt.timezone.utc)
        # The header gives the time the scan started, to the second, as RUN_DIR's name has it: two scans of a day
        # that started in the same minute are told apart.
        scanned = "| Scanned (UTC) | Image | Sources |\n|---|---|---|\n| %s | `image` | ci, issues, upstream |\n"
        report = daily_report.MARKER + "\n# InferPilot daily report 2026-11-22 — sglang main `abc`\n\n" + scanned % "2026-11-22 23:00:50"
        self.assertEqual(daily_report.scan_time(report, "2026-11-22", now), "2026-11-22T23:00:50Z")
        for written in ("2026-11-22T23:00:50", "2026-11-22T23:00:50Z", "2026-11-22 23:00:50 UTC", "2026-11-22 23:00:50UTC"):
            self.assertEqual(daily_report.scan_time(scanned % written, "2026-11-22", now), "2026-11-22T23:00:50Z", written)
        for text, why in ((scanned % "2026-11-22 23:00:50", "of another day than the report's"), (scanned % "2026-11-23 10:00:00", "not come yet"),
                          (scanned % "2026-11-22", "no time"), (scanned % "2026-11-22 23:00", "no second"),
                          (scanned % "2026-11-22 25:00:00", "no time of a day"), (scanned % "about 2026-11-23 08:00:00", "not the cell's own"),
                          # a time further down the report is a row of one of its tables, not the header's
                          (report.replace("2026-11-22 23:00:50", "today") + "\n## 1. CI on main\n\n| 2026-11-23 08:00:00 | a run |\n", "not in the header")):
            self.assertEqual(daily_report.scan_time(text, "2026-11-23", now), "", why)
        # A report from before the scans stopped looking back gave a window there, which ended with that time, to the
        # minute in the oldest ones: the reports shared so far are read as they are.
        header = "| Window (UTC) | Image |\n|---|---|\n| 2026-11-15 → %s | `image` |\n"
        body = daily_report.MARKER + "\n# InferPilot daily report 2026-11-22 — sglang main `abc`\n\n" + header % "2026-11-22 23:00"
        self.assertEqual(daily_report.scan_time(body, "2026-11-22", now), "2026-11-22T23:00:00Z", "to the minute, as older reports say it")
        self.assertEqual(daily_report.scan_time(header % "2026-11-22 23:00:50", "2026-11-22", now), "2026-11-22T23:00:50Z")
        self.assertEqual(daily_report.scan_time(header % "2026-11-22 23:00:50:07", "2026-11-22", now), "", "no time of a day")
        for text, why in ((header % "2026-11-22 23:00", "of another day than the report's"),
                          (header % "2026-11-23 10:00", "not come yet"), (header % "2026-11-22", "no time"),
                          (header % "2026-11-22 25:00", "no time of a day"), ("no header", "no window")):
            self.assertEqual(daily_report.scan_time(text, "2026-11-23", now), "", why)
        # The time is the first cell under the column that is named for it, and nothing else in the header: where
        # that cell does not give it, a time in a note on the image, in a comment or in another table is not the
        # scan's, and a report that passed for one with it could take the place of a later scan's.
        note = "`image` (newest daily: `newer`, 2026-11-21 → 2026-11-22 23:30)"
        for text, why in (
                ("| Scanned (UTC) | Image | Sources |\n|---|---|---|\n| today | %s | ci |\n" % note, "an arrow and a time in the image's cell"),
                ("| Scanned (UTC) | Image |\n|---|---|\n| 2026-11-22 | 2026-11-22 23:00:50 |\n", "a time in another cell"),
                ("<!-- 2026-11-15 → 2026-11-22 23:00 -->\n\n" + scanned % "today", "an arrow and a time in a comment"),
                ("| Window (UTC) | Image |\n|---|---|\n| the week | 2026-11-15 → 2026-11-22 23:00 |\n", "a window in another cell"),
                ("| Window (UTC) | Image |\n|---|---|\n| 2026-11-15 → 2026-11-22 23:00 and on | `image` |\n", "more in the cell than the window"),
                ("| Window (UTC) | Image |\n|---|---|\n| 2026-11-22 23:00:50 | `image` |\n", "a window's column with no window"),
                ("| Scanned (UTC) | Image |\n|---|---|\n| 2026-11-15 → 2026-11-22 23:00 | `image` |\n", "a window under the scan's column"),
                ("| When | Image |\n|---|---|\n| 2026-11-22 23:00:50 | `image` |\n", "a table of another name"),
                ("| Scanned (UTC) | Image |\n| 2026-11-22 23:00:50 | `image` |\n", "rows that are no table"),
                ("| Scanned (UTC) | Image |\n| a | b |\n| 2026-11-22 23:00:50 | `image` |\n", "rows without the rule that makes them a table"),
                ("# InferPilot daily report 2026-11-22\n\n## 1. CI on main\n\n" + scanned % "2026-11-22 23:00:50", "a table of that name below the header"),
                ("| Scanned (UTC) | Image |\n|---|---|\n\n| 2026-11-22 23:00:50 | `image` |\n", "a row apart from the table"),
                ("| 2026-11-22 23:00:50 | `image` |\n", "a row without its table"),
                ("Scanned (UTC): 2026-11-15 → 2026-11-22 23:00\n", "a line that is no table")):
            self.assertEqual(daily_report.scan_time(text, "2026-11-22", now), "", why)
        # (the table as a scan writes it, under the heading and the template's comment, with whatever it puts beside the time)
        template = (Path(__file__).resolve().parent.parent / "templates" / "daily_report.md").read_text(encoding="utf-8")
        filled = template.replace("<the scan's start, YYYY-MM-DD HH:MM:SS>", "2026-11-22 23:00:50")
        self.assertEqual(daily_report.header_cell(filled), ("Scanned (UTC)", "2026-11-22 23:00:50"))
        self.assertEqual(daily_report.scan_time(filled, "2026-11-22", now), "2026-11-22T23:00:50Z")
        self.assertEqual(daily_report.scan_time("| Scanned (UTC) | Image |\n| :--- | ---: |\n|  2026-11-22 23:00:50  | %s |\n" % note, "2026-11-22", now),
                         "2026-11-22T23:00:50Z")
        replaced = {**self.issue(8, "2026-11-22", created="T08:00:00Z"), "body": body}
        with mock.patch.object(daily_report, "get", return_value=[replaced]), mock.patch.object(daily_report, "age_hours") as age:
            got = daily_report.latest("At1a8/inferpilot")
        self.assertEqual((got["scan_at"], got["created_at"]), ("2026-11-22T23:00:00Z", "2026-11-22T08:00:00Z"))
        age.assert_called_once_with("2026-11-22T23:00:00Z")
        self.assertEqual(daily_report.age_hours(got["scan_at"], now), 10.0)
        # A report whose header does not say is as old as its issue, as before.
        with mock.patch.object(daily_report, "get", return_value=[self.issue(8, "2026-11-22", created="T08:00:00Z")]), \
                mock.patch.object(daily_report, "age_hours") as age:
            self.assertEqual(daily_report.latest("At1a8/inferpilot")["scan_at"], "")
        age.assert_called_once_with("2026-11-22T08:00:00Z")

    def test_it_never_writes(self):
        src = (Path(__file__).resolve().parent.parent / "scripts" / "daily_report.py").read_text()
        self.assertNotRegex(src, r"method=|\"POST\"|\"PATCH\"|\"PUT\"|\"DELETE\"")


class ShareDailyReportTest(unittest.TestCase):
    """The daily report as an issue in InferPilot's repository, with GITHUB_TOKEN; GitHub is mocked."""

    # A report without the header that says when its scan started: one from before reports said it, or put there
    # by hand. A scan's report says it, and is not shared without (REPORT).
    BARE = (daily_report.MARKER + "\n# InferPilot daily report 2026-11-23 — sglang main `2be81e0ddc`\n\n"
            "| [#48414](https://github.com/sgl-project/sglang/pull/48414) [Feat] kimi_k3: Merge the Day-0 branch | 2026-11-16 |\n\n"
            "## 5. Model support dashboard\n\n" + dashboard() + "\n")
    HEADER = "| Scanned (UTC) | Image | Sources |\n|---|---|---|\n| %s | `img` | ci, issues, upstream |\n\n"
    REPORT = BARE.replace("`2be81e0ddc`\n\n", "`2be81e0ddc`\n\n" + HEADER % "2026-11-23 09:17:06", 1)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.report = Path(tmp.name) / "daily_report.md"

    def share(self, body=None, token="t", shared=None, post=None, flags=(), after=None, repo="At1a8/inferpilot", writer=True,
              others=(), lost=False, unread=None, unsaid=False, becomes=None, then=None):
        """shared: the latest shared report as the script first finds it; where it is that day's, its issue has that
        text, which the script reads again by its number and writes to (the updates it made: self.updated).
        post: what GitHub answers a post, or an update, with when it is an exception; such an update arrives all the
        same unless `lost`. after: what the latest report is when it is looked up again after a post GitHub did not
        answer, or what reading the issue again raises. others: what other scans write to the day's issue meanwhile:
        the first once this script has found the issue (None for nothing), each next one right after an update of
        this script's. unread: what reading the issue raises before anything was written to it. unsaid: GitHub did
        not say what a member or a collaborator may do in the repository, whose issues are then not counted.
        becomes: what somebody made of the day's issue once the script had found it (its `title`, its `body`), and
        then: right after the script's first update of it. repo: given with --repo, or the checkout's origin when
        None. writer: whether the token's account can write to the repository, or what asking GitHub raises.
        A text given for a shared report stands for one: it gets the report's marker where it has none."""
        self.report.write_text(self.REPORT if body is None else body)
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
        if token:
            env["GITHUB_TOKEN"] = token
        def marked(text):
            return text if text is None or daily_report.MARKER in text else daily_report.MARKER + "\n" + text

        def report(found):
            return {**found, "body": marked(found["body"])} if isinstance(found, dict) and "body" in found else found

        shared, after = report(shared), report(after)
        posted, self.updated, others = [], [], [marked(o) for o in others]
        found = shared if isinstance(shared, dict) else {}  # (an exception: the look for the day's report fails)
        issue = {"number": found.get("number"), "html_url": found.get("url", ""), "body": found.get("body", ""),
                 "title": daily_report.title(found.get("date", ""))}
        issue.update(becomes or {})

        def fake_post(repo, title, text, tok):
            posted.append((repo, title, text, tok))
            if isinstance(post, Exception):
                raise post
            return {"number": 7, "html_url": "https://github.com/At1a8/inferpilot/issues/7"}

        def fake_update(repo, number, text, tok):
            self.updated.append((repo, number, text, tok))
            if not (isinstance(post, Exception) and lost):
                issue["body"] = text
                if others:
                    issue["body"] = others.pop(0)
            if then and len(self.updated) == 1:
                issue.update(then)
            if isinstance(post, Exception):
                raise post
            return {"number": number, "html_url": "https://github.com/At1a8/inferpilot/issues/%d" % number}

        def fake_get(path):
            self.reads.append(path)
            if unread is not None and not self.updated:
                raise unread
            if isinstance(after, Exception) and self.updated:
                raise after
            if len(self.reads) == 1 and others and not self.updated:
                first = others.pop(0)
                issue["body"] = issue["body"] if first is None else first
            return dict(issue)

        self.reads, self.before = [], []
        answers = [shared or {}] + ([] if after is None else [after])

        def lookup(repo, asked=None, before=""):
            self.before.append(before)
            if unsaid and asked is not None:
                asked["said"] = True
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.lookups = mock.MagicMock(side_effect=lookup)
        self.asked = mock.MagicMock(side_effect=[writer] if isinstance(writer, Exception) else None, return_value=writer)
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err, mock.patch.object(daily_report, "latest", self.lookups), \
                mock.patch.object(daily_report, "get", fake_get), mock.patch.object(daily_report, "default_repo", lambda: "o/origin"), \
                mock.patch.object(share_daily_report, "post", side_effect=fake_post), \
                mock.patch.object(share_daily_report, "can_write", self.asked), \
                mock.patch.object(share_daily_report, "update", side_effect=fake_update):
            rc = share_daily_report.main([str(self.report), *(["--repo", repo] if repo else []), *flags])
        return rc, out.getvalue(), err.getvalue(), posted

    def test_an_account_that_cannot_write_to_the_repository_opens_no_issue(self):
        """GitHub lets any account open an issue in a public repository. The next scan takes an issue for a report
        only when its account can write there, and so does this script when it looks for the day's report: an
        issue of another account would be opened again by every scan of the day, and after a post GitHub did not
        answer. Nothing is opened, and the report stays a file for someone who can."""
        rc, out, err, posted = self.share(writer=False)
        self.assertEqual((rc, out, posted), (2, "", []))
        self.assertIn("not shared; the account of GITHUB_TOKEN cannot write to At1a8/inferpilot, and only an issue of an account "
                      "that can is taken for a day's report (README step 1). Have someone who can share it by hand", err)
        self.asked.assert_called_once_with("At1a8/inferpilot")
        # Not asked where nothing is opened: without a token, for a dry run, for a report that is shared already.
        day = {"date": "2026-11-23", "number": 7, "url": "https://github.com/At1a8/inferpilot/issues/7", "body": self.REPORT}
        for kwargs in ({"token": ""}, {"flags": ["--dry-run"]}, {"shared": day}):
            self.share(writer=False, **kwargs)
            self.asked.assert_not_called()
        # An issue that is replaced is a report already, whoever replaces it: GitHub says who may edit it.
        rc, out, err, posted = self.share(shared={**day, "body": self.REPORT + "\nolder"}, writer=False)
        self.assertEqual((rc, json.loads(out)["action"], len(self.updated)), (0, "updated", 1))
        self.asked.assert_not_called()
        # GitHub cannot be asked: nothing is opened either, and a token it refuses is a token that cannot share.
        down = share_daily_report.urllib.error.URLError("timed out")
        denied = share_daily_report.urllib.error.HTTPError("https://api.github.com", 401, "Bad credentials", {}, None)
        for writer, code in ((down, 1), (denied, 2)):
            rc, out, err, posted = self.share(writer=writer)
            self.assertEqual((rc, out, posted), (code, "", []), writer)
            self.assertIn("cannot read At1a8/inferpilot with GITHUB_TOKEN", err)

    def test_whether_an_account_can_write_is_what_github_says_of_the_repository(self):
        for answer, can in (({"permissions": {"push": True, "pull": True}}, True), ({"permissions": {"push": False, "pull": True}}, False),
                            ({"permissions": {"triage": True}}, False), ({}, False), ({"permissions": None}, False)):
            with mock.patch.object(daily_report, "get", return_value=answer) as get:
                self.assertIs(share_daily_report.can_write("At1a8/inferpilot"), can, answer)
            get.assert_called_once_with("/repos/At1a8/inferpilot")

    def test_what_is_checked_is_what_is_posted(self):
        checked = []
        check = daily_report.check
        with mock.patch.object(daily_report, "check", side_effect=lambda body, host="": checked.append(body) or check(body, host)):
            rc, out, err, posted = self.share()
        self.assertEqual((rc, checked), (0, [posted[0][2]]), "the body read once is the one checked and the one posted")
        self.assertEqual(posted[0][3], "t", "posted with GITHUB_TOKEN")

    def test_a_post_github_did_not_answer_is_looked_up_before_anything_else(self):
        timeout = share_daily_report.urllib.error.URLError("timed out")
        day = {"date": "2026-11-23", "number": 9, "url": "https://github.com/At1a8/inferpilot/issues/9", "body": self.REPORT + "\r\n"}
        rc, out, err, posted = self.share(post=timeout, after=day)
        self.assertEqual((rc, json.loads(out)["action"], json.loads(out)["url"]), (0, "created", day["url"]), "opened all the same")
        # The day's issue is looked for, not the latest report: another container may have shared the day after's by then.
        self.assertEqual(self.before, ["", "2026-11-24"])
        # No issue of the day in sight is not a post that failed: GitHub may have taken it without saying so, and
        # it shows a little later. The command run again at once would open a second issue for the day.
        for seen in ({}, {**day, "date": "2026-11-22", "number": 4}):
            rc, out, err, posted = self.share(post=timeout, after=seen)
            self.assertEqual((rc, out, len(posted)), (6, "", 1), seen)
            self.assertIn("timed out>, and \"InferPilot daily report 2026-11-23\" is not among the issues of At1a8/inferpilot now: what was "
                          "sent may still arrive. Write nothing by hand, and do not run the command again right away", err)
            self.assertRegex(err, r"the command then opens it only where it is not: python3 .*daily_report\.md --repo At1a8/inferpilot "
                                  r"--dry-run\n$")
        # That day's issue is there, with another report: another container opened it meanwhile. Whether this
        # one was opened as well is not known, and the other's report is not to be written over by hand: the
        # command looks before it writes.
        rc, out, err, posted = self.share(post=timeout, after={**day, "body": "another scan's report"})
        self.assertEqual((rc, out), (6, ""), "not created: the day's issue says something else")
        self.assertIn("%s does not say what this report says: what was sent may be on its way, or another scan's report has come in "
                      "its place" % day["url"], err)
        self.assertRegex(err, r"run the command again, which leaves the report of a later scan where it is: python3 .*daily_report\.md "
                              r"--repo At1a8/inferpilot\n$")
        self.assertNotIn("by hand", err)
        rc, out, err, posted = self.share(post=timeout, after=share_daily_report.urllib.error.URLError("down"))
        self.assertEqual((rc, out), (6, ""), "cannot tell")
        self.assertRegex(err, r"cannot be read to tell whether it was opened \(.*\)\. Write nothing by hand for now: in a few minutes "
                              r"the same command with --dry-run says whether \"InferPilot daily report 2026-11-23\" is there, and what is "
                              r"left to do: python3 .*daily_report\.md --repo At1a8/inferpilot --dry-run\n$")
        truncated = share_daily_report.http.client.IncompleteRead(b"{")
        self.assertEqual(self.share(post=truncated, after=day)[0], 0, "a truncated answer is no answer either")
        self.assertEqual(self.share(post=timeout, after=truncated)[0], 6, "nor one read back truncated")
        self.assertEqual(self.share(shared=truncated)[0::3], (1, []), "the first lookup cut short posts nothing")
        bad_gateway = share_daily_report.urllib.error.HTTPError("https://api.github.com", 502, "Bad Gateway", {}, None)
        self.assertEqual(self.share(post=bad_gateway, after=day)[0], 0, "a 5xx is no answer either")
        invalid = share_daily_report.urllib.error.HTTPError("https://api.github.com", 422, "Unprocessable", {}, None)
        self.assertEqual((self.share(post=invalid)[0], self.lookups.call_count), (1, 1), "a 4xx is GitHub's answer: no second look")

    def test_a_checked_report_becomes_the_days_issue(self):
        rc, out, err, posted = self.share()
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["url"], "https://github.com/At1a8/inferpilot/issues/7")
        self.assertEqual(posted, [("At1a8/inferpilot", "InferPilot daily report 2026-11-23", self.REPORT, "t")],
                         "titled as daily_report.py latest reads it back, the whole file as the body")

    def test_every_scan_shares_its_report_in_the_place_of_that_days(self):
        """A day has one report, and every scan shares its own: whatever was shared that day before, by a scan an
        hour ago or by another container, this scan's report takes its place. Nobody is asked, and no flag says
        that the scan was run again."""
        day = {"date": "2026-11-23", "number": 5, "url": "https://github.com/At1a8/inferpilot/issues/5", "body": "the morning's report"}
        rc, out, err, posted = self.share(shared=day)
        self.assertEqual((rc, json.loads(out)["action"], json.loads(out)["url"], posted), (0, "updated", day["url"], []), err)
        self.assertEqual(self.updated, [("At1a8/inferpilot", 5, self.REPORT, "t")],
                         "the same issue, the whole file in the place of its text")
        # It says the same already, as GitHub gives a body back: nothing to write, with or without a token.
        same = {**day, "body": self.REPORT.replace("\n", "\r\n") + "\r\n"}
        for token in ("t", ""):
            rc, out, err, posted = self.share(shared=same, token=token)
            self.assertEqual((rc, json.loads(out)["action"], json.loads(out)["url"], posted, self.updated), (0, "exists", day["url"], [], []), err)
        # A day without its report yet gets it as on any other day; a later day's report is not replaced by an older one.
        rc, out, err, posted = self.share(shared={**day, "date": "2026-11-22"})
        self.assertEqual((rc, json.loads(out)["action"], len(posted), self.updated), (0, "created", 1, []), "the day before's does not stop today's")
        rc, out, err, posted = self.share(shared={**day, "date": "2026-11-24"})
        self.assertEqual((rc, out, posted, self.updated), (1, "", [], []))
        self.assertIn("newer than this one of 2026-11-23", err)
        # What it would do, and without a token what a human does instead.
        rc, out, err, posted = self.share(shared=day, flags=["--dry-run"])
        self.assertEqual((rc, json.loads(out)["replaces"], posted, self.updated), (0, day["url"], [], []))
        rc, out, err, posted = self.share(shared=day, token="")
        self.assertEqual((rc, out, self.updated), (2, "", []))
        self.assertIn("put it in the place of the text of %s by hand" % day["url"], err)
        self.assertRegex(err, r"or later with: python3 .*daily_report\.md --repo At1a8/inferpilot\n$",
                         "the command that does it once the token is set, in the repository this one was given")
        # Without --repo the command names none either: it is the checkout's origin both times.
        rc, out, err, posted = self.share(shared=day, token="", repo=None)
        self.assertRegex(err, r"or later with: python3 .*daily_report\.md\n$")
        rc, out, err, posted = self.share(token="", repo="other/fork")
        self.assertRegex(err, r"or later with: python3 .*daily_report\.md --repo other/fork\n$", "also for a report that replaces none")
        # The report is checked before anything: one that may not be shared replaces nothing.
        self.assertEqual(self.share(body=self.REPORT + "weights in /data/models/x\n", shared=day)[0], 3)
        self.assertEqual(self.updated, [])
        # There is no word for a scan that was run again: every scan shares in the same way.
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            share_daily_report.main([str(self.report), "--update"])

    def started(self, at, text="", window=False):
        """The report, with the header that says when its scan started. `window`: as a report from before the scans
        stopped looking back said it, at the end of its window."""
        head = ("| Window (UTC) | Image | Sources | Previous report |\n|---|---|---|---|\n| 2026-11-22 → %s | `img` | ci, issues, upstream | none |\n\n"
                if window else self.HEADER) % at
        return self.BARE.replace("`2be81e0ddc`\n\n", "`2be81e0ddc`\n\n" + head, 1) + text

    def test_the_days_report_is_its_latest_scans(self):
        """Two containers scan on a day, and the one that started first finishes last: its report is the older
        account of the day, and does not take the place of the other's. Which scan is the later one the two
        reports say themselves, in their headers. This one says it, or is not shared; where the shared one does not
        say, as one from before the header gave the time, this one takes the place."""
        day = {"date": "2026-11-23", "number": 5, "url": "https://github.com/At1a8/inferpilot/issues/5"}
        mine = self.started("2026-11-23 09:17:06")
        self.assertEqual(daily_report.scan_time(mine, "2026-11-23"), "2026-11-23T09:17:06Z")
        for token in ("t", ""):  # nothing to write: no token is asked for
            rc, out, err, posted = self.share(body=mine, shared={**day, "body": self.started("2026-11-23 09:30:00", "of the later scan\n")}, token=token)
            got = json.loads(out)
            self.assertEqual((rc, got["action"], got["url"], got["scan_at"], got["this_scan_at"], posted, self.updated),
                             (0, "newer", day["url"], "2026-11-23T09:30:00Z", "2026-11-23T09:17:06Z", [], []), err)
        # (the day's report may be one from before the scans stopped looking back, whose header ends a window with that time)
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": self.started("2026-11-23 09:30", "of the later scan\n", window=True)})
        self.assertEqual((rc, json.loads(out)["action"], json.loads(out)["scan_at"]), (0, "newer", "2026-11-23T09:30:00Z"))
        for what, theirs in (("of an earlier scan", self.started("2026-11-23 08:05:00", "of the morning\n")),
                             ("of the same scan, written again", self.started("2026-11-23 09:17:06", "before the dashboard was put right\n")),
                             ("to the minute, of an earlier one", self.started("2026-11-23 09:17", "older\n", window=True)),
                             ("that does not say", self.BARE + "by hand\n"),
                             ("that says another day's time", self.started("2026-11-24 01:00:00", "odd\n")),
                             ("that says a time that has not come", self.started("2026-11-23 09:30:00", "odd\n").replace("2026-11-23 09:30:00", "2099-11-23 09:30:00"))):
            rc, out, err, posted = self.share(body=mine, shared={**day, "body": theirs})
            self.assertEqual((rc, json.loads(out)["action"], len(self.updated)), (0, "updated", 1), what)
        # This report does not say when its scan started, or says a time that cannot be it: it could take the place of
        # a later scan's, and is not shared (daily_report.py check, exit 9). Nothing is looked up, and nothing written.
        for what, body in (("no header", self.BARE), ("another day's time", self.started("2026-11-24 01:00:00")),
                           ("to the day only", self.started("2026-11-23")),
                           ("a time elsewhere in the header", self.started("soon").replace("| `img` |", "| `img` (2026-11-22 → 2026-11-23 08:00) |")),
                           ("a time in a line that is no table", self.BARE.replace("`2be81e0ddc`\n\n", "`2be81e0ddc`\n\nScanned 2026-11-22 → 2026-11-23 08:00\n\n", 1))):
            for flags in ((), ("--dry-run",)):
                rc, out, err, posted = self.share(body=body, shared={**day, "body": self.started("2026-11-23 09:30:00", "of a later scan\n")}, flags=list(flags))
                self.assertEqual((rc, out, posted, self.updated, self.reads), (9, "", [], [], []), what)
                self.assertIn("does not say when its scan started", err, what)
        # For a dry run as well: it says what would be left as it is.
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": self.started("2026-11-23 09:30:00", "later\n")}, flags=["--dry-run"])
        self.assertEqual((rc, json.loads(out)["action"]), (0, "newer"))

    def test_an_update_github_did_not_answer_is_looked_up_before_anything_else(self):
        timeout = share_daily_report.urllib.error.URLError("timed out")
        day = {"date": "2026-11-23", "number": 5, "url": "https://github.com/At1a8/inferpilot/issues/5", "body": "the morning's report"}
        rc, out, err, posted = self.share(shared=day, post=timeout)
        self.assertEqual((rc, json.loads(out)["action"], json.loads(out)["url"]), (0, "updated", day["url"]), "replaced all the same")
        # It is the issue that was written to which is read again, by its number: by then the latest report may be
        # the next day's, from another container, and would say nothing of this one.
        self.assertEqual((set(self.reads), self.lookups.call_count), ({"/repos/At1a8/inferpilot/issues/5"}, 1))
        # The issue does not say what the report says: that is no answer either. The update may be on its way, or
        # another scan's report has come there, and one put there by hand could overwrite a newer report: cannot
        # tell, not failed, and the command, which looks before it writes, is what is run again.
        for others in ((), (None, "another scan's report")):
            rc, out, err, posted = self.share(shared=day, post=timeout, lost=not others, others=others)
            self.assertEqual((rc, out), (6, ""), others)
            self.assertIn("%s does not say what this report says: what was sent may be on its way, or another scan's report has come "
                          "in its place. Look at the issue again in a few minutes" % day["url"], err)
            self.assertRegex(err, r"run the command again, which leaves the report of a later scan where it is: python3 .*daily_report\.md "
                                  r"--repo At1a8/inferpilot\n$")
            self.assertNotIn("by hand", err)
        rc, out, err, posted = self.share(shared=day, post=timeout, after=share_daily_report.urllib.error.URLError("down"))
        self.assertEqual((rc, out), (6, ""), "cannot tell")
        self.assertIn("whether it was updated", err)
        denied = share_daily_report.urllib.error.HTTPError("https://api.github.com", 403, "Forbidden", {}, None)
        rc, out, err, posted = self.share(shared=day, post=denied)
        self.assertEqual((rc, out, self.lookups.call_count), (2, "", 1), "a 4xx is GitHub's answer: no second look")
        self.assertIn("GITHUB_TOKEN cannot edit issues", err)

    def test_the_issue_is_read_before_it_is_written_to_and_after(self):
        """GitHub has no write that is refused when the issue changed since it was read. Between the look for the
        day's report and the write, another scan may have put its report there; and right after the write, one that
        looked before it may put its own over it. The issue is read just before each write and again after it, and
        the same rules decide once more: a later scan's report keeps the place, an earlier one's is written over."""
        day = {"date": "2026-11-23", "number": 5, "url": "https://github.com/At1a8/inferpilot/issues/5"}
        mine, morning = self.started("2026-11-23 09:17:06"), self.started("2026-11-23 08:05:00", "of the morning\n")
        earlier, later = self.started("2026-11-23 09:00:00", "of a scan before this one\n"), self.started("2026-11-23 10:00:00", "of a later scan\n")
        issue = "/repos/At1a8/inferpilot/issues/5"
        # Nothing came in between: read, written, read again.
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": morning})
        self.assertEqual((rc, json.loads(out)["action"], len(self.updated), self.reads), (0, "updated", 1, [issue, issue]), err)
        # A later scan's report came there after the look for the day's: it keeps the place, and nothing is written.
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": morning}, others=[later])
        self.assertEqual((rc, json.loads(out)["action"], json.loads(out)["scan_at"], self.updated), (0, "newer", "2026-11-23T10:00:00Z", []), err)
        # An earlier scan's came there: it is written over, like the morning's.
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": morning}, others=[earlier])
        self.assertEqual((rc, json.loads(out)["action"], len(self.updated)), (0, "updated", 1), err)
        # This report itself is there by then (a director that shared it, did not return, and shares it again).
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": morning}, others=[mine])
        self.assertEqual((rc, json.loads(out)["action"], self.updated), (0, "exists", []), err)
        # Right after the write an earlier scan, which had looked before it, puts its own report over it: written again.
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": morning}, others=[None, earlier])
        self.assertEqual((rc, json.loads(out)["action"], len(self.updated), len(self.reads)), (0, "updated", 2, 3), err)
        # A later scan does the same: its report keeps the place, and this one is said to have been overtaken.
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": morning}, others=[None, later])
        self.assertEqual((rc, json.loads(out)["action"], len(self.updated)), (0, "newer", 1), err)
        # Written over every time: which report stays there cannot be told, and the script does not go on for ever.
        tries = share_daily_report.TRIES
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": morning}, others=[None] + [earlier] * tries)
        self.assertEqual((rc, out, len(self.updated), len(self.reads)), (6, "", tries, tries + 1))
        self.assertIn("written to %s %d times, and each time another report came after it" % (day["url"], tries), err)
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": morning}, others=[None] + [earlier] * (tries - 1))
        self.assertEqual((rc, json.loads(out)["action"], len(self.updated)), (0, "updated", tries), "the last write stood")

    def test_a_read_that_fails_is_not_a_write_that_was_refused(self):
        """The issue is read before each write and after it. A read GitHub refuses says nothing of the token's right
        to edit: before anything was written it is a failure with nothing done, and after a write it leaves what
        the issue says unknown, which is not the same as not shared."""
        day = {"date": "2026-11-23", "number": 5, "url": "https://github.com/At1a8/inferpilot/issues/5", "body": "the morning's report"}
        limited = share_daily_report.urllib.error.HTTPError("https://api.github.com", 403, "rate limit exceeded", {}, None)
        down = share_daily_report.urllib.error.URLError("down")
        for failure in (limited, down):
            rc, out, err, posted = self.share(shared=day, unread=failure)
            self.assertEqual((rc, out, self.updated), (1, "", []), failure)
            self.assertIn("that day's issue cannot be read (", err)
            self.assertIn("and nothing was written to it; put it in the place of the text of %s by hand only where the same command "
                          "with --dry-run then says it replaces that issue" % day["url"], err)
            self.assertNotIn("cannot edit issues", err)
            rc, out, err, posted = self.share(shared=day, after=failure)
            self.assertEqual((rc, out, len(self.updated)), (6, "", 1), failure)
            self.assertIn("written to that day's issue, which cannot be read again to tell whether the report is there", err)
            self.assertRegex(err, r"run the command again where it does not say what this report says: python3 .*daily_report\.md "
                                  r"--repo At1a8/inferpilot\n$")
            self.assertNotIn("cannot edit issues", err)
        # A write GitHub refuses is the token's: nothing is looked up again.
        rc, out, err, posted = self.share(shared=day, post=limited)
        self.assertEqual((rc, out, len(self.updated), len(self.reads)), (2, "", 1, 1))
        self.assertIn("GITHUB_TOKEN cannot edit issues", err)
        gone = share_daily_report.urllib.error.HTTPError("https://api.github.com", 410, "Gone", {}, None)
        self.assertEqual(self.share(shared=day, post=gone)[0], 1)
        # One GitHub refuses after this script wrote there is not the token's: it could edit a moment ago. The
        # report that was written over this one in between stays, and this one is not shared.
        with mock.patch.object(share_daily_report, "update", side_effect=[None, limited]) as update, \
                mock.patch.object(daily_report, "latest", return_value=day), mock.patch.object(share_daily_report, "can_write", return_value=True), \
                mock.patch.object(daily_report, "get", side_effect=[
                    {"html_url": day["url"], "title": daily_report.title(day["date"]), "body": daily_report.MARKER + "\nthe morning's report"},
                    {"html_url": day["url"], "title": daily_report.title(day["date"]),
                     "body": daily_report.MARKER + "\nanother scan's, started earlier"}]), \
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.report.write_text(self.REPORT)
            rc = share_daily_report.main([str(self.report), "--repo", "At1a8/inferpilot"])
        self.assertEqual((rc, out.getvalue(), update.call_count), (1, "", 2))
        self.assertIn("HTTP 403 from GitHub, after another report was written over this one there; put it in the place of", err.getvalue())
        self.assertNotIn("cannot edit issues", err.getvalue())

    def test_an_issue_that_is_no_longer_the_days_report_is_not_written_to(self):
        """The day's issue is found by its title and its marker when the reports are looked through, and written to
        by its number a moment later. Whoever can write to the repository can retitle it for another day in between,
        or put another text there: each read asks again whether it is that day's report, and one that is not is not
        this report's place."""
        day = {"date": "2026-11-23", "number": 5, "url": "https://github.com/At1a8/inferpilot/issues/5", "body": "the morning's report"}
        other_day, other_text = {"title": daily_report.title("2026-11-24")}, {"body": "Notes of a meeting, put here by hand."}
        # (a title of another use is no report's because the day is still in it, nor is the report's title with more after it)
        for becomes in (other_day, other_text, {"title": "Weekly notes"}, {"title": "Incident notes 2026-11-23"},
                        {"title": "InferPilot daily report 2026-11-23, superseded"}, {"title": "Old: InferPilot daily report 2026-11-23"}):
            rc, out, err, posted = self.share(shared=day, becomes=becomes)
            self.assertEqual((rc, out, self.updated, posted), (1, "", [], []), becomes)
            self.assertIn("not shared; %s is no longer the report of 2026-11-23: it was retitled, or its text has lost the report's "
                          "marker, since the reports were looked through, and nothing was written to it" % day["url"], err)
            self.assertRegex(err, r"Run the command again, which looks for that day's report anew: python3 .*daily_report\.md "
                                  r"--repo At1a8/inferpilot\n$")
        # After this script wrote there: the report may be in an issue that is another day's now, or gone from it.
        for then in (other_day, other_text):
            rc, out, err, posted = self.share(shared=day, then=then)
            self.assertEqual((rc, out, len(self.updated)), (6, "", 1), then)
            self.assertIn("written to that day's issue, and %s is no longer the report of 2026-11-23" % day["url"], err)
            self.assertIn("whether this report is shared cannot be told", err)
            # (and after an update GitHub did not answer, which is looked up: the text alone does not make it the day's)
            timeout = share_daily_report.urllib.error.URLError("timed out")
            rc, out, err, posted = self.share(shared=day, post=timeout, then=then)
            self.assertEqual((rc, out, len(self.updated)), (6, "", 1), then)
            self.assertIn("timed out>, and %s is no longer the report of 2026-11-23" % day["url"], err)
        # One that is the day's still is written to as ever, whatever else changed about it.
        rc, out, err, posted = self.share(shared=day, becomes={"state": "closed", "labels": [{"name": "report"}]})
        self.assertEqual((rc, json.loads(out)["action"], len(self.updated)), (0, "updated", 1))

    def test_a_report_a_newer_table_wrote_is_not_replaced(self):
        """Every scan of a day starts from the day before, so it does not see what another scan of the day shared.
        One from a checkout whose table of the model support dashboard is older would put a smaller dashboard in the
        place of that one: the rows, columns or pull requests the newer table has more would be gone, with what was
        decided for them. The script reads the dashboard of the report it is about to replace."""
        day = {"date": "2026-11-23", "number": 5, "url": "https://github.com/At1a8/inferpilot/issues/5"}
        ahead = self.REPORT.replace("| **GLM-5.3-Flash** |", "| **GLM-6** |") + "of a newer checkout\n"
        self.assertNotEqual(ahead.count("| **GLM-6** |"), 0)
        self.assertEqual(share_daily_report.newer_table(ahead), "row GLM-6")
        for flags, token in (((), "t"), (("--dry-run",), "t"), ((), "")):  # before anything is written, or asked for
            rc, out, err, posted = self.share(shared={**day, "body": ahead}, flags=flags, token=token)
            self.assertEqual((rc, out, posted, self.updated), (8, "", [], []), (flags, token))
            self.assertIn("that day's report (%s) carries a model support dashboard with what this checkout's table does not define "
                          "(row GLM-6): a newer table wrote it" % day["url"], err)
            self.assertIn("Update the InferPilot checkout, then scan again.", err)
        # Also when it came there after the look for the day's report.
        rc, out, err, posted = self.share(shared={**day, "body": "the morning's report"}, others=[ahead])
        self.assertEqual((rc, out, self.updated), (8, "", []))
        # A later scan's report keeps its place for that alone, whatever table wrote it; one without a dashboard,
        # or with one that does not read, has nothing a whole one would take away.
        mine = self.started("2026-11-23 09:17:06")
        rc, out, err, posted = self.share(body=mine, shared={**day, "body": self.started("2026-11-23 10:00:00").replace("| **GLM-5.3-Flash** |", "| **GLM-6** |")})
        self.assertEqual((rc, json.loads(out)["action"]), (0, "newer"))
        for theirs in ("the morning's report", model_support.BLOCK.sub("", self.REPORT) + "by hand\n",
                       self.REPORT.replace(model_support.CLOSE, "") + "cut short\n"):
            self.assertEqual(share_daily_report.newer_table(theirs), "")
            rc, out, err, posted = self.share(shared={**day, "body": theirs})
            self.assertEqual((rc, json.loads(out)["action"]), (0, "updated"), theirs[:30])

    def test_an_issue_is_edited_with_its_text_alone(self):
        seen = []

        def urlopen(req, timeout=0):
            seen.append((req.get_method(), req.full_url, json.loads(req.data), req.get_header("Authorization")))
            return io.BytesIO(b'{"number": 5, "html_url": "u"}')

        with mock.patch.object(share_daily_report.urllib.request, "urlopen", urlopen):
            share_daily_report.update("At1a8/inferpilot", 5, "the report", "t")
            share_daily_report.post("At1a8/inferpilot", "InferPilot daily report 2026-11-23", "the report", "t")
        self.assertEqual(seen, [
            ("PATCH", "https://api.github.com/repos/At1a8/inferpilot/issues/5", {"body": "the report"}, "Bearer t"),
            ("POST", "https://api.github.com/repos/At1a8/inferpilot/issues",
             {"title": "InferPilot daily report 2026-11-23", "body": "the report"}, "Bearer t")],
            "an update leaves the issue's title, state and labels as they are")

    def test_a_report_older_than_the_latest_shared_is_not_posted(self):
        newer = {"date": "2026-11-24", "number": 9, "url": "https://github.com/At1a8/inferpilot/issues/9"}
        rc, out, err, posted = self.share(shared=newer)
        self.assertEqual((rc, out, posted), (1, "", []))
        self.assertIn("newer than this one of 2026-11-23", err)

    def test_nothing_is_posted_without_a_token_or_a_clean_report(self):
        self.assertEqual(self.share(token="")[0::3], (2, []))
        self.assertEqual(self.share(body=self.REPORT + "weights in /data/models/x\n")[0::3], (3, []))
        self.assertEqual(self.share(body=self.REPORT + "| [#46784](https://github.com/sgl-project/sglang/pull/46784) | x |\n")[0::3], (5, []))
        self.assertEqual(self.share(body=model_support.BLOCK.sub("", self.REPORT))[0::3], (7, []), "no model support dashboard")
        self.assertEqual(self.share(body=self.REPORT.replace(daily_report.MARKER, ""))[0::3], (1, []), "no marker")
        self.assertEqual(self.share(body=self.REPORT.replace("# InferPilot daily report 2026-11-23", "# Report"))[0::3], (1, []))
        rc, out, err, posted = self.share(flags=["--dry-run"])
        self.assertEqual((rc, json.loads(out)["title"], posted), (0, "InferPilot daily report 2026-11-23", []))

    def test_a_dry_run_says_what_may_be_done_by_hand_and_nothing_where_it_cannot_tell(self):
        """Whoever shares a report by hand does what the dry run says it would do, and nothing else: it writes
        nothing, reads with whatever token there is or with none, and takes the same look at the issues as the
        command that shares."""
        day = {"date": "2026-11-23", "number": 5, "url": "https://github.com/At1a8/inferpilot/issues/5", "body": "the morning's report"}
        for token in ("", "t"):
            rc, out, err, posted = self.share(flags=["--dry-run"], token=token)
            self.assertEqual((rc, json.loads(out)["would"], posted, self.updated, self.reads),
                             (0, "open a new issue with this title and the report as its text", [], [], []))
            self.assertNotIn("replaces", json.loads(out))
            rc, out, err, posted = self.share(shared=day, flags=["--dry-run"], token=token)
            self.assertEqual((rc, json.loads(out)["would"], json.loads(out)["replaces"], posted, self.updated),
                             (0, "put the report in the place of the text of %s" % day["url"], day["url"], [], []))
            # What is to be left as it is, it says in the words the command that shares has for it.
            rc, out, err, posted = self.share(shared={**day, "body": self.REPORT}, flags=["--dry-run"], token=token)
            self.assertEqual((rc, json.loads(out)["action"], "would" in out), (0, "exists", False))
            rc, out, err, posted = self.share(shared={**day, "date": "2026-11-24"}, flags=["--dry-run"], token=token)
            self.assertEqual((rc, out), (1, ""))
            # GitHub did not say what a member or a collaborator may do there: their issues were not counted, and
            # the day's report may be one of them. Nothing is said that somebody would then do by hand.
            # (whatever the look found: an issue it would call the day's, as the one to replace, as the one that says
            # the same or holds a later scan's report, or as a later day's, may not be the one that is)
            for found in ({}, day, {**day, "body": self.REPORT}, {**day, "body": self.started("2026-11-23 23:59:59", "later\n")},
                          {**day, "date": "2026-11-24"}):
                rc, out, err, posted = self.share(shared=found, flags=["--dry-run"], token=token, unsaid=True)
                self.assertEqual((rc, out, posted, self.updated, self.reads), (1, "", [], [], []), found)
                self.assertIn("which issues of At1a8/inferpilot are reports cannot be told", err)
                self.assertRegex(err, r"Write nothing by hand on this answer; with such a token: python3 .*daily_report\.md "
                                      r"--repo At1a8/inferpilot --dry-run\n$")
                # Nor does the command that shares decide anything on such a look, whatever its token may write: the
                # issue it would open could be the day's second, and the one it would replace the wrong one.
                rc, out, err, posted = self.share(shared=found, token="t", unsaid=True)
                self.assertEqual((rc, out, posted, self.updated, self.reads), (2, "", [], [], []), found)
                self.assertIn("not shared; which issues of At1a8/inferpilot are reports cannot be told", err)
                self.assertRegex(err, r"that day's report may be an issue of one of them\. Nothing was written; with such a token: "
                                      r"python3 .*daily_report\.md --repo At1a8/inferpilot\n$")
        # What it says to replace is what the command would write to: it takes the look the command takes at the
        # issue just before it writes. The reports were looked through a moment ago, and the issue may have the
        # report of a later scan since, say what this report says, or be no report of the day any more.
        issue = "/repos/At1a8/inferpilot/issues/5"
        rc, out, err, posted = self.share(shared=day, flags=["--dry-run"])
        self.assertEqual((rc, json.loads(out)["replaces"], self.reads, self.updated), (0, day["url"], [issue], []))
        mine = self.started("2026-11-23 09:17:06")
        rc, out, err, posted = self.share(body=mine, shared=day, flags=["--dry-run"], others=[self.started("2026-11-23 09:30:00", "later\n")])
        self.assertEqual((rc, json.loads(out)["action"], "would" in out, self.updated), (0, "newer", False, []))
        rc, out, err, posted = self.share(shared=day, flags=["--dry-run"], others=[self.REPORT])
        self.assertEqual((rc, json.loads(out)["action"], "would" in out), (0, "exists", False))
        for becomes in ({"title": daily_report.title("2026-11-24")}, {"body": "Notes of a meeting, put here by hand."},
                        {"title": "Incident notes 2026-11-23"}):
            rc, out, err, posted = self.share(shared=day, flags=["--dry-run"], becomes=becomes)
            self.assertEqual((rc, out, self.updated), (1, "", []), becomes)
            self.assertIn("%s is no longer the report of 2026-11-23" % day["url"], err)
            self.assertRegex(err, r"Write nothing to it by hand; ask again, which looks for that day's report anew: python3 .*"
                                  r"daily_report\.md --repo At1a8/inferpilot --dry-run\n$")
        rc, out, err, posted = self.share(shared=day, flags=["--dry-run"], unread=share_daily_report.urllib.error.URLError("down"))
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("that day's issue cannot be read (", err)
        self.assertIn("Write nothing by hand on this answer; ask again: python3 ", err)
        # (a new issue is said where the day has none: there is no issue to look at again)
        self.assertEqual(self.share(flags=["--dry-run"])[0], 0)
        self.assertEqual(self.reads, [])
        # Without a token GitHub answers a few requests an hour: a look it refuses says what is enough for it.
        limited = share_daily_report.urllib.error.HTTPError("https://api.github.com", 403, "rate limit exceeded", {}, None)
        for token, hint in (("", True), ("t", False)):
            rc, out, err, posted = self.share(shared=limited, flags=["--dry-run"], token=token)
            self.assertEqual((rc, out), (1, ""))
            self.assertIn("cannot read the reports shared in At1a8/inferpilot (HTTP Error 403: rate limit exceeded)", err)
            self.assertEqual("GitHub answers only a few requests an hour without a GITHUB_TOKEN; one that can only read is enough for the "
                             "look at the issues, and so for --dry-run; share it by hand" in err, hint, token)

    def test_a_token_that_cannot_open_issues_is_named(self):
        denied = share_daily_report.urllib.error.HTTPError("https://api.github.com", 403, "Forbidden", {}, None)
        rc, out, err, posted = self.share(post=denied)
        self.assertEqual((rc, out, self.lookups.call_count), (2, "", 1))
        self.assertIn("GITHUB_TOKEN cannot open issues", err)
        self.assertIn("; share it by hand as the same command with --dry-run then says it would (README step 5), or later with: python3 ", err)


class ModelSupportTest(unittest.TestCase):
    """The model support dashboard (knowledge/model_support.md): its cells, the scan that brings it up to date and the
    report that carries it. GitHub is scripted."""

    # A small dashboard: two models on two platforms, three features, one of them kept in a repository of its own.
    TINY = {
        "schema": 1, "source": "", "as_of": {"pulls": "2026-11-25T00:00:00Z", "commits": {"o/fw": "a" * 40, "o/mono": "b" * 40}},
        "repos": {"": "o/fw", "mono": "o/mono"}, "other_platforms": ["npu"],
        "platforms": [{"id": "nvidia", "name": "NVIDIA", "is": "main on NVIDIA"},
                      {"id": "amd", "name": "AMD", "is": "ROCm on MI35x", "keywords": ["amd", "rocm", "mi3*"]}],
        "models": [{"id": "kimi", "name": "Kimi-K3.1", "aliases": ["kimi k3*"]},
                   {"id": "glm", "name": "GLM-5.3-Flash", "aliases": ["glm 5.3*", "glm5"]}],
        "groups": [{"title": "Serving", "features": ["pd", "sp"]}, {"title": "Kernels", "features": ["mono"]}],
        "features": [{"id": "pd", "name": "PD", "keywords": ["pd", "disaggregat*"]},
                     {"id": "sp", "name": "SP", "keywords": ["sp", "sequence parallel*"], "checks": ["python/srt/layernorm_sp.py"]},
                     {"id": "mono", "name": "AMD monokernel", "keywords": ["monokernel*"], "repo": "mono"}],
        "cells": {"kimi": {"nvidia": {"pd": ["#10"], "sp": ["#11"], "mono": ["–"]},
                           "amd": {"pd": ["draft #20"], "sp": ["✗", "open #21"], "mono": ["mono#3"]}},
                  "glm": {"nvidia": {"pd": ["(#12)", "open #14 into miles"], "sp": ["✗", "closed #13"], "mono": ["–"]},
                          "amd": {"sp": ["✗"]}}},
    }

    LINK = "https://redirect.github.com/o/fw/pull/"  # where the small dashboard's pull requests are linked to

    def tiny(self, **cells):
        """The small dashboard, with the cells given as model_platform_feature="entries" in place of its own."""
        d = json.loads(json.dumps(self.TINY))
        for key, text in cells.items():
            m, p, f = key.split("_")
            d["cells"].setdefault(m, {}).setdefault(p, {})[f] = [e for e in text.split("; ") if e]
        return model_support.Dashboard(d)

    def text(self, dash, key):
        return model_support.cell_text(dash.cell(tuple(key.split("_"))))

    @staticmethod
    def pull(number, state="open", base="", title="", at="2026-11-29"):
        return {"number": number, "title": title or "pull request %d" % number, "state": state, "base": base, "at": at}

    def github(self, pulls):
        """get_pull scripted: the pull requests given by number, HTTP 404 for any other."""
        def fetch(repo, number):
            if number not in pulls:
                raise model_support.urllib.error.HTTPError("https://api.github.com", 404, "Not Found", {}, None)
            if isinstance(pulls[number], Exception):
                raise pulls[number]
            return pulls[number]
        return fetch

    def test_the_repositorys_dashboard_is_the_table_it_started_as(self):
        store = model_support.load_store()
        self.assertEqual((len(store.models), len(store.platforms), len(store.features), len(store.keys())), (6, 2, 21, 252))
        self.assertEqual(store.counts(), {"nvidia": {"supported": 70, "reachable": 9, "pending": 8, "refused": 13, "none": 20},
                                          "amd": {"supported": 41, "reachable": 5, "pending": 8, "refused": 24, "none": 48}})
        for key, cell in (("muse-spark-open_amd_pd", "draft #52829"), ("deepseek-v4.1_nvidia_pp", "✗; open #40321"),
                          ("deepseek-v4.1_nvidia_pd", "#38798; #40323"), ("kimi-k3.1_amd_hicache", "(#51000)"),
                          ("glm-5.3-flash_nvidia_lora", "open #42795; open #37753 into sglang-miles"),
                          ("deepseek-v4.1_amd_amd-monokernel", "mono@3c567a6"), ("kimi-k3.1_nvidia_amd-monokernel", "–"),
                          ("deepseek-v4.1_amd_hisparse", "✗; closed #45707"), ("minimax-m3.1_amd_dp", "")):
            self.assertEqual(self.text(store, key), cell, key)
        text = model_support.STORE.read_text(encoding="utf-8")
        self.assertEqual(model_support.store_text(store), text,
                         "the file is kept as save writes it, a cell on a line: python3 scripts/model_support.py save")
        self.assertEqual(sum(line.startswith('    "') for line in text.splitlines()), len(store.cells), "one line per cell that has an entry")

    def test_a_cell_in_the_dashboards_notation(self):
        repos = {"": "o/fw", "mono": "o/mono"}
        for text in ("✗", "–", "#44666", "(#44666)", "open #40321", "draft #52829", "closed #43065", "open #47843 into backup/miles-20261019",
                     "merged #48902 into day0", "mono#26", "mono@3c567a6", "(mono#7)", "draft mono#9 into dev"):
            self.assertEqual(model_support.entry_text(model_support.parse_entry(text, repos)), text)
        for written, kept in (("x", "✗"), ("refused", "✗"), ("-", "–"), ("n/a", "–"), ("open #5 into main", "open #5"), ("merged #5", "#5"),
                              ("  draft   #6 ", "draft #6"), ("merged #5 into master", "merged #5 into master")):
            self.assertEqual(model_support.entry_text(model_support.parse_entry(written, repos)), kept, written)
        for bad in ("yes", "#", "44666", "open", "(open #5)", "open (#5)", "(#5) into miles", "(#5", "mono@xyz", "open mono@3c567a6",
                    "other#5", "#5 into", "supported", "open #5 into a`b", "open #5 into v1#9", "open #5 into a*b"):
            with self.assertRaises(model_support.Unreadable, msg=bad):
                model_support.parse_entry(bad, repos)
        cell = lambda text: model_support.cell_text(model_support.parse_cell(text, repos))  # noqa: E731
        link = "[#40321](https://redirect.github.com/o/fw/pull/40321)"
        self.assertEqual(cell("✗<br>open %s *new*" % link), "✗; open #40321", "as a report's table writes it")
        self.assertEqual(cell("([#5](https://github.com/o/fw/pull/5))<br>[mono@3c567a6](https://github.com/o/mono/commit/3c567a6)"),
                         "(#5); mono@3c567a6")
        self.assertEqual(cell("open #7; x; #7"), "✗; open #7", "each entry once, and ✗ first")
        self.assertEqual((cell(""), cell(" *new* ")), ("", ""))
        self.assertEqual(cell("closed #1; open #2"), "open #2", "a closed pull request is listed only where nothing covers the cell")
        self.assertEqual(cell("closed #1; (#3)"), "(#3)")
        self.assertEqual(cell("x; closed #1"), "✗; closed #1")
        for bad in ("–; #5", "✗; #5", "✗; (#5)", "x; mono@3c567a6", "#5; maybe"):
            with self.assertRaises(model_support.Unreadable, msg=bad):
                model_support.parse_cell(bad, repos)
        self.assertEqual(cell("✗; merged #5 into day0"), "✗; merged #5 into day0", "merged elsewhere, main may still refuse it")

    def test_what_a_cell_counts_as(self):
        for text, counted in (("#5", "supported"), ("mono@3c567a6", "supported"), ("#5; open #6", "supported"), ("(#5)", "reachable"),
                              ("(#5); draft #6", "reachable"), ("open #6", "pending"), ("draft #6 into miles", "pending"),
                              ("merged #6 into miles", "pending"), ("✗; open #6", "pending"), ("✗", "refused"), ("✗; closed #6", "refused"),
                              ("closed #6", "none"), ("", "none"), ("–", "na")):
            self.assertEqual(model_support.status(model_support.parse_cell(text, {"": "o/fw", "mono": "o/mono"})), counted, text)
        self.assertEqual(self.tiny().counts(), {"nvidia": {"supported": 2, "reachable": 1, "pending": 0, "refused": 1, "none": 0},
                                                "amd": {"supported": 1, "reachable": 0, "pending": 2, "refused": 1, "none": 2}},
                         "a cell that does not apply is not counted")

    def test_words_match_a_title_or_a_path_and_no_longer_word(self):
        def found(words, text):
            return bool(model_support.phrases(words).search(text))

        for words, yes, no in (
                (["kimi k3*"], ["[Feat] kimi-k3: Serve Kimi-K3.1", "kimi_k3: x", "test/amd/test_kimi_k31_pro_agentx.py", "KimiK3"],
                 ["Kimi-K2.5", "akimi-k3"]),
                (["glm5"], ["[Fix] Fix GLM5 mHC PP forward", "glm5_next: x"], ["GLM5.2 decode", "glm53", "glm52"]),
                (["qwen 3.8*"], ["Qwen3.8-Flash-Next", "support qwen 3.8 flash next", "[Qwen3.8] x"], ["Qwen3-8B", "Qwen3.5 MTP"]),
                (["minimax m3*"], ["MiniMax M3", "minimax_m31: x", "MiniMax-M3.1-Flash"], ["MiniMax-H3", "minimax: x"]),
                (["ep"], ["EP>1 32K prefill", "--ep-size 8", "MORI-EP experts"], ["deepep_v2", "one step", "epd"]),
                (["pd", "disaggregat*"], ["PD KV transfer", "[DSV4.1][PD][1/N]", "srt/disaggregation/x.py", "PD-prefill MTP"],
                 ["update", "pdf"]),
                (["sp", "layernorm sp"], ["--enable-layernorm-sp", "SP exit gather", "layers/layernorm_sp.py"], ["spec", "DSpark", "wasp"]),
                # A parallelism comes with its size: # takes the digits that follow, and no letter.
                (["pp#"], ["GLM-5.3-Flash: PP2 on MI355X", "--pp-size 4", "PP", "pp16 stages", "TP8/PP2"],
                 ["PPO", "pp2x", "apply", "PP2.5"]),
                (["ep#", "dp#"], ["EP8", "ep16", "DP8 attention"], ["epd", "EPD8", "dpo", "ep8a"])):
            for text in yes:
                self.assertTrue(found(words, text), "%s should match %r" % (words, text))
            for text in no:
                self.assertFalse(found(words, text), "%s should not match %r" % (words, text))
        self.assertIsNone(model_support.phrases([]))
        # The repository's own words find the pull requests its table cites, by their titles.
        store = model_support.load_store()
        for title, files, models in (
                ("[Fix] pd: Pair MiniMax sparse state by layer id under PP", (), ["minimax-m3.1"]),
                ("[Perf] diffusion/lora: Keep base weights only while merged", ("python/sglang/multimodal_gen/pipelines/minimax_h3_pipeline.py",), None),
                ("[Feat] [AMD] spec: Qwen3.8-27B EAGLE-4 with DFlash", (), None),
                ("[Feat] hicache: Support Qwen3.8-Flash-Next slot states", (), ["qwen3.8-flash"]),
                # MiniMax alone names the row, and so does a title that names it beside an older one; M1 and M2 do not,
                # in a title or in a file's name, which would be a lead for the row with every pull request of theirs.
                ("[Feat] [AMD] minimax-m2: PD on MI355X", (), None),
                ("[Feat] MiniMax-M2.5: PD with sparse state", ("python/sglang/srt/models/minimax_m2.py",), None),
                ("[Feat] pd: Pair sparse state by layer id", ("python/sglang/srt/models/minimax_m2.py",), None),
                ("[Feat] pd: Pair sparse state by layer id", ("python/sglang/srt/models/minimax_m3.py",), ["minimax-m3.1"]),
                ("[Feat] MiniMax-M2 and MiniMax-M3.1: PD with sparse state", (), ["minimax-m3.1"]),
                ("[Feat] minimax: PD for every MiniMax model", (), ["minimax-m3.1"])):
            hit = model_support.names(store, title, files)
            self.assertEqual(hit.get("models"), models, "a sibling of almost the same name is another model: %s" % title)
        for title, model, feature, platform in (
                ("[Feat] [AMD] muse-spark: PD KV transfer from pipeline-stage prefill to TP decode", "muse-spark-open", "pd", "amd"),
                ("[DSV4.1] Support PP x PD x DSpark", "deepseek-v4.1", "pp", "nvidia"),
                ("[Feat] [AMD] kimi-k3: Sequence-parallel prefill (--enable-layernorm-sp) on gfx950", "kimi-k3.1", "sp", "amd"),
                ("[Feat] hisparse: host KV tier for the QSA (Qwen4) sparse-attention backend", "qwen3.8-flash", "hisparse", "nvidia"),
                ("[AMD] [GLM-5.3-Flash Day 0] Enable speculative decoding (MTP) on ROCm", "glm-5.3-flash", "mtp", "amd"),
                ("GLM-5.3-Flash: PP2 on MI355X", "glm-5.3-flash", "pp", "amd"),
                ("MiniMax-M3: DP8 attention on MI355X", "minimax-m3.1", "dp", "amd"),
                ("[Feat] [AMD] kimi-k3: DCP4 decode on gfx950", "kimi-k3.1", "dcp", "amd"),
                ("[Feat] unified_cache: Support MiniMax-M3.1 in the direct external linker", "minimax-m3.1", "linker", "nvidia")):
            hit = model_support.names(store, title)
            self.assertTrue(model in hit["models"] and feature in hit["features"] and hit["platforms"] == [platform], "%s: %s" % (title, hit))

    def test_the_dashboard_in_a_report_reads_back_whole(self):
        dash, state = model_support.start(self.tiny())
        model_support.set_cell(dash, state, "Kimi-K3.1", "AMD", "PD", "#20", "it adds the PD path and its test", github=False)
        block = model_support.render(state, dash)
        marker = " pulls=2026-11-25T00:00:00Z cells=12 o/fw=%s o/mono=%s -->" % ("a" * 40, "b" * 40)
        self.assertTrue(block.startswith(model_support.OPEN + marker), "when it was read, the cells it holds, the commits it is as of")
        self.assertTrue(block.endswith(model_support.CLOSE))
        self.assertIn("| ↳ AMD | [#20](https://redirect.github.com/o/fw/pull/20) *new* | ✗<br>open [#21](https://redirect.github.com/o/fw/pull/21) |", block)
        self.assertIn("| **GLM-5.3-Flash** | ([#12](https://redirect.github.com/o/fw/pull/12))<br>open "
                      "[#14](https://redirect.github.com/o/fw/pull/14) into miles | ✗<br>closed [#13](https://redirect.github.com/o/fw/pull/13) |", block)
        self.assertIn("| ↳ AMD | [mono#3](https://redirect.github.com/o/mono/pull/3) |", block)
        got = model_support.read_report("# report\n\n%s\n\n## Notes\n" % block, self.tiny())
        self.assertEqual({k: model_support.cell_text(v) for k, v in got["cells"].items()},
                         {k: model_support.cell_text(v) for k, v in dash.cells.items()}, "every cell, the changed one without its mark")
        self.assertEqual(got["as_of"], {"pulls": "2026-11-25T00:00:00Z", "commits": {"o/fw": "a" * 40, "o/mono": "b" * 40}})
        self.assertEqual((len(got["seen"]), got["skipped"], got["leads"]), (12, [], {}))
        pasted = model_support.read_report(block.replace("\n", "\r\n"), self.tiny())
        self.assertEqual((pasted["cells"].keys(), pasted["as_of"]), (got["cells"].keys(), got["as_of"]),
                         "a report a human pasted into an issue comes back from GitHub with its lines ended \\r\\n")
        # The commit a marker gives is handed to git: only a commit's hash is taken, of a repository of the dashboard's.
        odd = block.replace("o/fw=%s o/mono=%s" % ("a" * 40, "b" * 40), "o/fw=--all o/mono=abcdef1 o/other=%s" % ("c" * 40))
        self.assertEqual(model_support.read_report(odd, self.tiny())["as_of"]["commits"], {"o/mono": "abcdef1"})
        self.assertEqual(model_support.start(self.tiny(), odd)[0].as_of["commits"], {"o/fw": "a" * 40, "o/mono": "abcdef1"},
                         "the repository's own, for the one the report does not give")
        # In a report to share it must be whole; the report before a definition grew is read for what it has.
        row = "| ↳ AMD | [mono#3](https://redirect.github.com/o/mono/pull/3) |\n"
        for what, text in (("no block", "a report"), ("a row gone", block.replace(row, "")),
                           ("a column of another name", block.replace("| Model | PD | SP |", "| Model | PD | Sequence |")),
                           ("a cell of words", block.replace("✗<br>closed", "no<br>closed")),
                           ("a row cut short", block.replace(row, "| ↳ AMD |\n| x | y | z |\n"))):
            with self.assertRaises(model_support.Unreadable, msg=what):
                model_support.read_report(text, self.tiny())
        with self.assertRaises(model_support.Unreadable, msg="a row cut short is unreadable, strict or not"):
            model_support.read_report(block.replace(row, "| ↳ AMD |\n"), self.tiny(), strict=False)

    def test_a_report_is_gone_on_from_only_when_it_is_whole_and_of_no_newer_table(self):
        """The next scan goes on from a report's tables, in any container and from any checkout. A report written with
        an older table is read for what it has. One that lost rows since it was written, or was written with a newer
        table than this checkout has, is not gone on from: a scan would share less than it found, and the cells that
        went missing would start from the repository's table again."""
        dash, state = model_support.start(self.tiny())
        block = model_support.render(state, dash)
        # Written before the definition grew: a table of one model and one group reads into the one of two.
        small = json.loads(json.dumps(self.TINY))
        small.update(models=small["models"][:1], groups=small["groups"][:1], features=small["features"][:2])
        small["cells"] = {"kimi": {p: {f: e for f, e in row.items() if f != "mono"} for p, row in small["cells"]["kimi"].items()}}
        d0, s0 = model_support.start(model_support.Dashboard(small))
        older = model_support.render(s0, d0)
        got = model_support.read_report(older, self.tiny(), strict=False)
        self.assertEqual((len(got["seen"]), got["skipped"], got["unknown"]), (4, [], []), "the rows and columns it has, all of them")
        with self.assertRaises(model_support.Unreadable, msg="a report to share is whole"):
            model_support.read_report(older, self.tiny())
        self.assertEqual(model_support.start(self.tiny(), older)[1]["base_from"], "the previous report")
        # It lost a row since it was written: the marker says how many cells its tables held.
        row = "| ↳ AMD | [mono#3](https://redirect.github.com/o/mono/pull/3) |\n"
        with self.assertRaisesRegex(model_support.Unreadable, "holds 11 of the 12 cells it was written with"):
            model_support.read_report(block.replace(row, ""), self.tiny(), strict=False)
        # One whose marker does not say how many: with a row gone it would read as a report written before the
        # table grew, and the row's cells would come from the repository's table.
        uncounted = block.replace(" cells=12 ", " ")
        self.assertNotEqual(uncounted, block)
        for strict, text in ((True, uncounted), (False, uncounted), (False, uncounted.replace(row, "")),
                             (True, block.replace(" cells=12 ", " cells=² ")), (False, block.replace(" cells=12 ", " cells=١٢ "))):
            with self.assertRaisesRegex(model_support.Unreadable, r"does not say how many cells it was written with \(cells=<n>"):
                model_support.read_report(text, self.tiny(), strict=strict)
        self.assertEqual(model_support.start(self.tiny(), block.replace(" cells=12 ", " cells=² "))[1]["base_from"], "the repository's table",
                         "a digit that is no number is no count: the report is passed over, and nothing stops")
        # A model's own row is gone: the row under it would pass for the model's before, and overwrite its cells.
        glm = "| **GLM-5.3-Flash** | ([#12](https://redirect.github.com/o/fw/pull/12))<br>open " \
              "[#14](https://redirect.github.com/o/fw/pull/14) into miles | ✗<br>closed [#13](https://redirect.github.com/o/fw/pull/13) |\n"
        self.assertIn(glm, block)
        for strict in (True, False):
            with self.assertRaisesRegex(model_support.Unreadable, "has the row of Kimi-K3.1 on AMD twice in one table"):
                model_support.read_report(block.replace(glm, ""), self.tiny(), strict=strict)
        # A column under another's name: its cells would read as that column's, and the column's own not at all.
        twice = block.replace("| Model | PD | SP |", "| Model | SP | SP |")
        for strict in (True, False):
            with self.assertRaisesRegex(model_support.Unreadable, "has the cell of Kimi-K3.1 / NVIDIA / SP twice"):
                model_support.read_report(twice, self.tiny(), strict=strict)
        for damaged in (block.replace(row, ""), block.replace(glm, ""), twice, uncounted.replace(row, "")):
            started, s = model_support.start(self.tiny(kimi_amd_pd="open #20"), [damaged, older])
            self.assertEqual(s["base_from"], "an earlier report", "a damaged report is passed over for the one before it")
            self.assertRegex(s["notes"][0], r"carries no dashboard that reads \(its model support dashboard (h|does not say)")
        # A column this table never had: a newer table wrote the report, and this checkout must not go on from it.
        newer = block.replace("| Model | PD | SP |", "| Model | PD | Sequence |")
        got = model_support.read_report(newer, self.tiny(), strict=False)
        self.assertEqual((len(got["seen"]), got["skipped"], got["unknown"]), (8, [], ["column Sequence"]))
        with self.assertRaisesRegex(model_support.Outdated,
                                    r"does not define \(column Sequence\): a newer table wrote it.*Update the InferPilot"):
            model_support.start(self.tiny(), newer)
        with self.assertRaises(model_support.Outdated, msg="nor from the report before it, which would lose what the newer one has"):
            model_support.start(self.tiny(), [newer, older])
        row_of_another = block.replace("| **GLM-5.3-Flash** |", "| **GLM-6** |")
        self.assertEqual(model_support.read_report(row_of_another, self.tiny(), strict=False)["unknown"], ["row GLM-6"],
                         "once, though it is in each table; the rows under it go with it")
        # A pull request of a repository this table does not have: a newer table's too, and no damage to pass over
        # for the report before, which would lose what the newer one decided.
        cited = "| ↳ AMD | [mono#3](https://redirect.github.com/o/mono/pull/3) |\n"
        of_another = block.replace(cited, "| ↳ AMD | [mono#3](https://redirect.github.com/o/mono/pull/3)<br>open [kernels#7](u) |\n")
        self.assertNotEqual(of_another, block)
        got = model_support.read_report(of_another, self.tiny(), strict=False)
        self.assertEqual((got["unknown"], model_support.cell_text(got["cells"][("kimi", "amd", "mono")])), (["repository kernels"], "mono#3"))
        with self.assertRaisesRegex(model_support.Unreadable, "the dashboard has no repository 'kernels'", msg="a report to share is this table's"):
            model_support.read_report(of_another, self.tiny())
        for reports in (of_another, [of_another, older]):
            with self.assertRaisesRegex(model_support.Outdated, r"does not define \(repository kernels\): a newer table wrote it"):
                model_support.start(self.tiny(), reports)
        # A table that has none of this one's rows or columns any more: a newer table's all the same, whole for all
        # this checkout can tell, and no damaged report to pass over for an older one or for the repository's table.
        renamed = block
        for name, to in (("Kimi-K3.1", "Kimi-K9"), ("GLM-5.3-Flash", "GLM-9"), ("| Model | PD | SP |", "| Model | PD2 | SP2 |"),
                         ("| Model | AMD monokernel |", "| Model | Monokernel 2 |")):
            self.assertIn(name, renamed)
            renamed = renamed.replace(name, to)
        got = model_support.read_report(renamed, self.tiny(), strict=False)
        self.assertEqual((len(got["seen"]), got["unknown"]),
                         (0, ["column PD2", "column SP2", "row Kimi-K9", "row GLM-9", "column Monokernel 2"]))
        for reports in (renamed, [renamed, older], [older, renamed]):
            with self.assertRaisesRegex(model_support.Outdated, r"does not define \(column PD2, .*\): a newer table wrote it"):
                model_support.start(self.tiny(), reports)
        with self.assertRaisesRegex(model_support.Unreadable, "has a column the dashboard does not: PD2"):
            model_support.read_report(renamed, self.tiny())
        # One the table had and retired, by its name: the report is read without it, and says so.
        retired = json.loads(json.dumps(self.TINY))
        retired["retired"] = ["Sequence", "glm-6", "kernels"]
        store = model_support.Dashboard(retired)
        got = model_support.read_report(newer, store, strict=False)
        self.assertEqual((got["skipped"], got["unknown"]), (["column Sequence"], []))
        got = model_support.read_report(of_another, store, strict=False)
        self.assertEqual((got["skipped"], got["unknown"], model_support.cell_text(got["cells"][("kimi", "amd", "mono")])),
                         (["repository kernels"], [], "mono#3"), "a cell is read without the pull requests of a retired repository")
        started, s = model_support.start(store, newer)
        self.assertEqual((s["base_from"], s["notes"]),
                         ("the previous report", ["The previous report's dashboard has what the table has retired since, left out here: "
                                                  "column Sequence."]))
        self.assertEqual(model_support.start(store, row_of_another)[1]["base_from"], "the previous report")
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("store.json", json.dumps(self.TINY)), ("newer.md", newer)):
                Path(d, name).write_text(text, encoding="utf-8")
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                rc = model_support.main(["refresh", "--store", str(Path(d, "store.json")), "--no-github", "--out", str(Path(d, "s.json")),
                                         "--previous", str(Path(d, "newer.md"))])
            self.assertEqual((rc, out.getvalue(), Path(d, "s.json").exists()), (1, "", False), "no dashboard is made of it")
            self.assertIn("Update the InferPilot checkout, then scan again.", err.getvalue())

    def test_a_scan_starts_from_the_previous_reports_dashboard_or_the_repositorys(self):
        store = self.tiny()
        dash, state = model_support.start(store)
        self.assertEqual((state["base_from"], dash.as_of["pulls"], state["notes"]), ("the repository's table", "2026-11-25T00:00:00Z", []))
        # The previous report's: its cells, and the time and commits it was read at.
        earlier, s = model_support.start(self.tiny(kimi_amd_pd="open #20", glm_amd_pd="draft #30"))
        earlier.as_of = {"pulls": "2026-11-29T06:00:00Z", "commits": {"o/fw": "c" * 40}}
        report = "# InferPilot daily report 2026-11-29\n\n" + model_support.render(s, earlier)
        dash, state = model_support.start(store, report)
        self.assertEqual((state["base_from"], self.text(dash, "kimi_amd_pd"), self.text(dash, "glm_amd_pd")),
                         ("the previous report", "open #20", "draft #30"))
        self.assertEqual(dash.as_of, {"pulls": "2026-11-29T06:00:00Z", "commits": {"o/fw": "c" * 40, "o/mono": "b" * 40},
                                      "commits_at": "2026-11-29T06:00:00Z"},
                         "a repository the report does not name keeps the commit the store has; the commits were read when "
                         "the pull requests were, where the report does not say otherwise")
        self.assertEqual(state["base"]["glm"]["amd"]["pd"], ["draft #30"], "what changes is counted against where the scan started")
        # The report says against what its changes are counted: a scan whose previous report had no dashboard counts
        # against the repository's table, and its Summary must not say "since the previous report".
        for previous, since, legend in ((report, "the previous report", "*new*: changed since the previous report."),
                                        ("# a report from before the dashboard\n", "the repository's table of 2026-11-25",
                                         "*new*: changed since the repository's table.")):
            dash, state = model_support.start(store, previous)
            self.assertEqual((model_support.against(state), model_support.summary(state, dash)["since"]), (since, since))
            self.assertIn(legend, model_support.render(state, dash))
        # A report older than the repository's table, one without a dashboard, and one whose dashboard does not read.
        old = report.replace("pulls=2026-11-29T06:00:00Z", "pulls=2026-11-20T06:00:00Z")
        for previous, notes in ((old, 0), ("# a report from before the dashboard\n", 0), (report.replace("draft [#30]", "soon [#30]"), 1)):
            dash, state = model_support.start(store, previous)
            self.assertEqual((state["base_from"], self.text(dash, "kimi_amd_pd"), len(state["notes"])),
                             ("the repository's table", "draft #20", notes), previous[:60])
        self.assertIn("could not be read", state["notes"][0])
        # A row the report was written without is the store's.
        grown = json.loads(json.dumps(self.TINY))
        grown["models"].append({"id": "muse", "name": "Muse Spark Open", "aliases": ["muse spark*"]})
        grown["cells"]["muse"] = {"amd": {"pd": ["draft #40"]}}
        dash, state = model_support.start(model_support.Dashboard(grown), report)
        self.assertEqual((state["base_from"], self.text(dash, "muse_amd_pd"), self.text(dash, "kimi_amd_pd")),
                         ("the previous report", "draft #40", "open #20"))

    def test_a_pull_request_takes_the_state_github_has(self):
        dash, state = model_support.start(self.tiny(glm_amd_pd="draft #20", glm_amd_mono="draft mono#4"))
        read = model_support.refresh_pulls(dash, state, self.github({
            20: self.pull(20, "open", title="[Feat] [AMD] kimi-k3: PD on MI355X"),  # was a draft: ready for review
            21: self.pull(21, "merged", at="2026-11-28"),                           # open beside ✗: merged on main
            14: self.pull(14, "merged", base="miles"),                              # merged into its side branch
            13: self.pull(13, "draft"),                                             # closed: reopened as a draft
            4: self.pull(4, "closed", at="2026-11-27")}))
        self.assertTrue(read)
        for key, cell in (("kimi_amd_pd", "open #20"), ("kimi_amd_sp", "#21"), ("glm_nvidia_pd", "(#12); merged #14 into miles"),
                          ("glm_nvidia_sp", "✗; draft #13"), ("glm_amd_pd", "open #20"), ("glm_amd_mono", "closed mono#4"),
                          ("kimi_nvidia_pd", "#10")):
            self.assertEqual(self.text(dash, key), cell, key)
        log = {(e["model"], e["platform"], e["feature"]): e for e in state["log"]}
        self.assertEqual(log[("kimi", "amd", "pd")]["why"], "ready for review")
        self.assertEqual((log[("kimi", "amd", "sp")]["why"], log[("kimi", "amd", "sp")]["confirm"]), ("merged 2026-11-28", True),
                         "the cell lost its ✗ on the pull request's word: a reader confirms it on main")
        self.assertEqual((log[("glm", "nvidia", "pd")]["why"], log[("glm", "nvidia", "pd")]["confirm"]), ("merged into miles 2026-11-29", False))
        self.assertEqual(log[("glm", "nvidia", "sp")]["why"], "reopened as a draft")
        self.assertEqual(log[("glm", "amd", "mono")]["why"], "closed without merging 2026-11-27")
        self.assertEqual(len(state["log"]), 6, "a pull request two cells cite moves both, and one that did not move is not recorded")
        self.assertEqual(state["pulls"]["o/fw#20"]["title"], "[Feat] [AMD] kimi-k3: PD on MI355X")
        # The report names each with its title and what became of it, and says what nobody confirmed.
        block = model_support.render(state, dash)
        self.assertIn("**Progress since 2026-11-25 00:00 UTC (the repository's table):** 6 cells changed.", block)
        self.assertIn("| NVIDIA | 2 | 1 | 1 (+1) | 0 (-1) | 0 |\n| AMD | 2 (+1) | 0 | 2 (-2) | 1 | 1 (+1) |", block)
        # Was and Now link each pull request like the tables do: a bare #n in an issue of InferPilot's repository is
        # that repository's own #n to GitHub, which links it there and adds a mention to it.
        link = lambda n: "[#%d](https://redirect.github.com/o/fw/pull/%d)" % (n, n)  # noqa: E731
        self.assertIn("| PD | Kimi-K3.1 | AMD | draft %s | open %s | %s [Feat] [AMD] kimi-k3: PD on MI355X: ready for review |"
                      % (link(20), link(20), link(20)), block)
        self.assertIn("| SP | Kimi-K3.1 | AMD | ✗; open %s | %s | %s pull request 21: merged 2026-11-28; not confirmed on main |"
                      % (link(21), link(21), link(21)), block)
        self.assertNotRegex(model_support.BLOCK.search(block).group("body"), r"(?<![\w`/\[])#\d", "no bare #n in the whole section")
        got = model_support.set_cell(dash, state, "kimi", "amd", "sp", "#21", "test/amd/test_kimi_sp.py runs it on MI355X", github=False)
        self.assertEqual((got["was"], got["cell"], got["changed"]), ("✗; open #21", "#21", True),
                         "the cell had moved with its pull request, and the reader left it so: what is printed is the cell as the "
                         "report gives it, against where the scan started, and not that this command changed nothing")
        self.assertIn("pull request 21: merged 2026-11-28; test/amd/test_kimi_sp.py runs it on MI355X |", model_support.render(state, dash))

    def test_a_cell_takes_the_states_of_all_its_pull_requests_at_once(self):
        """A closed pull request leaves a cell beside one that is open or merged. Given the states one pull request
        after the other, a cell of two closed ones would lose the second when the first reopened, before the
        second, which merged, was looked at: the cell would stay in a pull request though main has it."""
        dash, state = model_support.start(self.tiny(glm_amd_pd="closed #30; closed #31", glm_amd_sp="✗; closed #32; closed #33",
                                                    kimi_nvidia_mono="open mono#34; draft mono#35"))
        read = model_support.refresh_pulls(dash, state, self.github({
            20: self.pull(20, "draft"), 21: self.pull(21, "merged", base="miles", at="2026-11-25"), 14: self.pull(14, base="miles"),
            13: self.pull(13, "closed"), 30: self.pull(30, "open"), 31: self.pull(31, "merged", at="2026-11-28"),
            32: self.pull(32, "merged", at="2026-11-27"), 33: self.pull(33, "open"), 34: self.pull(34, "closed", at="2026-11-26"),
            35: self.pull(35, "open"), 3: self.pull(3, "merged")}))
        self.assertTrue(read)
        self.assertEqual((self.text(dash, "glm_amd_pd"), model_support.status(dash.cell(("glm", "amd", "pd")))), ("open #30; #31", "supported"))
        self.assertEqual(self.text(dash, "glm_amd_sp"), "#32; open #33", "merged on main: the ✗ goes")
        self.assertEqual(self.text(dash, "kimi_nvidia_mono"), "open mono#35", "the one that closed leaves, beside one that is open")
        self.assertEqual(self.text(dash, "kimi_amd_sp"), "✗; merged #21 into miles", "merged into another branch: main refuses it as before")
        moved = [(e["model"], e["feature"], e["ref"], e["why"], e["confirm"], e["was"], e["now"]) for e in state["log"]]
        self.assertEqual(moved, [("kimi", "mono", "mono#34", "closed without merging 2026-11-26", False, "open mono#34; draft mono#35", "open mono#35"),
                                 ("kimi", "mono", "mono#35", "ready for review", False, "open mono#34; draft mono#35", "open mono#35"),
                                 ("kimi", "sp", "#21", "merged into miles 2026-11-25", False, "✗; open #21", "✗; merged #21 into miles"),
                                 ("glm", "pd", "#30", "reopened", False, "closed #30; closed #31", "open #30; #31"),
                                 ("glm", "pd", "#31", "merged 2026-11-28", True, "closed #30; closed #31", "open #30; #31"),
                                 ("glm", "sp", "#32", "merged 2026-11-27", True, "✗; closed #32; closed #33", "#32; open #33"),
                                 ("glm", "sp", "#33", "reopened", False, "✗; closed #32; closed #33", "#32; open #33")],
                         "each pull request that moved is recorded, with the cell as it was and as it is")
        block = model_support.render(state, dash)
        self.assertIn("pull request 30: reopened; ", block)
        self.assertIn("pull request 31: merged 2026-11-28; not confirmed on main |", block)
        self.assertIn("pull request 35: ready for review; [mono#34](https://redirect.github.com/o/mono/pull/34) pull request 34: closed without "
                      "merging 2026-11-26 |", block, "the one that left the cell is named with what became of it")
        # What a cell has on main stays there. The pull request merged into a side branch that reached main, which
        # a scan found and a reader confirmed; another cell still cites it as open, so it is read again, and GitHub
        # gives the side branch as its base for good.
        dash, state = model_support.start(self.tiny(glm_amd_pd="#47", glm_nvidia_sp="✗; open #47", kimi_nvidia_sp="(#47)"))
        model_support.refresh_pulls(dash, state, self.github({
            20: self.pull(20, "draft"), 21: self.pull(21), 14: self.pull(14, base="miles"), 13: self.pull(13, "closed"),
            47: self.pull(47, "merged", base="miles")}))
        self.assertEqual([self.text(dash, key) for key in ("glm_amd_pd", "kimi_nvidia_sp", "glm_nvidia_sp")],
                         ["#47", "(#47)", "✗; merged #47 into miles"], "the cell that had it as open takes GitHub's word; the others keep theirs")
        self.assertEqual([(e["model"], e["platform"], e["feature"]) for e in state["log"]], [("glm", "nvidia", "sp")])
        # GitHub stops answering half way: what was read is given to the cells all the same.
        dash, state = model_support.start(self.tiny(glm_amd_pd="closed #30; closed #31"))
        down = model_support.urllib.error.URLError("down")
        read = model_support.refresh_pulls(dash, state, self.github({13: self.pull(13, "closed"), 14: self.pull(14, base="miles"),
                                                                     20: self.pull(20, "open"), 21: down}))
        self.assertEqual((read, self.text(dash, "kimi_amd_pd"), self.text(dash, "kimi_amd_sp")), (False, "open #20", "✗; open #21"))

    def test_where_github_cannot_be_read_the_cells_keep_their_states_and_the_dashboard_says_so(self):
        down = model_support.urllib.error.URLError("timed out")
        dash, state = model_support.start(self.tiny())
        self.assertFalse(model_support.refresh_pulls(dash, state, self.github({13: self.pull(13, "closed"), 14: down, 20: self.pull(20)})))
        self.assertEqual((self.text(dash, "kimi_amd_pd"), state["log"]), ("draft #20", []), "the pull requests after the failure are not read")
        self.assertIn("for 3 of the 4 pull requests the dashboard cites as not merged", state["notes"][0])
        # A pull request the table cites that GitHub says is not there: the others are read on, and its cell keeps
        # what the table has, which nobody has read. The dashboard is not whole with it, and says which one it is.
        dash, state = model_support.start(self.tiny())
        there = {20: self.pull(20), 21: self.pull(21), 14: self.pull(14, base="miles")}
        self.assertFalse(model_support.refresh_pulls(dash, state, self.github(there)))
        self.assertEqual((self.text(dash, "kimi_amd_pd"), self.text(dash, "glm_nvidia_sp")), ("open #20", "✗; closed #13"))
        self.assertEqual(state["notes"], ["`o/fw#13` is not on GitHub (HTTP 404): its cells keep it as the table has it, which nobody has "
                                          "read. Correct the table where it cites it (knowledge/model_support.json)."],
                         "a pull request that is not there does not stop the others, and is not passed over")
        # The time the dashboard was read moves on only when everything was read.
        listing = lambda url, retries=0: []  # noqa: E731
        for given, read in (({**there, 13: self.pull(13, "closed")}, True), (there, False), ({}, False)):
            with mock.patch.object(model_support, "get_pull", self.github(given)), mock.patch.object(model_support.gh, "request", listing), \
                    mock.patch.object(model_support, "now", lambda: "2026-11-30T07:00:00Z"):
                dash, state = model_support.refresh(self.tiny())
            self.assertEqual(dash.as_of["pulls"], "2026-11-30T07:00:00Z" if read else "2026-11-25T00:00:00Z", sorted(given))
        asked = []
        with mock.patch.object(model_support, "get_pull", self.github({13: down})), \
                mock.patch.object(model_support.gh, "request", lambda url, retries=0: asked.append(url) or []):
            dash, state = model_support.refresh(self.tiny())
        self.assertEqual((dash.as_of["pulls"], asked), ("2026-11-25T00:00:00Z", []),
                         "GitHub does not answer: nothing more is asked of it, where each request would wait in turn")
        self.assertIn("Nor were the pull requests opened since then looked at", state["notes"][1])
        dash, state = model_support.refresh(self.tiny(), github=False)
        self.assertEqual((dash.as_of["pulls"], state["leads"]), ("2026-11-25T00:00:00Z", []))
        self.assertIn("GitHub was not read", model_support.render(state, dash), "the report says what it could not see")
        # An answer that is no pull request, and no list of them, is no answer.
        with mock.patch.object(model_support.gh, "request", lambda url, retries=0: {"message": "API rate limit exceeded"}):
            with self.assertRaises(ValueError):
                model_support.get_pull("o/fw", 20)
            dash, state = model_support.refresh(self.tiny())
        self.assertEqual((dash.as_of["pulls"], state["log"], len(state["notes"])), ("2026-11-25T00:00:00Z", [], 2))

    def test_a_lead_is_a_title_that_names_a_model_and_a_feature_of_a_cell_not_supported_yet(self):
        dash = self.tiny()
        commit = lambda subject, *files: {"sha": "f" * 40, "date": "2026-11-28", "subject": subject, "files": list(files)}  # noqa: E731
        cells = lambda leads: [("%s %s" % (l["kind"], l["ref"]), ["_".join((c["model"], c["platform"], c["feature"])) for c in l["cells"]])  # noqa: E731
                               for l in leads]
        for c, want in (
                (commit("[Feat] [AMD] glm5_next: PD KV transfer on MI355X (#50)"), [("merged #50", ["glm_amd_pd"])]),
                (commit("[Feat] glm-5.3: PD index mapping (#51)"), [("merged #51", ["glm_nvidia_pd"])]),
                (commit("[Feat] glm-5.3: PD index mapping (#51)", "test/registered/amd/test_glm_pd.py"),
                 [("merged #51", ["glm_nvidia_pd", "glm_amd_pd"])]),
                (commit("[Feat] kimi-k3: PD under decode CP (#52)"), []),                    # that cell is supported
                (commit("[Feat] sp: add the GLM architectures (#53)", "python/srt/models/glm5_next.py"), [("merged #53", ["glm_nvidia_sp"])]),
                (commit("[Fix] scheduler: a race (#54)", "python/srt/models/glm5_next.py", "python/srt/disaggregation/x.py"), []),
                (commit("[Feat] [NPU] glm-5.3: PD on Ascend (#55)"), []),                    # a platform without a row
                (commit("[Feat] [AMD] glm-5.3: sequence parallel prefill"), [("merged @ffffffffff", ["glm_amd_sp"])]),
                # The AMD cell cites #21 as open: its commit on main is news for that cell, where GitHub did not
                # say so first. A cell that cites it as merged on main is supported, and no lead.
                (commit("[Feat] kimi-k3: SP (#21)", "test/registered/amd/x.py"), [("merged #21", ["kimi_amd_sp"])]),
                (commit("[Feat] kimi-k3: SP (#11)"), []),
                (commit("[Refactor] sp: tidy the architecture list (#56)", "python/srt/layernorm_sp.py"),
                 [("check check:sp", ["kimi_amd_sp", "glm_nvidia_sp", "glm_amd_sp"])]),
                (commit("[Refactor] arg_groups: tidy (#57)", "python/srt/layernorm_sp.py"), []),  # its subject does not name the feature
                (commit("[Feat] [NPU] sp: an Ascend path (#58)", "python/srt/layernorm_sp.py"), []),
                # A model that only a file's name suggests makes the commit no less about the check: the cells every
                # platform refuses are listed, beside the first platform's cell, which is all the files name.
                (commit("[Fix] sp: relax the list (#59)", "python/srt/layernorm_sp.py", "python/srt/models/glm5_next.py"),
                 [("merged #59", ["glm_nvidia_sp"]), ("check check:sp", ["kimi_amd_sp", "glm_nvidia_sp", "glm_amd_sp"])]),
                # One whose subject names a model is about that model's cells, and a check is every platform's: the
                # model's refused cells are listed beside the first platform's, which is all its title names.
                (commit("[Fix] glm-5.3: the SP list (#60)", "python/srt/layernorm_sp.py"),
                 [("merged #60", ["glm_nvidia_sp"]), ("check check:sp", ["glm_nvidia_sp", "glm_amd_sp"])]),
                # Also where the first platform's cell is supported, and the commit is no lead for it at all.
                (commit("[Fix] kimi-k3: SP validation (#61)", "python/srt/layernorm_sp.py"), [("check check:sp", ["kimi_amd_sp"])]),
                (commit("[Fix] kimi-k3: PD validation (#62)", "python/srt/layernorm_sp.py"), [])):  # another feature's check
            self.assertEqual(cells(model_support.commit_leads(dash, [c])), want, c["subject"])
        # Pull requests opened since the dashboard was read, as the repository's issues list them.
        since = "2026-11-25T00:00:00Z"
        pages = {"o/fw": [{"number": 62, "title": "[Feat] [AMD] glm-5.3-flash: PD on MI355X", "draft": True, "created_at": "2026-11-28T01:00:00Z",
                           "pull_request": {}},
                          # Opened and merged since, into a side branch: no commit of main has it. And one closed since.
                          {"number": 63, "title": "[Feat] [AMD] glm-5.3: SP on MI355X", "state": "closed",
                           "created_at": "2026-11-27T05:00:00Z", "pull_request": {"merged_at": "2026-11-29T00:00:00Z"}},
                          {"number": 64, "title": "[Feat] [AMD] glm-5.3: PD, another way", "state": "closed",
                           "created_at": "2026-11-27T03:00:00Z", "pull_request": {"merged_at": None}},
                          {"number": 61, "title": "[Bug] glm-5.3 PD crashes", "created_at": "2026-11-27T01:00:00Z"},  # an issue
                          {"number": 60, "title": "[Feat] kimi-k3: PD x DCP", "created_at": "2026-11-26T01:00:00Z", "pull_request": {}},
                          {"number": 59, "title": "[Feat] [AMD] glm-5.3: PD", "created_at": "2026-11-24T01:00:00Z", "pull_request": {}}],
                 "o/mono": [{"number": 9, "title": "[Feat] [MI355X] glm-5.3-flash: decode monokernels", "created_at": "2026-11-29T01:00:00Z",
                             "pull_request": {}}]}
        seen = []

        def listing(url, retries=0):
            seen.append(url)
            return pages[re.search(r"/repos/(o/\w+)/issues\?", url).group(1)] if "page=1" in url else []

        state = {"pulls": {}, "notes": []}
        given = {62: self.pull(62, "draft", base="miles", title="t62"), 63: self.pull(63, "merged", base="miles", title="t63")}
        leads, read = model_support.opened_leads(dash, state, listing, self.github(given))
        # GitHub listed mono#9 and then did not give it: the lead stands, as the listing has it, and the reading is
        # not whole, which the dashboard says with the pull request's name. The time it was read at stays.
        self.assertEqual((read, len(state["notes"])), (False, 1))
        self.assertIn("GitHub could not be read (HTTP Error 404: Not Found) for `o/mono#9`, opened since 2026-11-25 00:00 UTC, and the "
                      "pull requests after it were not asked for", state["notes"][0])
        whole = {"pulls": {}, "notes": []}
        self.assertEqual((model_support.opened_leads(dash, whole, listing, self.github({**given, 9: self.pull(9, "open", title="t9")}))[1],
                          whole["notes"], whole["pulls"]["o/mono#9"].get("partial")), (True, [], None), "each of them given: read whole")
        del seen[2:]
        self.assertEqual([(l["kind"], l["as"], [c["feature"] for c in l["cells"]]) for l in leads],
                         [("opened", "draft #62 into miles", ["pd"]), ("opened", "merged #63 into miles", ["sp"]),
                          ("opened", "open mono#9", ["mono"])],
                         "its base is read from the pull request, and one merged since into a side branch is a lead as well; an "
                         "issue, a supported cell, one closed since and one opened before are no leads")
        self.assertEqual(len(seen), 2, "the listing stops at the first page that reaches the time: %s" % seen)
        self.assertIn("state=all&sort=created&direction=desc", seen[0], "open ones alone would miss what merged since")
        self.assertEqual((state["pulls"]["o/fw#62"].get("partial"), state["pulls"]["o/mono#9"].get("partial")), (None, True),
                         "a pull request GitHub listed and then did not give is kept as the listing has it, and marked: its "
                         "base is not known")
        self.assertEqual(model_support.opened_since("o/fw", since, listing)[1], True)
        # Where GitHub gives none of the pull requests themselves, each lead is as the listing has it: merged or
        # not, a draft or not, and its base unknown.
        alone, asked = {"pulls": {}, "notes": []}, []
        timeout = model_support.urllib.error.URLError("timed out")

        def none(repo, number):
            asked.append(number)
            raise timeout

        got, read = model_support.opened_leads(dash, alone, listing, none)
        self.assertEqual([l["as"] for l in got], ["draft #62", "#63", "open mono#9"])
        self.assertEqual({k: v.get("partial") for k, v in alone["pulls"].items()}, {"o/fw#62": True, "o/fw#63": True, "o/mono#9": True})
        self.assertEqual((read, asked, len(alone["notes"])), (False, [62], 1), "the first one it did not give is named, and no other is asked for")
        self.assertIn("for `o/fw#62`, opened since", alone["notes"][0])
        # (and a refresh whose pull requests were not all given keeps the time it was read at: it is not whole)
        with mock.patch.object(model_support, "get_pull", self.github({})), mock.patch.object(model_support.gh, "request", listing), \
                mock.patch.object(model_support, "now", lambda: "2026-11-30T07:00:00Z"):
            ungiven, said = model_support.refresh(self.tiny())
        self.assertEqual((ungiven.as_of["pulls"], ungiven.as_of["at"]), (since, "2026-11-30T07:00:00Z"))
        # More pages than it reads: the older pull requests were not listed, so the time the dashboard was read at
        # stays where it is, and the next scan lists them again.
        endless = lambda url, retries=0: [pages["o/fw"][0]] * 100  # noqa: E731
        with mock.patch.object(model_support, "MAX_PAGES", 2):
            self.assertEqual(model_support.opened_since("o/fw", since, endless)[1], False)
            cut = {"pulls": {}, "notes": []}
            self.assertEqual(model_support.opened_leads(dash, cut, endless, self.github({}))[1], False)
            self.assertIn("o/fw lists more than 200 issues and pull requests opened since 2026-11-25 00:00 UTC", cut["notes"][0])
            with mock.patch.object(model_support, "get_pull", self.github({})), mock.patch.object(model_support.gh, "request", endless), \
                    mock.patch.object(model_support, "now", lambda: "2026-11-30T07:00:00Z"):
                unread, _ = model_support.refresh(self.tiny())
        self.assertEqual(unread.as_of["pulls"], since, "a time that passed them by would leave them out of every later scan")
        down = lambda url, retries=0: (_ for _ in ()).throw(model_support.urllib.error.URLError("down"))  # noqa: E731
        state = {"pulls": {}, "notes": []}
        self.assertEqual(model_support.opened_leads(dash, state, down)[1], False)
        self.assertIn("none of them was looked at", state["notes"][0])

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_the_commits_merged_since_come_from_the_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "a",
                   "GIT_COMMITTER_EMAIL": "a@example.com", "GIT_COMMITTER_DATE": "2026-11-28T23:30:00-08:00"}
            run = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, text=True, env=env).stdout.strip()  # noqa: E731
            run("init", "-q", "-b", "main")
            for n, (name, subject) in enumerate((("a.py", "first"), ("python/srt/layernorm_sp.py", "[Feat] sp: a list (#7)"),
                                                 ("test/amd/b.py", "[Feat] [AMD] glm-5.3: PD (#8)"))):
                path = Path(d, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(str(n))
                run("add", "-A")
                run("commit", "-q", "-m", subject)
            first, head = run("rev-list", "--max-parents=0", "HEAD"), run("rev-parse", "HEAD")
            got = model_support.commits_since(d, first, "2026-11-01T00:00:00Z")
            self.assertEqual([(c["subject"], c["files"], c["date"]) for c in got],
                             [("[Feat] [AMD] glm-5.3: PD (#8)", ["test/amd/b.py"], "2026-11-29"),
                              ("[Feat] sp: a list (#7)", ["python/srt/layernorm_sp.py"], "2026-11-29")], "newest first, its day in UTC")
            self.assertEqual(len(model_support.commits_since(d, "0" * 40, "2026-11-01T00:00:00Z")), 3,
                             "a commit the checkout does not have: the commits since the time instead")
            self.assertIsNone(model_support.commits_since(str(Path(d, "nowhere")), first, "2026-11-01T00:00:00Z"))
            with mock.patch.object(model_support, "get_pull", self.github({})), \
                    mock.patch.object(model_support.gh, "request", lambda url, retries=0: []):
                store = self.tiny()
                store.as_of["commits"]["o/fw"] = first
                dash, state = model_support.refresh(store, repo_dir=d)
            self.assertEqual(dash.as_of["commits"]["o/fw"], head, "the dashboard is as of the checkout's head")
            self.assertEqual([(l["kind"], l["ref"]) for l in state["leads"]], [("merged", "#8"), ("check", "check:sp")])
            self.assertIn("  L2   check: the startup checks of SP  changed since the dashboard was last read\n"
                          "         commit %s [Feat] sp: a list (#7): python/srt/layernorm_sp.py\n" % run("rev-parse", "HEAD~1")[:10],
                          model_support.worklist(dash, state), "a reader is given the commit to read, as the checkout names it")
            dash, state = model_support.refresh(self.tiny(), repo_dir=str(Path(d, "nowhere")), github=False)
            self.assertEqual(dash.as_of["commits"]["o/fw"], "a" * 40)
            self.assertIn("checkout could not be read", state["notes"][0])
            # A checkout that does not go back to the commit the dashboard was read up to is read since the time
            # instead, by the commits' dates, and that is not every commit merged since: one made before the time
            # and merged after it is dated before it, and a shallow checkout goes back to no time. The dashboard
            # says what was not looked at, and stays as of that commit; one that goes back to it says nothing.
            with tempfile.TemporaryDirectory() as shallow, tempfile.TemporaryDirectory() as behind:
                subprocess.run(["git", "clone", "-q", "--depth", "1", "file://" + d, shallow], check=True, capture_output=True)
                subprocess.run(["git", "clone", "-q", "file://" + d, behind], check=True, capture_output=True)
                subprocess.run(["git", "-C", behind, "checkout", "-q", "--detach", "HEAD~1"], check=True, capture_output=True)
                cut = "is shallow and lacks the commit the dashboard was read up to (%s)"
                apart = "What the framework's checkout is at does not go back to the commit the dashboard was read up to (%s)"
                for checkout, upto, said, leads in ((shallow, first, cut, ["#8"]), (d, first, "", ["#8", "check:sp"]),
                                                    (d, "0" * 40, apart, ["#8", "check:sp"]),  # a commit it never had: main was rewritten
                                                    (behind, head, apart, ["check:sp"])):      # it is behind the commit
                    store = self.tiny()
                    store.as_of["commits"]["o/fw"] = upto
                    dash, state = model_support.refresh(store, repo_dir=checkout, github=False)
                    lacks = [n for n in state["notes"] if "the commit the dashboard was read up to" in n]
                    self.assertEqual([said % upto[:10] in n for n in lacks], [True] if said else [], (checkout, upto, lacks))
                    # It stays as of the commit it was read up to, and of its time: a scan whose checkout goes back to it reads them all.
                    self.assertEqual((dash.as_of["commits"]["o/fw"], dash.as_of["commits_at"] == store.as_of["pulls"]),
                                     (upto if said else head, bool(said)), (checkout, upto))
                    self.assertEqual([l["ref"] for l in state["leads"]], leads, "what the checkout has is looked at all the same")

    def test_a_reader_decides_a_lead_and_one_left_undecided_goes_to_the_next_scan(self):
        dash, state = model_support.start(self.tiny())
        commit = lambda subject, *files: {"sha": "f" * 40, "date": "2026-11-28", "subject": subject, "files": list(files)}  # noqa: E731
        with mock.patch.object(model_support, "commits_since", lambda *a: [
                commit("[Feat] [AMD] glm-5.3: PD on MI355X (#50)"), commit("[Feat] [AMD] glm-5.3: PD follow-up (#51)"),
                commit("[Refactor] sp: tidy the architecture list (#56)", "python/srt/layernorm_sp.py")]), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(dash, state, repo_dir="/a/checkout", github=False)
        self.assertEqual([(l["id"], l["ref"]) for l in state["leads"]], [("L1", "#50"), ("L2", "#51"), ("L3", "check:sp")],
                         "the rows after the first come first")
        # What refresh prints is all a reader has of a lead: a changed check comes with each commit that changed it,
        # its subject whole, and the file, so that nothing is left to search for.
        self.assertIn("  L3   check: the startup checks of SP  changed since the dashboard was last read\n"
                      "         commit ffffffffff [Refactor] sp: tidy the architecture list (#56): python/srt/layernorm_sp.py\n"
                      "         SP · Kimi-K3.1 · AMD (now: ✗; open #21)\n", model_support.worklist(dash, state))
        long_title = "[Feat] [AMD] glm-5.3: PD on MI355X " + "with a long title " * 10 + "(#59)"
        many = model_support.commit_leads(dash, [commit(long_title)] + [
            commit("[Refactor] sp: step %d (#%d)" % (n, 60 + n), "python/srt/layernorm_sp.py") for n in range(7)])
        listed = model_support.worklist(dash, {**state, "leads": [{"id": "L%d" % (n + 1), **l} for n, l in enumerate(many)]})
        self.assertEqual((long_title in listed, listed.count("\n         commit "),
                          "and 2 more commits to python/srt/layernorm_sp.py" in listed), (True, 5, True), listed)
        merged = self.github({50: self.pull(50, "merged", title="[Feat] [AMD] glm-5.3: PD on MI355X")})
        got = model_support.set_cell(dash, state, "GLM-5.3-Flash", "amd", "pd", "open #50", "test/amd/test_glm_pd.py runs it", fetch=merged)
        self.assertEqual((got["cell"], got["status"], got["changed"], got["undecided"]), ("#50", "supported", True, ["L2", "L3"]),
                         "the pull request is merged, whatever the cell said; another lead for the cell is another pull request to read")
        self.assertIn("#50 is merged on GitHub", got["notes"][0])
        self.assertEqual(model_support.skip_leads(state, ["L2"], "a follow-up fix"), ["L3"])
        self.assertEqual(state["leads"][1]["decided"], "skipped: a follow-up fix")
        # The reason goes into the daily report as it is, and an issue has a length: a cell is not set without one,
        # nor with one that is longer than a line of the report's table.
        for bad in (dict(model="GLM-6"), dict(platform="Intel"), dict(feature="DCP"), dict(text="maybe"), dict(leads=["L9"]),
                    dict(why=" \n"), dict(why="w" * (model_support.WHY_MAX + 1))):
            args = {"model": "glm", "platform": "amd", "feature": "sp", "text": "✗", "why": "w", "github": False, **bad}
            with self.assertRaises(model_support.Unreadable, msg=bad):
                model_support.set_cell(dash, state, **args)
        self.assertEqual(len(state["log"]), 1, "what is refused is not recorded")
        other, s_other = model_support.start(self.tiny())
        whole = "w " * (model_support.WHY_MAX // 2)
        self.assertEqual(model_support.set_cell(other, s_other, "glm", "amd", "sp", "✗", whole, github=False)["cell"], "✗",
                         "a reason of the full length, counted as the report writes it, on one line")
        with self.assertRaises(model_support.Unreadable):
            model_support.skip_leads(state, ["L9"], "w")
        with self.assertRaises(model_support.Unreadable, msg="main refuses it or has it"):
            model_support.set_cell(dash, state, "glm", "amd", "sp", "✗; open #50", "w", fetch=merged)
        # The lead nobody decided goes with the report, and comes back in the next scan with the cells still open.
        block = model_support.render(state, dash)
        carried = "<!-- leads: check:sp@ffffffffff=kimi/amd/sp,glm/nvidia/sp,glm/amd/sp -->"
        self.assertIn(carried, block, "a changed check goes with the commit that changed it, and the cells still to decide")
        self.assertIn("- 1 lead was not decided in this scan and goes over to the next: the startup checks of SP.", block)
        self.assertEqual(model_support.summary(state, dash)["leads"], {"listed": 3, "decided": 2, "carried": 1})
        again, s2 = model_support.start(self.tiny(), block.replace(carried, carried.replace(
            " -->", "; draft #70=glm/amd/pd,glm/amd/sp; open #71=glm/amd/sp; open #72=kimi/nvidia/pd; open #73 into miles=glm/amd/sp -->")))
        self.assertEqual(self.text(again, "glm_amd_pd"), "#50")
        said = len(s2["notes"])
        read = model_support.find_leads(again, s2, github=True, listing=lambda url, retries=0: [], pull_of=self.github({
            70: self.pull(70, "open", title="t70"), 71: self.pull(71, "closed"), 72: self.pull(72), 73: model_support.urllib.error.URLError("down")}))
        # (GitHub did not give #73: it keeps the state the report gave it, and the reading is not whole, by name)
        self.assertEqual((read, len(s2["notes"]) - said), (False, 1))
        self.assertIn("GitHub could not be read (<urlopen error down>) for `o/fw#73`, a lead an earlier scan left undecided", s2["notes"][-1])
        self.assertEqual([(l["kind"], l["as"], [c["feature"] for c in l["cells"]]) for l in s2["leads"]],
                         [("carried", "open #70", ["sp"]), ("check", "the startup checks of SP", ["sp", "sp", "sp"]),
                          ("carried", "open #73 into miles", ["sp"])],
                         "with the state GitHub has now; not the cell that is supported since, a pull request that closed, or a "
                         "cell that was supported all along")
        self.assertIn("check: the startup checks of SP  changed before this scan, and no scan has read them since\n"
                      "         commit ffffffffff listed by an earlier scan, which did not decide it: python/srt/layernorm_sp.py\n",
                      model_support.worklist(again, s2), "the commit the report carried for it, and the file the checks are in")
        # A scan is given so many leads; the rest stay for the next one.
        with mock.patch.object(model_support, "MAX_LEADS", 1):
            model_support.find_leads(again, s2, github=False)
        self.assertEqual(s2["leads"], [])
        s2["carried"] = {"open #70": [("glm", "amd", "sp")], "open #74": [("glm", "amd", "sp")], "open #75": [("glm", "amd", "sp")]}
        with mock.patch.object(model_support, "MAX_LEADS", 1), mock.patch.object(model_support, "KEPT_LEADS", 2):
            model_support.find_leads(again, s2, github=False)
        self.assertEqual([(l["id"], l.get("later", False)) for l in s2["leads"]], [("L1", False), ("L2", True)])
        self.assertIn("and 1 more, which stay for the next scan: #74", model_support.worklist(again, {**s2, "base_from": "x", "base_as_of": again.as_of}))
        self.assertIn("<!-- leads: open #70=glm/amd/sp; open #74=glm/amd/sp -->", model_support.render(s2, again))
        self.assertIn("1 lead beyond the 2 a dashboard keeps was dropped, the oldest: #75.", s2["notes"][-1],
                      "what no scan decides does not grow with every report")

    def test_a_lead_found_again_keeps_the_cells_the_report_carried_for_it(self):
        """A pull request the report carried for the AMD cell merges under a title that names no platform: among the
        commits it is found again as a lead for the first platform's cell alone. The cell it was carried for stays
        with it, and so does a carried cell of a pull request that is listed again."""
        dash, state = model_support.start(self.tiny())
        state["carried"] = {"open #70": [("glm", "amd", "sp")], "check:sp": [], "draft #62": [("glm", "amd", "sp")]}
        commit = {"sha": "f" * 40, "date": "2026-11-28", "subject": "[Feat] glm-5.3: sequence parallel prefill (#70)", "files": []}
        listed = [{"number": 62, "title": "[Feat] [AMD] glm-5.3-flash: PD on MI355X", "draft": True, "created_at": "2026-11-29T01:00:00Z",
                   "pull_request": {}}]
        with mock.patch.object(model_support, "commits_since", lambda *a: [commit]), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(dash, state, repo_dir="/a/checkout", listing=lambda url, retries=0: listed if "o/fw" in url else [],
                                     pull_of=self.github({62: self.pull(62, "draft"), 70: self.pull(70, "merged")}))
        self.assertEqual([(l["kind"], l["as"], ["_".join((c["model"], c["platform"], c["feature"])) for c in l["cells"]])
                          for l in state["leads"]],
                         [("opened", "draft #62", ["glm_amd_pd", "glm_amd_sp"]), ("merged", "#70", ["glm_nvidia_sp", "glm_amd_sp"]),
                          ("check", "the startup checks of SP", ["kimi_amd_sp", "glm_nvidia_sp", "glm_amd_sp"])])

    def test_the_leads_a_report_carries_have_a_length(self):
        """The leads go to the next scan in the report, and a lead that names many cells is long: their number alone
        does not bound what the report carries. What has no room is named and dropped, the last listed first."""
        dash, state = model_support.start(self.tiny())
        cell = {"model": "glm", "platform": "amd", "feature": "sp", "cell": "✗"}
        state["leads"] = [{"id": "L%d" % n, "kind": "opened", "ref": "#%d" % (70 + n), "as": "open #%d" % (70 + n), "title": "t",
                           "date": "", "url": "", "cells": [dict(cell)]} for n in range(1, 6)]
        whole = model_support.render(state, dash)
        self.assertIn("<!-- leads: open #71=glm/amd/sp; open #72=glm/amd/sp; open #73=glm/amd/sp; open #74=glm/amd/sp; "
                      "open #75=glm/amd/sp -->", whole)
        with mock.patch.object(model_support, "LEADS_MAX", 50):
            short = model_support.render(state, dash)
        self.assertIn("<!-- leads: open #71=glm/amd/sp; open #72=glm/amd/sp -->", short)
        Z = model_support.ZWSP
        self.assertIn("- 3 leads the report has no room to carry were dropped: #%s73, #%s74, #%s75." % (Z, Z, Z), short,
                      "by their numbers, each no reference: a bare #n would be InferPilot's own #n to GitHub")
        self.assertIn("- 2 leads were not decided in this scan and go over to the next: open [#%s71](%s71), " % (Z, self.LINK), short)
        self.assertEqual(sorted(model_support.read_report("# r\n\n" + short, self.tiny())["leads"]), ["open #71", "open #72"])
        # The most leads a dashboard keeps, each for every cell of a platform, on the repository's table: the section
        # is no longer than with none, by more than the leads may take.
        big, s = model_support.start(model_support.load_store())
        cells = [{"model": m, "platform": p, "feature": f, "cell": ""} for m, p, f in big.keys() if p == "amd"][:24]
        s["leads"] = [{"id": "L%d" % n, "kind": "opened", "ref": "#%d" % (90000 + n), "as": "open #%d" % (90000 + n), "title": "t",
                       "date": "", "url": "", "cells": [dict(c) for c in cells]} for n in range(model_support.KEPT_LEADS)]
        block = model_support.render(s, big)
        self.assertLessEqual(len(block), model_support.BLOCK_MAX, "120 leads of 24 cells each were 77,000 characters")
        self.assertLessEqual(len(model_support._LEADS.search(block).group(1)), model_support.LEADS_MAX)
        self.assertEqual(model_support.problem("# report\n\n" + block), "")

    def test_a_check_that_changed_before_and_again_comes_with_the_commits_of_both(self):
        """A changed check nobody decided goes to the next scan with the commit that changed it. The commits that
        scan reads begin after it: when the same check changes again, the reader is shown both changes, not the
        newer one alone."""
        dash, state = model_support.start(self.tiny())
        state["carried"] = {"check:sp@abcdef1234": []}
        commit = {"sha": "f" * 40, "date": "2026-11-29", "subject": "[Refactor] sp: tidy the list (#56)",
                  "files": ["python/srt/layernorm_sp.py"]}
        with mock.patch.object(model_support, "commits_since", lambda *a: [commit]), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(dash, state, repo_dir="/a/checkout", github=False)
        self.assertEqual([(l["ref"], [c["sha"] for c in l["commits"]]) for l in state["leads"]],
                         [("check:sp", ["ffffffffff", "abcdef1234"])])
        self.assertIn("         commit ffffffffff [Refactor] sp: tidy the list (#56): python/srt/layernorm_sp.py\n"
                      "         commit abcdef1234 listed by an earlier scan, which did not decide it: python/srt/layernorm_sp.py\n",
                      model_support.worklist(dash, state))
        self.assertIn("<!-- leads: check:sp@ffffffffff,abcdef1234=kimi/amd/sp,glm/nvidia/sp,glm/amd/sp -->", model_support.render(state, dash),
                      "and both go on, undecided")
        # Every commit of them goes on, however many: the commits the next scan reads begin after them all.
        many = [dict(commit, sha="%x" % n * 40) for n in range(1, 8)]
        d7, s7 = model_support.start(self.tiny())
        with mock.patch.object(model_support, "commits_since", lambda *a: many), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(d7, s7, repo_dir="/a/checkout", github=False)
        self.assertIn("<!-- leads: check:sp@%s=kimi/amd/sp," % ",".join("%x" % n * 10 for n in range(1, 8)), model_support.render(s7, d7))
        self.assertIn("         and 2 more commits to python/srt/layernorm_sp.py\n", model_support.worklist(d7, s7))
        # One the report carried without its commit, as a report from before did: the files to read.
        again, s2 = model_support.start(self.tiny())
        s2["carried"] = {"check:sp": [], "check:sp@not-a-commit": [], "check:nothing@abcdef1234": []}
        model_support.find_leads(again, s2, github=False)
        self.assertEqual([(l["ref"], l["commits"]) for l in s2["leads"]], [("check:sp", [])])
        self.assertIn("         in python/srt/layernorm_sp.py\n", model_support.worklist(again, s2))
        # A check is decided cell by cell like any lead, by its id: what the reader left goes on, and no more. The
        # cell that was read and stays refused is not asked about again.
        lead = s2["leads"][0]
        self.assertEqual([c["model"] + "_" + c["platform"] for c in lead["cells"]], ["kimi_amd", "glm_nvidia", "glm_amd"])
        got = model_support.set_cell(again, s2, "glm", "amd", "sp", "✗", "layernorm_sp.py still leaves GLM out", github=False, leads=[lead["id"]])
        self.assertEqual((got["changed"], got["undecided"], got["notes"]), (False, [lead["id"]], [
            "%s still lists SP · Kimi-K3.1 · AMD, SP · GLM-5.3-Flash · NVIDIA: set each with --lead %s, or skip the lead to leave them as "
            "they are" % (lead["id"], lead["id"])]))
        block = model_support.render(s2, again)
        self.assertIn("<!-- leads: check:sp=kimi/amd/sp,glm/nvidia/sp -->", block)
        third, s3 = model_support.start(self.tiny(), "# r\n\n%s\n" % block)
        model_support.find_leads(third, s3, github=False)
        self.assertEqual([[c["model"] + "_" + c["platform"] for c in l["cells"]] for l in s3["leads"]], [["kimi_amd", "glm_nvidia"]])
        self.assertEqual(model_support.skip_leads(s2, [lead["id"]], "the others are refused as before"), [], "skip decides it whole")

    def test_a_commit_on_main_is_news_for_a_cell_that_cites_its_pull_request_elsewhere(self):
        """A cell that cites a pull request as merged into a side branch is not on main with it. When a commit of
        main carries the same number, the cell has not seen it: nothing reads a merged pull request again, so
        without a lead the cell would stay in a pull request for good."""
        commit = lambda subject: {"sha": "f" * 40, "date": "2026-11-28", "subject": subject, "files": []}  # noqa: E731
        def cells(leads):
            return [(l["as"], ["_".join((c["model"], c["platform"], c["feature"])) for c in l["cells"]]) for l in leads]

        landed = [commit("[Feat] [AMD] glm-5.3: PD on MI355X (#47)")]
        side = self.tiny(glm_amd_pd="merged #47 into miles")
        self.assertEqual(cells(model_support.commit_leads(side, landed)), [("#47", ["glm_amd_pd"])])
        self.assertEqual(cells(model_support.commit_leads(self.tiny(glm_amd_pd="#47"), landed)), [],
                         "a cell that has it on main has seen it")
        # GitHub gives the branch the pull request itself merged into, for good. The lead that was found on main
        # stays on main when it is carried, or the cell that cites it there would pass for one that has seen it;
        # and a reader who found it on main can write it so.
        dash, state = model_support.start(side)
        with mock.patch.object(model_support, "commits_since", lambda *a: landed), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(dash, state, repo_dir="/a/checkout", github=False)
        block = model_support.render(state, dash)
        self.assertIn("<!-- leads: main:#47=glm/amd/pd -->", block, "found as a commit of main: carried as such")
        into_miles = self.github({47: self.pull(47, "merged", base="miles", title="[Feat] [AMD] glm-5.3: PD on MI355X")})
        again, s2 = model_support.start(side, block)
        model_support.find_leads(again, s2, github=True, listing=lambda url, retries=0: [], pull_of=into_miles)
        self.assertEqual([(l["kind"], l["as"]) for l in s2["leads"]], [("carried", "#47")])
        self.assertEqual(cells(s2["leads"]), [("#47", ["glm_amd_pd"])])
        got = model_support.set_cell(again, s2, "glm", "amd", "pd", "#47", "main has its PD path and test", fetch=into_miles)
        self.assertEqual((got["was"], got["cell"], got["status"], got["undecided"], got["notes"]),
                         ("merged #47 into miles", "#47", "supported", [], []), "main has it: the lead found its commit there")
        # The next scan has no such lead: it was decided. The cell has the pull request on main, and keeps it there
        # when the scout sets the cell again, though GitHub gives the pull request's base as the side branch for good.
        report = "# r\n\n%s\n" % model_support.render(s2, again)
        after, s_after = model_support.start(side, report)
        self.assertEqual((self.text(after, "glm_amd_pd"), s_after["carried"]), ("#47", {}))
        got = model_support.set_cell(after, s_after, "glm", "amd", "pd", "#47; open #49", "a follow-up is open", fetch=self.github({
            47: self.pull(47, "merged", base="miles"), 49: self.pull(49, "open")}))
        self.assertEqual((got["cell"], got["status"], got["notes"]), ("#47; open #49", "supported", []))
        # Without such a lead the word is GitHub's, as for any pull request.
        alone, s3 = model_support.start(side)
        got = model_support.set_cell(alone, s3, "glm", "amd", "pd", "#47", "main has it", fetch=into_miles)
        self.assertEqual((got["cell"], got["notes"]), ("merged #47 into miles", ["#47 is merged on GitHub: written as `merged #47 into miles`"]))
        # Nor is a listing such evidence. It says that a pull request merged, not into what: one whose own page
        # could not be read is a lead as if on main, but not one found there. Carried, it takes the base GitHub
        # gives it then, and the scout cannot write it as on main.
        merged_47 = [{"number": 47, "title": "[Feat] [AMD] glm-5.3-flash: PD on MI355X", "created_at": "2026-11-28T01:00:00Z",
                      "pull_request": {"merged_at": "2026-11-28T02:00:00Z"}}]
        unread, s4 = model_support.start(self.tiny())
        down = self.github({47: model_support.urllib.error.URLError("down")})
        model_support.find_leads(unread, s4, github=True, listing=lambda url, retries=0: merged_47 if "o/fw" in url else [], pull_of=down)
        self.assertEqual([(l["kind"], l["as"], l.get("landed", False)) for l in s4["leads"]], [("opened", "#47", False)])
        got = model_support.set_cell(unread, s4, "glm", "nvidia", "pd", "(#12); #47", "its title names the first platform too", fetch=self.github({
            12: self.pull(12, "merged"), 47: self.pull(47, "merged", base="miles")}))
        self.assertEqual(got["cell"], "(#12); merged #47 into miles", "no lead found it on main")
        block = model_support.render(s4, unread)
        self.assertIn("<!-- leads: #47=glm/amd/pd -->", block, "carried as the listing gave it, not as found on main")
        later, s5 = model_support.start(self.tiny(), block)
        model_support.find_leads(later, s5, github=True, listing=lambda url, retries=0: [], pull_of=into_miles)
        self.assertEqual([(l["kind"], l["as"], l.get("landed", False)) for l in s5["leads"]], [("carried", "merged #47 into miles", False)])
        # Found on main as well, by a later scan's checkout, it is on main.
        both, s6 = model_support.start(self.tiny(), block)
        with mock.patch.object(model_support, "commits_since", lambda *a: landed), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(both, s6, repo_dir="/a/checkout", github=True, listing=lambda url, retries=0: [], pull_of=into_miles)
        self.assertEqual([(l["kind"], l["as"], l.get("landed", False)) for l in s6["leads"]], [("merged", "#47", True)])
        # And one carried as found on main stays so when the listing gives it again with another base.
        listed_again, s7 = model_support.start(self.tiny(), block.replace("<!-- leads: #47=", "<!-- leads: main:#47="))
        model_support.find_leads(listed_again, s7, github=True, listing=lambda url, retries=0: merged_47 if "o/fw" in url else [],
                                 pull_of=into_miles)
        self.assertEqual([(l["kind"], l["as"], l.get("landed", False)) for l in s7["leads"]], [("opened", "#47", True)])
        self.assertIn("<!-- leads: main:#47=glm/amd/pd -->", model_support.render(s7, listed_again))
        # A pull request that is listed as open is no news for a cell that cites it, as open or as merged elsewhere.
        listed = [{"number": 47, "title": "[Feat] [AMD] glm-5.3-flash: PD on MI355X", "created_at": "2026-11-28T01:00:00Z",
                   "pull_request": {}}]
        for cited in ("open #47", "draft #47 into miles", "merged #47 into miles"):
            leads, _ = model_support.opened_leads(self.tiny(glm_amd_pd=cited), {"pulls": {}, "notes": []},
                                                  lambda url, retries=0: listed if "o/fw" in url else [],
                                                  self.github({47: self.pull(47, "open")}))
            self.assertEqual(cells(leads), [], cited)
        # The listing gives a merged pull request without its base, as if it were on main. One that merged into
        # another branch is no news for the cell that cites it there, and is news for one that does not cite it.
        listed[0]["pull_request"] = {"merged_at": "2026-11-28T02:00:00Z"}
        for cited, found in (("merged #47 into miles", []), ("", [("merged #47 into miles", ["glm_amd_pd"])]),
                             ("#47", [])):
            state = {"pulls": {}, "notes": []}
            leads, _ = model_support.opened_leads(self.tiny(glm_amd_pd=cited), state,
                                                  lambda url, retries=0: listed if "o/fw" in url else [],
                                                  self.github({47: self.pull(47, "merged", base="miles")}))
            self.assertEqual(cells(leads), found, cited or "an empty cell")
            self.assertEqual(sorted(state["pulls"]), ["o/fw#47"] if found else [], "what is no lead is not kept")

    def test_a_revert_is_a_lead_for_the_cells_that_cite_what_it_reverts(self):
        """Nothing reads a supported cell again: its pull request merged, and that was that. When main reverts the
        pull request, the cell says main has what it has no more. The commit that reverts is the one lead such a
        cell gets, and it goes to the next scan like any other while the cell still cites the pull request."""
        commit = lambda sha, subject: {"sha": sha * 40, "date": "2026-11-28", "subject": subject, "files": ["python/srt/a.py"]}  # noqa: E731
        def reverts(leads):
            return [(l["ref"], ["_".join((c["model"], c["platform"], c["feature"])) for c in l["cells"]], [c["sha"] for c in l["commits"]])
                    for l in leads if l["kind"] == "revert"]

        commits = [commit("e", 'Revert "[Feat] kimi: PD (#10)" (#60)'),      # #10: Kimi-K3.1 on NVIDIA, PD
                   commit("f", "[Fix] revert to the old default (#61)"),       # reverts no pull request
                   commit("d", '[AMD] Revert "Revert "x (#12)" (#58)" (#59)'),  # (#12): GLM on NVIDIA, PD; #58 is in no cell
                   commit("c", 'revert "bump (#99)" (#62)'),                   # #99 is in no cell
                   commit("b", 'Revert "[AMD] kimi: SP (#21)" (#63)'),         # open #21 is not on main: nothing to revert
                   commit("9", 'Revert "refuse SP (#98)" (#11)')]              # #11, which a cell cites, is this commit's own
        dash, state = model_support.start(self.tiny())
        self.assertEqual(reverts(model_support.commit_leads(dash, commits)),
                         [("revert:#10", ["kimi_nvidia_pd"], ["eeeeeeeeee"]), ("revert:#12", ["glm_nvidia_pd"], ["dddddddddd"])])
        with mock.patch.object(model_support, "commits_since", lambda *a: commits), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(dash, state, repo_dir="/a/checkout", github=False)
        ids = {l["ref"]: l["id"] for l in state["leads"]}
        self.assertIn('  %-4s revert: the revert of #10  Revert "[Feat] kimi: PD (#10)" (#60)\n'
                      '         commit eeeeeeeeee Revert "[Feat] kimi: PD (#10)" (#60)\n'
                      "         PD · Kimi-K3.1 · NVIDIA (now: #10)\n" % ids["revert:#10"], model_support.worklist(dash, state))
        # Decided like a check, by its id: the cell cites the pull request before it is read, not after.
        got = model_support.set_cell(dash, state, "kimi", "nvidia", "pd", "", "main has no PD path for it since the revert",
                                     github=False, leads=[ids["revert:#10"]])
        self.assertEqual((got["was"], got["cell"], got["status"]), ("#10", "", "none"))
        block = model_support.render(state, dash)
        self.assertIn("<!-- leads: revert:#12@dddddddddd=glm/nvidia/pd -->", block, "the one nobody decided goes on, with what reverts it")
        self.assertIn("the revert of #%s12" % model_support.ZWSP, block)
        # The next scan: carried while a cell still cites the pull request on main, with the commits of both when
        # main reverts it again; one whose pull request no cell cites any more is no lead.
        report = "# r\n\n%s\n" % block
        again, s2 = model_support.start(self.tiny(), report)
        self.assertEqual(s2["carried"], {"revert:#12@dddddddddd": [("glm", "nvidia", "pd")]})
        s2["carried"].update({"revert:#10@eeeeeeeeee": [], "revert:#21@abcdef1": [], "revert:x@abcdef1": [], "revert:#12": []})
        newer = [commit("a", 'Revert "Reapply "x (#12)" (#64)" (#65)')]
        with mock.patch.object(model_support, "commits_since", lambda *a: newer), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(again, s2, repo_dir="/a/checkout", github=False)
        self.assertEqual(reverts(s2["leads"]), [("revert:#12", ["glm_nvidia_pd"], ["aaaaaaaaaa", "dddddddddd"])])
        self.assertIn("         commit dddddddddd listed by an earlier scan, which did not decide it\n", model_support.worklist(again, s2))
        # Two cells cite the pull request. The one the scout read and left as it is is not asked about again; the
        # other goes to the next scan, though the first still cites the pull request.
        two, s3 = model_support.start(self.tiny(kimi_amd_pd="#10"))
        with mock.patch.object(model_support, "commits_since", lambda *a: commits[:1]), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(two, s3, repo_dir="/a/checkout", github=False)
        self.assertEqual(reverts(s3["leads"]), [("revert:#10", ["kimi_nvidia_pd", "kimi_amd_pd"], ["eeeeeeeeee"])])
        got = model_support.set_cell(two, s3, "kimi", "nvidia", "pd", "#10", "main has its PD path again: the revert was reverted",
                                     github=False, leads=[s3["leads"][0]["id"]])
        self.assertEqual((got["changed"], got["undecided"]), (False, [s3["leads"][0]["id"]]), "the other cell is still to read")
        block = model_support.render(s3, two)
        self.assertIn("<!-- leads: revert:#10@eeeeeeeeee=kimi/amd/pd -->", block)
        next_, s4 = model_support.start(self.tiny(kimi_amd_pd="#10"), "# r\n\n%s\n" % block)
        model_support.find_leads(next_, s4, github=False)
        self.assertEqual(reverts(s4["leads"]), [("revert:#10", ["kimi_amd_pd"], ["eeeeeeeeee"])])

    def test_what_comes_from_outside_names_no_issue_of_this_repository(self):
        """The report is an issue of InferPilot's repository. A bare #n in it is that repository's own #n to GitHub,
        which links it there and adds a mention to it; owner/repo#n adds one upstream with every report, and an
        @name notifies its account."""
        Z = model_support.ZWSP  # after the mark: it reads the same, and is no reference and no mention to GitHub
        self.assertEqual(Z, "\u200b")
        self.assertEqual(model_support.public("see #12 and o/r#13 (#14), mono#17, pull/18, C#, #x"),
                         "see #%s12 and o/r#%s13 (#%s14), mono#%s17, pull/18, C#, #x" % (Z, Z, Z, Z))
        # Wherever the words put it. Brackets are no link without a target, code is none after a backslash or
        # without its end, and a character reference is the character once GitHub has read it.
        self.assertEqual(model_support.public("[Fix #123] [#15](u) `#16` \\`@someone` #17\\` ``#18 ` &#35;19 &num;20 &commat;x"),
                         "[Fix #%s123] [#%s15](u) `#%s16` \\`@%ssomeone` #%s17\\` ``#%s18 ` &amp;#%s35;19 &amp;num;20 &amp;commat;x"
                         % (Z, Z, Z, Z, Z, Z, Z))
        # GH-n is the same to GitHub; a link to github.com adds the same mention, and goes through the redirect as
        # the dashboard's own links do; an @name would notify its account with every report.
        self.assertEqual(model_support.public("GH-12, gh-13; https://github.com/o/fw/pull/14 and http://www.github.com/o/fw/issues/15"),
                         "GH-%s12, gh-%s13; https://redirect.github.com/o/fw/pull/14 and https://redirect.github.com/o/fw/issues/15" % (Z, Z))
        self.assertEqual(model_support.public("[it](https://GitHub.com/o/fw/pull/14), www.github.com/o/fw/pull/15, api.github.com/x, "
                                              "https://redirect.github.com/o/fw/pull/16, mygithub.com/o"),
                         "[it](https://redirect.github.com/o/fw/pull/14), https://redirect.github.com/o/fw/pull/15, api.github.com/x, "
                         "https://redirect.github.com/o/fw/pull/16, mygithub.com/o")
        self.assertEqual(model_support.public("by @someone and @org/team, not a@b.c or mono@abc1234; `@torch.no_grad`"),
                         "by @%ssomeone and @%sorg/team, not a@b.c or mono@abc1234; `@%storch.no_grad`" % (Z, Z, Z))
        # No link is spared: where one ends is Markdown's to say, after a bracket, a quote, a backtick or an
        # emphasis mark, and what stands right after it is words again. One whose own target has a #<digit> or an
        # @name in it is broken at that place; a # before a letter, which is where a page is opened at, stays.
        self.assertEqual(model_support.public("[recipe](https://example.org/run)[@someone] (https://x.org/a)#12 `https://x.org/b`@x "
                                              "**https://x.org/c**#13 _https://x.org/d_@y"),
                         "[recipe](https://example.org/run)[@%ssomeone] (https://x.org/a)#%s12 `https://x.org/b`@%sx "
                         "**https://x.org/c**#%s13 _https://x.org/d_@%sy" % (Z, Z, Z, Z, Z))
        self.assertEqual(model_support.public("https://github.com/o/fw/pull/14#issuecomment-5 https://x.org/@u/a#1 R&D"),
                         "https://redirect.github.com/o/fw/pull/14#issuecomment-5 https://x.org/@%su/a#%s1 R&amp;D" % (Z, Z))
        # An underscore is a mark too, which may close an emphasis: what follows it is no part of a word to GitHub.
        self.assertEqual(model_support.public("_x_@y _x_GH-7 a_b@c.d snake_case@1 中@u xGH-8"),
                         "_x_@%sy _x_GH-%s7 a_b@c.d snake_case@1 中@%su xGH-8" % (Z, Z, Z))
        dash, state = model_support.start(self.tiny())
        state["pulls"]["o/fw#50"] = self.pull(50, "open", title="[Feat] [AMD] glm-5.3: PD, after #49 (#50)")
        model_support.set_cell(dash, state, "glm", "amd", "pd", "open #50", "its test passes; #48 is its base, see o/fw#47", github=False)
        state["notes"].append("o/fw#13 could not be read")
        body = model_support.BLOCK.search(model_support.render(state, dash)).group("body")
        self.assertIn("[Feat] [AMD] glm-5.3: PD, after #%s49 (#%s50); its test passes; #%s48 is its base, see o/fw#%s47 |" % (Z, Z, Z, Z), body)
        self.assertIn("- o/fw#%s13 could not be read" % Z, body)
        rest = re.sub(r"\[[^\]\n]*\]\([^)\s]*\)", "", body)  # without the dashboard's own links
        self.assertNotRegex(rest, r"#\d", "no #n anywhere between the markers but in the dashboard's own links")
        self.assertNotRegex(rest, r"(?<!\w)@\w", "and no @name")

    def test_a_lead_is_decided_cell_by_cell(self):
        """A pull request that names two features is a lead with two cells. Setting one of them with it decides that
        cell, not the lead: the other still goes to the next scan, which lists the lead for it alone."""
        dash, state = model_support.start(self.tiny())
        commit = lambda subject: {"sha": "f" * 40, "date": "2026-11-28", "subject": subject, "files": []}  # noqa: E731
        with mock.patch.object(model_support, "commits_since", lambda *a: [
                commit("[Feat] [AMD] glm-5.3: PD and SP on MI355X (#77)"), commit("[Feat] [AMD] glm-5.3: SP on gfx950 (#78)")]), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(dash, state, repo_dir="/a/checkout", github=False)
        self.assertEqual([(l["id"], l["ref"], [c["feature"] for c in l["cells"]]) for l in state["leads"]],
                         [("L1", "#77", ["pd", "sp"]), ("L2", "#78", ["sp"])])
        merged = self.github({77: self.pull(77, "merged"), 78: self.pull(78, "merged")})
        got = model_support.set_cell(dash, state, "glm", "amd", "pd", "#77", "test/amd/test_glm_pd.py runs it on MI355X", fetch=merged)
        self.assertEqual((got["undecided"], got["notes"]),
                         (["L1", "L2"], ["L1 still lists SP · GLM-5.3-Flash · AMD: set each with --lead L1, or skip the lead to leave "
                                         "them as they are"]),
                         "PD is decided and SP is not: the lead is still to decide")
        block = model_support.render(state, dash)
        self.assertIn("<!-- leads: main:#77=glm/amd/sp; main:#78=glm/amd/sp -->", block, "the cell still to decide goes to the next scan")
        again, s2 = model_support.start(self.tiny(), block)
        model_support.find_leads(again, s2, github=False)
        self.assertEqual([(l["kind"], l["as"], [c["feature"] for c in l["cells"]]) for l in s2["leads"]],
                         [("carried", "#77", ["sp"]), ("carried", "#78", ["sp"])])
        # A cell set without the lead's pull request is another matter, and decides nothing of the lead.
        got = model_support.set_cell(dash, state, "kimi", "amd", "pd", "draft #20", "still a draft", github=False)
        self.assertEqual(got["undecided"], ["L1", "L2"])
        # The last of its cells decides the lead. A lead whose pull request the cell does not cite is named, and
        # that decides the cell for it in the same way.
        got = model_support.set_cell(dash, state, "glm", "amd", "sp", "#77", "test/amd/test_glm_sp.py runs it on MI355X", fetch=merged)
        self.assertEqual((got["undecided"], got["notes"], state["leads"][0]["decided"]), (["L2"], [], "set"))
        got = model_support.set_cell(dash, state, "glm", "amd", "sp", "#77", "#78 is a follow-up of it", fetch=merged, leads=["L2"])
        self.assertEqual(got["undecided"], [])
        self.assertNotIn("<!-- leads:", model_support.render(state, dash))
        # Naming a lead does not decide the cells of it that nobody looked at: only skip decides a lead whole.
        d2, s2 = model_support.start(self.tiny())
        with mock.patch.object(model_support, "commits_since", lambda *a: [commit("[Feat] [AMD] glm-5.3: PD and SP on MI355X (#77)")]), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(d2, s2, repo_dir="/a/checkout", github=False)
        for cell in ("pd", "mono"):  # one of the cells it lists, and one it does not
            got = model_support.set_cell(d2, s2, "glm", "amd", cell, "", "nothing found", github=False, leads=["L1"])
            self.assertEqual(got["undecided"], ["L1"], cell)
            self.assertIn("L1 still lists SP · GLM-5.3-Flash · AMD: set each with --lead L1, or skip", got["notes"][0], cell)
        self.assertIn("<!-- leads: main:#77=glm/amd/sp -->", model_support.render(s2, d2))
        self.assertEqual(model_support.skip_leads(s2, ["L1"], "SP stays as it is"), [])

    def test_the_cells_a_table_got_since_the_report_are_read_from_the_tables_time(self):
        """A row or a column added to the table starts from the table's cells, which were read when the table was,
        before the report a scan goes on from. The scan reads on from the report's time: what happened to the new
        cells between the two would never be looked at. For them alone the reading starts at the table's time."""
        small = json.loads(json.dumps(self.TINY))  # the table as it was when the report was written: one model, no monokernel
        small.update(models=small["models"][:1], groups=small["groups"][:1], features=small["features"][:2])
        small["cells"] = {"kimi": {p: {f: e for f, e in row.items() if f != "mono"} for p, row in small["cells"]["kimi"].items()}}
        d0, s0 = model_support.start(model_support.Dashboard(small))
        d0.as_of = {"pulls": "2026-11-28T06:00:00Z", "commits": {"o/fw": "c" * 40}, "commits_at": "2026-11-28T06:00:00Z"}
        report = "# r\n\n%s\n" % model_support.render(s0, d0)
        dash, state = model_support.start(self.tiny(), report)
        self.assertEqual((state["base_from"], len(state["grown"]["keys"]), state["grown"]["as_of"]["pulls"]),
                         ("the previous report", 8, "2026-11-25T00:00:00Z"), "the rows of GLM and the monokernel column")
        opened = [  # between the table's time and the report's: one for a cell the report has, one for a cell it has not
            {"number": 81, "title": "[Feat] [AMD] kimi-k3: SP on MI355X", "created_at": "2026-11-26T01:00:00Z", "pull_request": {}},
            {"number": 82, "title": "[Feat] [AMD] glm-5.3-flash: PD on MI355X", "created_at": "2026-11-26T02:00:00Z", "pull_request": {}},
            {"number": 83, "title": "[Feat] [AMD] glm-5.3-flash: SP on MI355X", "created_at": "2026-11-24T02:00:00Z", "pull_request": {}}]
        asked = []

        def commits_since(repo_dir, commit, since):
            asked.append((commit, since))
            return [{"sha": "e" * 40, "date": "2026-11-27", "subject": "[Feat] glm-5.3: sequence parallel prefill (#84)", "files": []},
                    {"sha": "9" * 40, "date": "2026-11-27", "subject": "[Feat] kimi-k3: PD over MoRI (#85)", "files": []}] if commit == "a" * 40 else []

        with mock.patch.object(model_support, "commits_since", commits_since), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(dash, state, repo_dir="/a/checkout", listing=lambda url, retries=0: opened if "o/fw" in url else [],
                                     pull_of=self.github({81: self.pull(81, "open"), 82: self.pull(82, "open")}))
        self.assertEqual(asked, [("c" * 40, "2026-11-28T06:00:00Z"), ("a" * 40, "2026-11-25T00:00:00Z")],
                         "since the report, and for the new cells since the table")
        self.assertEqual([(l["kind"], l["as"], ["_".join((c["model"], c["platform"], c["feature"])) for c in l["cells"]]) for l in state["leads"]],
                         [("opened", "open #82", ["glm_amd_pd"]), ("merged", "#84", ["glm_nvidia_sp"])],
                         "not #81 and #85, for cells the report's scan read; not #83, opened before the table was read")
        self.assertEqual((state["notes"], "grown" in state, dash.as_of["pulls"]), ([], False, "2026-11-28T06:00:00Z"))
        # A table that is no older than the report has nothing to read again; one whose reading could not be done says so.
        newer = self.tiny()
        newer.as_of["pulls"] = "2026-11-28T06:00:00Z"
        self.assertNotIn("grown", model_support.start(newer, report)[1])
        dash, state = model_support.start(self.tiny(), report)
        model_support.find_leads(dash, state, github=False)
        self.assertEqual(state["notes"], ["The table has rows or columns that the report before did not, 8 cells: what happened to them between "
                                          "2026-11-25 00:00 UTC, when the table was read, and that report could not all be read. Their cells "
                                          "are the table's, and the next scan reads it again."])
        # They stay to read. This scan's report has the cells, so the one after it would not know that they were
        # never read from the table's time: the report carries them, with that time and the table's commit.
        block = model_support.render(state, dash)
        cells = "glm/nvidia/pd,glm/nvidia/sp,glm/nvidia/mono,glm/amd/pd,glm/amd/sp,glm/amd/mono,kimi/nvidia/mono,kimi/amd/mono"
        self.assertEqual(sorted(cells.split(",")), sorted("/".join(k) for k in state["grown"]["keys"]))
        self.assertIn("<!-- leads: grown:2026-11-25T00:00:00Z@%s=" % ("a" * 40), block)
        again, s2 = model_support.start(self.tiny(), "# r\n\n%s\n" % block)
        self.assertEqual((len(s2["grown"]["keys"]), s2["grown"]["as_of"], s2["carried"]),
                         (8, {"pulls": "2026-11-25T00:00:00Z", "commits": {"o/fw": "a" * 40}, "commits_at": "2026-11-25T00:00:00Z"}, {}),
                         "though the report has every cell of the table: not a lead, and not lost")
        del asked[:]
        with mock.patch.object(model_support, "commits_since", commits_since), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(again, s2, repo_dir="/a/checkout", listing=lambda url, retries=0: opened if "o/fw" in url else [],
                                     pull_of=self.github({81: self.pull(81, "open"), 82: self.pull(82, "open")}))
        self.assertEqual(asked[-1], ("a" * 40, "2026-11-25T00:00:00Z"))
        self.assertEqual(([(l["as"], [c["feature"] for c in l["cells"]]) for l in s2["leads"]], "grown" in s2, s2["notes"]),
                         ([("open #82", ["pd"]), ("#84", ["sp"])], False, []), "read whole this time: nothing of it goes on")
        self.assertNotIn("grown:", model_support.render(s2, again))
        # Through the files, as a scan does it: refresh writes the scan's dashboard, set and render read it again.
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("store.json", json.dumps(self.TINY)), ("previous.md", report),
                               ("daily_report.md", "# InferPilot daily report\n\n## 5. Model support dashboard\n\n## Notes\n")):
                Path(d, name).write_text(text, encoding="utf-8")
            scan = str(Path(d, "model_support.json"))
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                self.assertEqual(model_support.main(["refresh", "--store", str(Path(d, "store.json")), "--no-github", "--out", scan,
                                                     "--previous", str(Path(d, "previous.md"))]), 0, err.getvalue())
                self.assertEqual(model_support.main(["set", "--state", scan, "--model", "glm", "--platform", "amd", "--feature", "pd", "--cell", "",
                                                     "--why", "nothing found", "--no-github"]), 0, err.getvalue())
                self.assertEqual(model_support.main(["render", "--state", scan, "--into", str(Path(d, "daily_report.md"))]), 0, err.getvalue())
            written = Path(d, "daily_report.md").read_text(encoding="utf-8")
            self.assertIn("<!-- leads: grown:2026-11-25T00:00:00Z@%s=" % ("a" * 40), written, "the cells that stay to read are in the report")
            self.assertEqual(len(model_support.start(self.tiny(), written)[1]["grown"]["keys"]), 8)
        # A shallow checkout that has the report's commit and not the table's older one has not read them whole.
        dash, state = model_support.start(self.tiny(), report)
        with mock.patch.object(model_support, "commits_since", lambda *a: []), mock.patch.object(model_support, "lacks", lambda d, c: c == "a" * 40), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")):
            model_support.find_leads(dash, state, repo_dir="/a/checkout", listing=lambda url, retries=0: [], pull_of=self.github({}))
        self.assertEqual(("grown" in state, len(state["notes"])), (True, 1))

    def test_another_commit_of_a_repository_the_framework_pins_is_a_lead_for_what_is_kept_there(self):
        """A feature kept in another repository is as the commit of it that the framework pins. The framework's own
        commits say nothing of what that repository got or lost between two pins: when the pin moves, every cell
        of the feature is to read again, the supported ones too."""
        pinned = json.loads(json.dumps(self.TINY))
        pinned["pins"] = {"mono": {"file": "python/pyproject_other.toml", "match": "o/mono\\.git@([0-9a-f]{40})"}}
        store = model_support.Dashboard(pinned)
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "a",
                   "GIT_COMMITTER_EMAIL": "a@example.com"}
            run = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, text=True, env=env).stdout.strip()  # noqa: E731
            run("init", "-q", "-b", "main")
            pin = Path(d, "python", "pyproject_other.toml")
            pin.parent.mkdir()
            for sha in ("b" * 40, "c" * 40):
                pin.write_text('deps = ["mono @ git+https://github.com/o/mono.git@%s"]\n' % sha)
                run("add", "-A")
                run("commit", "-q", "-m", "[Chore] deps: bump the plugin")
            self.assertEqual(model_support.pinned(d, store.pins["mono"]), "c" * 40)
            dash, state = model_support.start(store)
            dash.as_of["commits"]["o/fw"] = run("rev-parse", "HEAD~1")
            with mock.patch.object(model_support, "now", lambda: "2026-11-29T07:00:00Z"):
                model_support.find_leads(dash, state, repo_dir=d, github=False)
            self.assertEqual([(l["kind"], l["ref"], l["range"], ["_".join((c["model"], c["platform"], c["feature"])) for c in l["cells"]])
                              for l in state["leads"]],
                             [("pin", "pin:mono", ["b" * 40, "c" * 40], ["kimi_amd_mono", "glm_amd_mono"])],
                             "the cells of the feature kept there, the supported one and the empty one; not those it does not apply to")
            self.assertEqual(dash.as_of["commits"]["o/mono"], "c" * 40, "the dashboard is as of the commit that is pinned now")
            self.assertIn("  L1   pin: the commit of o/mono that o/fw pins  now cccccccccc, where the dashboard was read at bbbbbbbbbb\n"
                          "         compare https://github.com/o/mono/compare/bbbbbbbbbb...cccccccccc\n"
                          "         pinned in python/pyproject_other.toml\n"
                          "         AMD monokernel · Kimi-K3.1 · AMD (now: mono#3)\n", model_support.worklist(dash, state))
            # Decided like a check, cell by cell; what is left goes on with the two commits, and comes back for those cells.
            model_support.set_cell(dash, state, "kimi", "amd", "mono", "mono#3", "its spec is still registered at the new commit",
                                   github=False, leads=["L1"])
            block = model_support.render(state, dash)
            self.assertIn("<!-- leads: pin:mono@%s,%s=glm/amd/mono -->" % ("b" * 40, "c" * 40), block)
            self.assertIn("o/mono=%s " % ("c" * 40), block.splitlines()[0] + " ")
            again, s2 = model_support.start(store, "# r\n\n%s\n" % block)
            model_support.find_leads(again, s2, repo_dir=d, github=False)
            self.assertEqual([(l["ref"], l["range"], [c["model"] for c in l["cells"]], l["title"]) for l in s2["leads"]],
                             [("pin:mono", ["b" * 40, "c" * 40], ["glm"],
                               "pinned before this scan, and no scan has read it since: cccccccccc, where the dashboard was read at bbbbbbbbbb")],
                             "the same pin is no news, and the lead nobody decided is carried")
            # The pin moves again before anyone read the first move: one lead, with each step. The cell a reader
            # decided at the commit before is to read again, and what it is compared with is that commit.
            pin.write_text('deps = ["mono @ git+https://github.com/o/mono.git@%s"]\n' % ("d" * 40))
            run("commit", "-q", "-am", "[Chore] deps: bump the plugin again")
            third, s3 = model_support.start(store, "# r\n\n%s\n" % block)
            model_support.find_leads(third, s3, repo_dir=d, github=False)
            self.assertEqual([(l["ref"], l["range"], sorted(c["model"] for c in l["cells"])) for l in s3["leads"]],
                             [("pin:mono", ["b" * 40, "c" * 40, "d" * 40], ["glm", "kimi"])])
            self.assertEqual((s3["leads"][0]["compare"], s3["leads"][0]["title"]),
                             (["https://github.com/o/mono/compare/bbbbbbbbbb...cccccccccc", "https://github.com/o/mono/compare/cccccccccc...dddddddddd"],
                              "now dddddddddd, where the dashboard was read at bbbbbbbbbb, by way of cccccccccc"))
            self.assertIn("compare/cccccccccc...dddddddddd", s3["leads"][0]["url"])
            # It goes back where it was: from the first commit to the last there is nothing to compare, and the step
            # back is what took from the cell that was decided at the step before.
            pin.write_text('deps = ["mono @ git+https://github.com/o/mono.git@%s"]\n' % ("b" * 40))
            run("commit", "-q", "-am", "[Chore] deps: back to the plugin as it was")
            back, s4 = model_support.start(store, "# r\n\n%s\n" % block)
            model_support.find_leads(back, s4, repo_dir=d, github=False)
            self.assertEqual((s4["leads"][0]["range"], s4["leads"][0]["compare"], sorted(c["model"] for c in s4["leads"][0]["cells"])),
                             (["b" * 40, "c" * 40, "b" * 40], ["https://github.com/o/mono/compare/bbbbbbbbbb...cccccccccc",
                                                             "https://github.com/o/mono/compare/cccccccccc...bbbbbbbbbb"], ["glm", "kimi"]))
            self.assertIn("<!-- leads: pin:mono@%s,%s,%s=" % ("b" * 40, "c" * 40, "b" * 40), model_support.render(s4, back))
            many = model_support.pin_lead(back, "mono", ["%x" % n * 40 for n in range(1, 10)])
            self.assertEqual([c[0] for c in many["range"]], ["1", "5", "6", "7", "8", "9"], "the commit it was read at, and the last pins")
            self.assertEqual(model_support.pin_lead(back, "mono", ["b" * 40, "b" * 40, "c" * 40, ])["compare"],
                             ["https://github.com/o/mono/compare/bbbbbbbbbb...cccccccccc"], "a step that changes nothing is none to compare")
            self.assertEqual(model_support.pin_lead(back, "mono", ["", "c" * 40])["compare"], [], "nor one from no commit")
            # Where the pin cannot be read any more (the file moved, or pins it in other words), that is said: it is
            # not a pin that did not move.
            run("rm", "-q", "python/pyproject_other.toml")
            run("commit", "-q", "-m", "[Chore] deps: move the pins")
            gone, s5 = model_support.start(store, "# r\n\n%s\n" % block)
            read_at, read_up_to = gone.as_of.get("commits_at"), gone.as_of["commits"].get("o/fw")
            model_support.find_leads(gone, s5, repo_dir=d, github=False, at="2026-12-01T00:00:00Z")
            self.assertEqual((gone.as_of["commits"]["o/mono"], [n for n in s5["notes"] if "could not be read" in n]),
                             ("c" * 40, ["Where main pins o/mono could not be read (python/pyproject_other.toml, as `pins` in the table has it): "
                                         "the cells of the features kept there are as of cccccccccc, and whether main still pins that commit "
                                         "is to check."]))
            # Nor was the checkout then read for all the dashboard needs: what the plugin got or lost is not looked
            # at. The commits stay as of where they were read before, which is what a scan's refresh ends with exit 4
            # for, where a pin that was read moves them on.
            self.assertEqual((gone.as_of.get("commits_at"), gone.as_of["commits"].get("o/fw")), (read_at, read_up_to))
            self.assertEqual(back.as_of.get("commits_at") == read_at, False, "a pin that was read: the commits are as of this reading")
            store_file, state_file = Path(d, "store.json"), Path(d, "model_support.json")
            store_file.write_text(json.dumps(pinned), encoding="utf-8")
            with mock.patch.object(model_support, "get_pull", side_effect=self.github({n: self.pull(n) for n in (14, 20, 21)} | {13: self.pull(13, "closed")})), \
                    mock.patch.object(model_support, "opened_since", return_value=([], True)), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                rc = model_support.main(["refresh", "--store", str(store_file), "--repo-dir", d, "--out", str(state_file)])
            self.assertEqual(rc, 4, err.getvalue())
            self.assertIn("NOT COMPLETE: The framework's checkout could not be read for all the dashboard needs", err.getvalue())
            self.assertIn("Where main pins o/mono could not be read", err.getvalue())
        # A pull request of that repository that merges is not in the commit main pins by merging: it counts as in a
        # pull request until a reader, who has the pin to read, writes it as there.
        dash, state = model_support.start(model_support.Dashboard({**pinned, "cells": {**pinned["cells"], "glm": {
            **pinned["cells"]["glm"], "amd": {"sp": ["✗"], "mono": ["✗", "open mono#4"]}}}}))
        merged = {"number": 4, "title": "t", "state": "merged", "base": "", "branch": "main", "at": "2026-11-28"}
        model_support.refresh_pulls(dash, state, self.github({4: merged, 20: self.pull(20, "draft"), 21: self.pull(21), 14: self.pull(14, base="miles"),
                                                              13: self.pull(13, "closed")}))
        self.assertEqual((self.text(dash, "glm_amd_mono"), model_support.status(dash.cell(("glm", "amd", "mono")))),
                         ("✗; merged mono#4 into main", "pending"))
        self.assertEqual([(e["ref"], e["why"], e["confirm"]) for e in state["log"]],
                         [("mono#4", "merged into main 2026-11-28, not yet in the commit main pins", True)])
        self.assertEqual(model_support.read_report(model_support.render(state, dash), store)["cells"][("glm", "amd", "mono")],
                         dash.cell(("glm", "amd", "mono")), "it reads back so")
        got = model_support.set_cell(dash, state, "glm", "amd", "mono", "mono#4", "the pinned commit has its spec", fetch=self.github({4: merged}))
        self.assertEqual((got["cell"], got["status"], got["notes"]), ("mono#4", "supported", []), "a reader's word that the pinned commit has it")
        got = model_support.set_cell(dash, state, "kimi", "amd", "mono", "mono#3; open mono#4", "a follow-up", fetch=self.github({
            4: merged, 3: {**merged, "number": 3}}))
        self.assertEqual((got["cell"], got["notes"]), ("mono#3; merged mono#4 into main", ["mono#4 is merged on GitHub: written as `merged mono#4 into main`"]))
        # The framework's own pull request is on main when it merged into main, and `into main` says nothing of it.
        self.assertEqual(model_support.cell_text(model_support.parse_cell("merged #5 into main; merged mono#6 into main", store.repos)),
                         "#5; merged mono#6 into main")
        # A table says where the pin is, for a repository it has beside the framework's.
        for bad in ({"": {"file": "f", "match": "(x)"}}, {"other": {"file": "f", "match": "(x)"}}, {"mono": {"file": "f", "match": "x"}}):
            with self.assertRaises(model_support.Unreadable, msg=bad):
                model_support.Dashboard({**json.loads(json.dumps(self.TINY)), "pins": bad})
        real = model_support.load_store()
        self.assertEqual(sorted(real.pins), ["mono"])
        self.assertEqual(re.search(real.pins["mono"]["match"], '"sgl-amd-mono @ git+https://github.com/sgl-project/sgl-amd-mono.git@%s",' % ("4" * 40)).group(1), "4" * 40)

    def test_a_number_that_is_no_pull_request_is_not_written_into_a_cell(self):
        """Nothing reads a merged entry again. An issue's number, or a slip of the hand, written as #n would count
        as supported in every report from then on: GitHub says it is no pull request, and the cell is not set."""
        dash, state = model_support.start(self.tiny())
        gone = model_support.urllib.error.HTTPError("https://api.github.com", 410, "Gone", {}, None)
        for fetch, code in ((self.github({}), 404), (self.github({999: gone}), 410)):
            with self.assertRaisesRegex(model_support.Unreadable, r"o/fw#999 is no pull request on GitHub \(HTTP %d\): check the number" % code):
                model_support.set_cell(dash, state, "glm", "amd", "pd", "#999", "its test passes", fetch=fetch)
        self.assertEqual((self.text(dash, "glm_amd_pd"), state["log"], state["pulls"]), ("", [], {}), "nothing of it is kept")
        # GitHub that does not answer is another matter: the cell is kept as written, and says so.
        busy = model_support.urllib.error.HTTPError("https://api.github.com", 503, "Unavailable", {}, None)
        got = model_support.set_cell(dash, state, "glm", "amd", "pd", "open #999", "its test passes", fetch=self.github({999: busy}))
        self.assertEqual((got["cell"], got["notes"]), ("open #999", ["GitHub could not be read for o/fw#999 (HTTP 503): it is kept as written"]))
        self.assertEqual(model_support.set_cell(dash, state, "glm", "amd", "pd", "#999", "read on main", github=False)["cell"], "#999",
                         "and the reader's word stands where GitHub is not asked")

    def test_one_command_at_a_time_on_a_scans_dashboard(self):
        """A command reads the scan's dashboard, changes what it read and writes it whole. A scout that sends its
        decisions at once would have each write what the others had not read yet: cells and leads gone without a
        word. A command waits for the one before it."""
        import fcntl
        script = str(Path(model_support.__file__))
        with tempfile.TemporaryDirectory() as d:
            store, state = Path(d, "store.json"), str(Path(d, "s.json"))
            store.write_text(json.dumps(self.TINY), encoding="utf-8")
            done = subprocess.run([sys.executable, script, "refresh", "--store", str(store), "--no-github", "--out", state],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)

            def setting(model, platform, feature, cell):
                return subprocess.Popen([sys.executable, script, "set", "--state", state, "--model", model, "--platform", platform,
                                         "--feature", feature, "--cell", cell, "--why", "read on main", "--no-github"],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            # While one holds the dashboard, another waits, and then goes on from what the first wrote.
            with open(state + ".lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                waiting = setting("glm", "amd", "pd", "open #50")
                with self.assertRaises(subprocess.TimeoutExpired, msg="it did not wait for the dashboard"):
                    waiting.wait(timeout=1)
                dash, s = model_support.read_state(state)
                model_support.set_cell(dash, s, "kimi", "amd", "pd", "open #20", "ready for review", github=False)
                model_support.write_state(state, dash, s)
                fcntl.flock(lock, fcntl.LOCK_UN)
            _out, err = waiting.communicate(timeout=60)
            self.assertEqual(waiting.returncode, 0, err)
            dash, s = model_support.read_state(state)
            self.assertEqual((self.text(dash, "glm_amd_pd"), self.text(dash, "kimi_amd_pd"), len(s["log"])), ("open #50", "open #20", 2),
                             "neither decision is lost")
            # Many at once, as a scout sends them: each is in the record, and the file is whole.
            cells = [(m, p, f) for m in ("kimi", "glm") for p in ("nvidia", "amd") for f in ("pd", "sp")]
            running = [setting(m, p, f, "closed #%d" % (900 + n)) for n, (m, p, f) in enumerate(cells)]
            for proc in running:
                _out, err = proc.communicate(timeout=60)
                self.assertEqual(proc.returncode, 0, err)
            dash, s = model_support.read_state(state)
            self.assertEqual([self.text(dash, "_".join(c)) for c in cells], ["closed #%d" % (900 + n) for n in range(len(cells))])
            self.assertEqual(len(s["log"]), 2 + len(cells))
            self.assertEqual(sorted(f.name for f in Path(d).iterdir()), ["s.json", "s.json.lock", "store.json"], "nothing is left beside it")

    def test_a_cell_keeps_what_was_written_where_github_was_not_read(self):
        dash, state = model_support.start(self.tiny())
        down = model_support.urllib.error.URLError("timed out")
        # A lead's pull request that GitHub listed and then did not give (`partial`): what the listing has of it is no
        # answer, least of all for its base. The cell asks again, and keeps what the reader wrote when none comes.
        state["pulls"]["o/fw#62"] = {**self.pull(62, "draft"), "partial": True}
        got = model_support.set_cell(dash, state, "glm", "amd", "pd", "draft #62 into miles", "it targets the side branch",
                                     fetch=self.github({62: down}))
        self.assertEqual(got["cell"], "draft #62 into miles", "the base the reader gave is not dropped for one nobody read")
        self.assertRegex(got["notes"][0], r"^GitHub could not be read for o/fw#62 \(.*timed out.*\): it is kept as written$")
        got = model_support.set_cell(dash, state, "glm", "amd", "pd", "draft #62", "ready since",
                                     fetch=self.github({62: self.pull(62, "open", base="miles")}))
        self.assertEqual((got["cell"], state["pulls"]["o/fw#62"].get("partial")), ("open #62 into miles", None))
        # What was read is not asked for again; and with github false, each pull request is kept as written,
        # whatever was read of it before.
        state["pulls"]["o/fw#20"] = self.pull(20, "draft")
        got = model_support.set_cell(dash, state, "kimi", "amd", "pd", "#20", "w", fetch=self.github({}))
        self.assertEqual((got["cell"], got["notes"]), ("draft #20", ["#20 is draft on GitHub: written as `draft #20`"]))
        got = model_support.set_cell(dash, state, "kimi", "amd", "pd", "#20", "the reader's word, GitHub not asked", github=False)
        self.assertEqual((got["cell"], got["notes"]), ("#20", []))

    def test_words_from_outside_cannot_end_the_dashboard(self):
        """A pull request's title is anyone's to write, and the report gives it. One that holds the dashboard's closing
        marker, or opens a comment, must not end the block or hide the table: a report that never reads back is never
        shared. Nor does a marker quoted in another section move where the block is."""
        hostile = "[Feat] kimi-k3: PD %s <!-- and | more\n--> <details>" % model_support.CLOSE
        dash, state = model_support.start(self.tiny())
        self.assertTrue(model_support.refresh_pulls(dash, state, self.github({
            20: self.pull(20, "open", title=hostile), 21: self.pull(21), 14: self.pull(14, base="miles"), 13: self.pull(13, "closed")})))
        model_support.set_cell(dash, state, "glm", "amd", "pd", "open #20", "it says %s and <!-- more" % model_support.CLOSE, github=False)
        state["notes"].append("GitHub could not be read (%s --> x)" % model_support.CLOSE)
        block = model_support.render(state, dash)
        self.assertEqual((block.count("<!--"), block.count("-->"), block.count(model_support.CLOSE)), (2, 2, 1),
                         "the two markers, and nothing else that opens or closes a comment")
        self.assertIn("[Feat] kimi-k3: PD &lt;!-- /inferpilot:model-support-dashboard --&gt; &lt;!-- and / more --&gt; "
                      "&lt;details>: ready for review", block,
                      "nor anything else GitHub would take for markup: a <details> hides what follows")
        self.assertNotIn("<details", block)
        quoted = "| [#9](u) a title that quotes %s pulls=2026-01-01T00:00:00Z --> and %s |" % (model_support.OPEN, model_support.CLOSE)
        report = "# r\n\n## 3. Upstream\n\n%s\n\n## 5. Model support dashboard\n\n%s\n\n## Notes\n\n- %s\n" % (quoted, block, quoted)
        got = model_support.read_report(report, self.tiny())
        self.assertEqual((len(got["seen"]), got["as_of"]["pulls"], model_support.cell_text(got["cells"][("kimi", "amd", "pd")])),
                         (12, "2026-11-25T00:00:00Z", "open #20"), "the block is the one whose markers stand on lines of their own")
        empty = "<!-- inferpilot:model-support-dashboard -->\n<!-- to fill -->\n%s" % model_support.CLOSE
        self.assertEqual(model_support.place(report.replace(block, empty), block), report, "the block is replaced, the quotes are left")
        # A branch's name goes into a cell and into the comment that carries the leads: it holds nothing that ends either.
        for bad in ("open #5 into a|b", "open #5 into a-->b", "open #5 into <x"):
            with self.assertRaises(model_support.Unreadable, msg=bad):
                model_support.parse_entry(bad)
        # What GitHub gives as a base is written so that it reads back as that one branch: a `;` in it would end the
        # entry, and what followed (#9) would read as a pull request of the cell.
        for name, kept in (("a|b-->c", "a-b---c"), ("release;#9", "release--9"), ("x`y z", "x-y-z"), ("feat/v1.2_a+b", "feat/v1.2_a+b")):
            odd = model_support.pull_state({"number": 5, "state": "open", "base": {"ref": name, "repo": {"default_branch": "main"}}})
            self.assertEqual(odd["base"], kept)
            self.assertEqual(model_support.cell_text(model_support.parse_cell("open #5 into %s" % kept)), "open #5 into %s" % kept)
        # Which branch is a repository's default is GitHub's to say. A name is not: a side branch called master, in
        # a repository whose default is main, is a side branch, and what merged into it is not on main.
        side = model_support.pull_state({"number": 5, "merged_at": "2026-11-29T00:00:00Z", "state": "closed",
                                         "base": {"ref": "master", "repo": {"default_branch": "main"}}})
        entry = model_support.as_github_has_it({"kind": "open", "repo": "", "number": 5}, side)
        self.assertEqual((side["base"], model_support.entry_text(entry)), ("master", "merged #5 into master"))
        self.assertEqual(model_support.status(model_support.parse_cell("merged #5 into master")), "pending")
        own = model_support.pull_state({"number": 5, "state": "open", "base": {"ref": "master", "repo": {"default_branch": "master"}}})
        self.assertEqual(own["base"], "", "the default branch of a repository that calls it master")

    def test_a_scan_goes_on_from_the_newest_dashboard_among_the_reports_it_is_given(self):
        """A scan whose Dispatch failed leaves a partial report, its dashboard not filled in, and it is the newest
        one in its container. The scan after it must not go back to the repository's table, and lose every cell and
        lead decided since, while another report has the dashboard: one of an earlier scan here, or one shared.
        Which of them is the newest is the dashboards' to say, by the time each was read, not the order they are
        given in."""
        store = self.tiny()
        earlier, s = model_support.start(self.tiny(kimi_amd_pd="open #20"))
        earlier.as_of = {"pulls": "2026-11-28T06:00:00Z", "commits": {"o/fw": "c" * 40}}
        s["leads"] = [{"id": "L1", "kind": "opened", "ref": "#70", "as": "open #70", "title": "t", "date": "", "url": "",
                       "cells": [{"model": "glm", "platform": "amd", "feature": "sp", "cell": "✗"}]}]
        good = "# InferPilot daily report 2026-11-28\n\n" + model_support.render(s, earlier)
        partial = (Path(__file__).resolve().parent.parent / "templates" / "daily_report.md").read_text(encoding="utf-8")
        before = "# a report from before the dashboard\n"
        older_d, s_older = model_support.start(self.tiny(kimi_amd_pd="closed #20"))
        older_d.as_of = {"pulls": "2026-11-26T06:00:00Z", "commits": {"o/fw": "c" * 40}}
        older = "# InferPilot daily report 2026-11-26\n\n" + model_support.render(s_older, older_d)
        to_come = good.replace("pulls=2026-11-28T06:00:00Z", "pulls=2099-01-01T00:00:00Z")
        self.assertNotEqual(to_come, good)
        for reports, started, cell, notes in (
                ([partial, good], "an earlier report", "open #20", ["carries no dashboard that reads (its model support dashboard is not"]),
                ([before, partial, good], "an earlier report", "open #20", ["The previous report carries no dashboard: this"]),
                (["", good], "an earlier report", "open #20", ["The previous report carries no dashboard: this"]),
                ([good, partial], "the previous report", "open #20", []),
                # of two that read, the newer one, wherever it stands; of the same one twice, the one given first
                ([partial, older, good], "an earlier report", "open #20", ["carries no dashboard that reads ("]),
                ([partial, good, older], "an earlier report", "open #20", ["carries no dashboard that reads ("]),
                ([good, older], "the previous report", "open #20", []),
                ([older, good], "an earlier report", "open #20", ["The previous report has an older dashboard than another report: this"]),
                ([good, good], "the previous report", "open #20", []),
                # one from a time that has not come is no dashboard to go on from: no pull request would be listed until then
                ([to_come, older], "an earlier report", "closed #20", ["a time that has not come"]),
                ([older, to_come], "the previous report", "closed #20", []),
                ([to_come], "the repository's table", "draft #20", ["could not be read (its model support dashboard says it was read at 2099"]),
                ([partial, before], "the repository's table", "draft #20", ["could not be read (its model support dashboard is not"]),
                ([before], "the repository's table", "draft #20", []), ([], "the repository's table", "draft #20", [])):
            dash, state = model_support.start(store, reports)
            self.assertEqual((state["base_from"], self.text(dash, "kimi_amd_pd"), len(state["notes"])), (started, cell, len(notes)),
                             (reports and [r[:40] for r in reports], state["notes"]))
            for said, note in zip(notes, state["notes"]):
                self.assertIn(said, note)
        dash, state = model_support.start(store, [partial, good])
        self.assertEqual((state["carried"], dash.as_of["pulls"], dash.as_of["commits"]["o/fw"]),
                         ({"open #70": [("glm", "amd", "sp")]}, "2026-11-28T06:00:00Z", "c" * 40),
                         "its cells, its leads, and the time and the commit it was read at")
        self.assertIn("this one goes on from the newest dashboard among the other reports it was given, read 2026-11-28 06:00 UTC.",
                      state["notes"][0])
        block = model_support.render(state, dash)
        self.assertIn("**Progress since 2026-11-28 06:00 UTC (an earlier report):** no cell changed.", block)
        self.assertEqual(model_support.summary(state, dash)["since"], "an earlier report of 2026-11-28")
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("store.json", json.dumps(self.TINY)), ("partial.md", partial), ("good.md", good)):
                Path(d, name).write_text(text, encoding="utf-8")
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                rc = model_support.main(["refresh", "--store", str(Path(d, "store.json")), "--no-github", "--out", str(Path(d, "s.json")),
                                         "--previous", str(Path(d, "partial.md")), str(Path(d, "missing.md")), str(Path(d, "good.md"))])
            self.assertEqual(rc, 0)
            self.assertIn("model support dashboard: from an earlier report (pull requests as of 2026-11-28 06:00 UTC)", out.getvalue())
            self.assertIn("note     The previous report carries no dashboard that reads", out.getvalue())

    def test_the_commits_are_read_since_they_were_last_read(self):
        """A scan without a checkout reads the pull requests and no commit. The time the pull requests were read
        moves on, the time the commits were read does not: a later checkout that lacks the commit the dashboard was
        read up to is read since that older time, or what merged in between would never be looked at."""
        pulls = self.github({20: self.pull(20, "draft"), 21: self.pull(21), 14: self.pull(14, base="miles"), 13: self.pull(13, "closed")})
        nothing = lambda url, retries=0: []  # noqa: E731
        with mock.patch.object(model_support, "get_pull", pulls), mock.patch.object(model_support.gh, "request", nothing), \
                mock.patch.object(model_support, "now", lambda: "2026-11-28T07:00:00Z"):
            dash, state = model_support.refresh(self.tiny())
        self.assertEqual((dash.as_of["pulls"], dash.as_of["commits_at"], dash.as_of["commits"]["o/fw"]),
                         ("2026-11-28T07:00:00Z", "2026-11-25T00:00:00Z", "a" * 40))
        block = model_support.render(state, dash)
        marker = "%s pulls=2026-11-28T07:00:00Z commits_at=2026-11-25T00:00:00Z cells=12 o/fw=%s " % (model_support.OPEN, "a" * 40)
        self.assertTrue(block.startswith(marker), block[:160])
        self.assertEqual(model_support.read_report(block, self.tiny())["as_of"]["commits_at"], "2026-11-25T00:00:00Z")
        asked = []

        def commits_since(repo_dir, commit, since):
            asked.append((commit, since))
            return []

        with mock.patch.object(model_support, "get_pull", pulls), mock.patch.object(model_support.gh, "request", nothing), \
                mock.patch.object(model_support, "commits_since", commits_since), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="d" * 40 + "\n")), \
                mock.patch.object(model_support, "now", lambda: "2026-11-29T07:00:00Z"):
            again, s2 = model_support.refresh(self.tiny(), "# report\n\n" + block, repo_dir="/a/checkout")
        self.assertEqual(asked, [("a" * 40, "2026-11-25T00:00:00Z")], "not since the pull requests were read, on the 28th")
        self.assertEqual((again.as_of["pulls"], again.as_of["commits_at"], again.as_of["commits"]["o/fw"]),
                         ("2026-11-29T07:00:00Z", "2026-11-29T07:00:00Z", "d" * 40))
        self.assertNotIn("commits_at=", model_support.render(s2, again).splitlines()[0], "one time, written once")
        # A report that could not read GitHub read its commits all the same: the two times part the other way.
        with mock.patch.object(model_support, "commits_since", lambda *a: []), \
                mock.patch.object(model_support, "git", lambda *a: mock.Mock(returncode=0, stdout="e" * 40 + "\n")), \
                mock.patch.object(model_support, "now", lambda: "2026-11-30T07:00:00Z"):
            offline, s3 = model_support.refresh(self.tiny(), repo_dir="/a/checkout", github=False)
        made_offline = model_support.render(s3, offline)
        self.assertIn(" pulls=2026-11-25T00:00:00Z commits_at=2026-11-30T07:00:00Z at=2026-11-30T07:00:00Z cells=12 o/fw=%s " % ("e" * 40),
                      made_offline, "when the scan made it, where that is not when its pull requests were read")
        self.assertNotIn(" at=", model_support.render(s2, again).splitlines()[0], "one time, written once")
        self.assertEqual(model_support.read_report(made_offline, self.tiny())["as_of"]["at"], "2026-11-30T07:00:00Z")

    def test_the_newer_dashboard_is_the_one_made_later_whenever_its_pull_requests_were_read(self):
        """A scan that cannot read GitHub leaves the time its pull requests were read at where it was, so that what
        it did not read is read again. It decides cells and leads all the same: of two dashboards with the same
        time for their pull requests, the one its scan made later is the newer, in whatever order they are given."""
        def scan(at, base="", **cells):
            with mock.patch.object(model_support, "now", lambda: at):
                dash, state = model_support.refresh(self.tiny(), base, github=False)
            for key, cell in cells.items():
                m, p, f = key.split("_")
                model_support.set_cell(dash, state, m, p, f, cell, "read on main", github=False)
            return "# r\n\n%s\n" % model_support.render(state, dash)

        first = scan("2026-11-26T07:00:00Z", glm_amd_pd="open #50")
        second = scan("2026-11-27T07:00:00Z", first, glm_amd_pd="#50")
        for report, at in ((first, "2026-11-26T07:00:00Z"), (second, "2026-11-27T07:00:00Z")):
            self.assertEqual(model_support.read_report(report, self.tiny())["as_of"], {
                "pulls": "2026-11-25T00:00:00Z", "commits": {"o/fw": "a" * 40, "o/mono": "b" * 40}, "at": at}, "neither read GitHub")
        partial = "# a scan whose Dispatch failed\n"
        for reports in ([partial, first, second], [partial, second, first], [second, first], [first, second]):
            with mock.patch.object(model_support, "now", lambda: "2026-11-28T07:00:00Z"):
                dash, state = model_support.start(self.tiny(), reports)
            self.assertEqual((self.text(dash, "glm_amd_pd"), dash.as_of["at"], dash.as_of["pulls"]),
                             ("#50", "2026-11-27T07:00:00Z", "2026-11-25T00:00:00Z"), [r[:30] for r in reports])
        # The table was read again after those pull requests were, and before the second scan made its dashboard:
        # that dashboard is the newer one still, with what it decided, though its pull requests are as of before.
        reseeded = self.tiny()
        reseeded.as_of["pulls"] = "2026-11-26T12:00:00Z"
        with mock.patch.object(model_support, "now", lambda: "2026-11-28T07:00:00Z"):
            dash, state = model_support.start(reseeded, [second])
            self.assertEqual((state["base_from"], self.text(dash, "glm_amd_pd"), dash.as_of["pulls"]),
                             ("the previous report", "#50", "2026-11-25T00:00:00Z"), "and its pull requests are read on from where they were")
            dash, state = model_support.start(reseeded, [first])
            self.assertEqual((state["base_from"], self.text(dash, "glm_amd_pd")), ("the repository's table", ""),
                             "one made before the table was read is older than the table")
        # A dashboard made at a time that has not come is none to go on from, though its pull requests were read before.
        with mock.patch.object(model_support, "now", lambda: "2026-11-26T12:00:00Z"):
            dash, state = model_support.start(self.tiny(), [second, first])
        self.assertEqual((self.text(dash, "glm_amd_pd"), state["base_from"]), ("open #50", "an earlier report"))
        self.assertIn("says it was read at 2026-11-27 07:00 UTC, a time that has not come", state["notes"][0])

    def test_the_dashboard_keeps_to_its_share_of_the_report_however_many_cells_change(self):
        """An issue holds 65,536 characters, and the tables are what the next scan goes on from. A scan that changes
        many cells gives them with less of their evidence, and the report still fits: the tables stay whole."""
        dash, state = model_support.start(self.tiny())
        reason = ("the test that runs it on MI355X, " * 11).strip()
        for model, platform, feature, cell in (("kimi", "amd", "pd", "open #20"), ("glm", "amd", "pd", "open #50"),
                                               ("glm", "amd", "sp", "✗; open #51"), ("glm", "nvidia", "sp", "✗; draft #52"),
                                               ("kimi", "nvidia", "sp", "(#11)"), ("kimi", "amd", "sp", "open #21")):
            model_support.set_cell(dash, state, model, platform, feature, cell, reason, github=False)
        state["pulls"]["o/fw#50"] = self.pull(50, "open", title="[Feat] [AMD] glm-5.3: PD on MI355X")
        whole = model_support.render(state, dash)
        self.assertEqual((whole.count(reason), whole.count("[Feat] [AMD] glm-5.3: PD on MI355X"), "more than a report has room" in whole),
                         (6, 1, False))
        with mock.patch.object(model_support, "BLOCK_MAX", len(whole) - 1):
            short = model_support.render(state, dash)
        self.assertIn("| Feature | Model | Platform | Was | Now | Evidence |", short)
        self.assertIn("| PD | GLM-5.3-Flash | AMD | empty | open [#50](%s50) | [#50](%s50) |" % ((self.LINK,) * 2), short)
        self.assertIn("| SP | Kimi-K3.1 | AMD | ✗; open [#21](%s21) | open [#21](%s21) | a reader's decision |" % ((self.LINK,) * 2), short,
                      "a change that names no pull request")
        self.assertEqual((short.count(reason), short.count("glm-5.3: PD on MI355X")), (0, 0), "neither the reasons nor the titles")
        self.assertIn("- 6 cells changed, more than a report has room to give with their evidence: they are given with their pull "
                      "requests alone here", short)
        with mock.patch.object(model_support, "BLOCK_MAX", len(short) - 1):
            named = model_support.render(state, dash)
        self.assertNotIn("| Was | Now |", named)
        self.assertIn("Changed: SP · Kimi-K3.1 · NVIDIA; PD · Kimi-K3.1 · AMD; SP · Kimi-K3.1 · AMD; SP · GLM-5.3-Flash · NVIDIA; "
                      "PD · GLM-5.3-Flash · AMD; SP · GLM-5.3-Flash · AMD.", named)
        self.assertIn("they are given by name, and marked in the tables here", named)
        self.assertTrue(len(named) < len(short) < len(whole))
        with mock.patch.object(model_support, "BLOCK_MAX", len(named) - 1):
            counted = model_support.render(state, dash)
        self.assertNotIn("Changed:", counted)
        self.assertIn("**Progress since 2026-11-25 00:00 UTC (the repository's table):** 6 cells changed.", counted)
        self.assertIn("they are marked in the tables, and not listed here", counted)
        self.assertLess(len(counted), len(named))
        cells = {k: model_support.cell_text(v) for k, v in dash.cells.items()}
        for block in (whole, short, named, counted):
            got = model_support.read_report("# report\n\n" + block, self.tiny())
            self.assertEqual(({k: model_support.cell_text(v) for k, v in got["cells"].items()}, block.count(model_support.NEW + " |")),
                             (cells, 6), "the tables are whole whatever the changes are given with, each changed cell marked")
            self.assertIn("| NVIDIA | 1 (-1) | 2 (+1) | 1 (+1) | 0 (-1) | 0 |", block)
        with mock.patch.object(model_support, "BLOCK_MAX", 10):
            self.assertEqual(model_support.render(state, dash), counted, "what nothing fits in is given at its shortest")
        # The seed's own table with every cell of a platform changed: far more than a scan changes, and it still fits.
        big, s = model_support.start(model_support.load_store())
        for m, p, f in [k for k in big.keys() if k[1] == "amd" and model_support.status(big.cell(k)) != "na"]:
            model_support.set_cell(big, s, m, p, f, "open #99999", reason, github=False)
        self.assertLessEqual(len(model_support.render(s, big)), model_support.BLOCK_MAX)

    def test_a_dashboard_that_was_not_read_whole_is_not_a_scans(self):
        """Every scan makes the dashboard anew from the repository's table, and its report is of all it set out to
        read or there is none. Where GitHub cannot be read for a pull request a cell cites, or for those opened
        since, refresh writes what it has, says what is missing and ends with exit 4, which the scan's retry
        (scripts/retry.py) takes for a step to run again."""
        down = model_support.urllib.error.URLError("down")
        pulls = {n: self.pull(n, "open") for n in (14, 20, 21)}
        pulls[13] = self.pull(13, "closed")

        def run(fetch, listed, *more):
            with tempfile.TemporaryDirectory() as d:
                store, state = str(Path(d, "store.json")), str(Path(d, "model_support.json"))
                Path(store).write_text(json.dumps(self.TINY), encoding="utf-8")
                with mock.patch.object(model_support, "get_pull", side_effect=fetch), \
                        mock.patch.object(model_support, "opened_since", side_effect=listed), \
                        redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                    rc = model_support.main(["refresh", "--store", store, "--out", state, *(m.replace("<tmp>", d) for m in more)])
                return rc, json.loads(Path(state).read_text(encoding="utf-8")), out.getvalue(), err.getvalue()

        whole = lambda repo, since, fetch=None: ([], True)  # noqa: E731
        rc, state, out, err = run(self.github(pulls), whole)
        self.assertEqual((rc, err), (0, ""), "GitHub read for every pull request cited and for those opened since")
        # a pull request a cell cites cannot be read
        rc, state, out, err = run(self.github({**pulls, 21: down}), whole)
        self.assertEqual(rc, 4)
        self.assertIn("model_support: NOT COMPLETE: GitHub could not be read for all the dashboard needs; what it has is in ", err)
        self.assertIn("GitHub could not be read (", err, "with what the dashboard says is missing")
        self.assertIn("model support dashboard: from the repository's table", out, "what it has is written and listed all the same")
        # a pull request a cell cites is not on GitHub: nobody has read the state its cell shows
        rc, state, out, err = run(self.github({n: p for n, p in pulls.items() if n != 13}), whole)
        self.assertEqual(rc, 4)
        self.assertIn("`o/fw#13` is not on GitHub (HTTP 404): its cells keep it as the table has it, which nobody has read", err)
        # the pull requests opened since cannot be listed, or not all of them
        for listed in (mock.Mock(side_effect=down), lambda repo, since, fetch=None: ([], False)):
            self.assertEqual(run(self.github(pulls), listed)[0], 4)
        # one of them, a lead, is listed and then not given: what it is for was not read, and it is named
        opened = [{"number": 62, "title": "[Feat] [AMD] glm-5.3-flash: PD on MI355X", "draft": True, "created_at": "2026-11-28T01:00:00Z",
                   "pull_request": {}}]
        listed = lambda repo, since, fetch=None: (opened if repo == "o/fw" else [], True)  # noqa: E731
        rc, state, out, err = run(self.github({**pulls, 62: down}), listed)
        self.assertEqual((rc, [l["as"] for l in state["leads"]]), (4, ["draft #62"]), "the lead stands as the listing has it")
        self.assertIn("NOT COMPLETE: GitHub could not be read for all the dashboard needs", err)
        self.assertIn("GitHub could not be read (<urlopen error down>) for `o/fw#62`, opened since 2026-11-25 00:00 UTC", err)
        self.assertEqual(run(self.github({**pulls, 62: self.pull(62, "draft")}), listed)[0], 0)
        # the checkout it was given for the commits merged since is none that can be read
        rc, state, out, err = run(self.github(pulls), whole, "--repo-dir", "<tmp>")
        self.assertEqual(rc, 4)
        self.assertIn("model_support: NOT COMPLETE: The framework's checkout could not be read for all the dashboard needs", err)
        # or one that does not go back to the commit the table was read at: the commits after it cannot be listed,
        # and those dated since its time are not all that were merged since
        if shutil.which("git"):
            with tempfile.TemporaryDirectory() as checkout:
                for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                                              "commit", "-q", "--allow-empty", "-m", "another history"]):
                    subprocess.run(["git", "-C", checkout, *args], check=True, capture_output=True)
                rc, state, out, err = run(self.github(pulls), whole, "--repo-dir", checkout)
            self.assertEqual(rc, 4)
            self.assertIn("NOT COMPLETE: The framework's checkout could not be read for all the dashboard needs", err)
            self.assertIn("What the framework's checkout is at does not go back to the commit the dashboard was read up to (aaaaaaaaaa)", err)
        # Read on purpose without GitHub, it is whole as far as it was asked.
        rc, state, out, err = run(self.github({}), mock.Mock(side_effect=down), "--no-github")
        self.assertEqual((rc, "NOT COMPLETE" in err), (0, False))

    def test_the_commands(self):
        template = (Path(__file__).resolve().parent.parent / "templates" / "daily_report.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as d:
            store, state, report = (str(Path(d, n)) for n in ("store.json", "model_support.json", "daily_report.md"))
            Path(store).write_text(json.dumps(self.TINY), encoding="utf-8")
            Path(report).write_text(template, encoding="utf-8")

            def run(*argv):
                with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                    rc = model_support.main(list(argv))
                return rc, out.getvalue(), err.getvalue()

            rc, out, err = run("refresh", "--store", store, "--previous", str(Path(d, "no_previous.md")), "--no-github", "--out", state)
            self.assertEqual(rc, 0, err)
            self.assertIn("model support dashboard: from the repository's table (pull requests as of 2026-11-25 00:00 UTC); 0 cells changed", out)
            rc, out, err = run("set", "--state", state, "--model", "Kimi-K3.1", "--platform", "AMD", "--feature", "PD", "--cell",
                               "open #20", "--why", "ready for review | it says", "--no-github")
            self.assertEqual((rc, json.loads(out)["cell"], json.loads(out)["was"]), (0, "open #20", "draft #20"), err)
            self.assertEqual(run("set", "--state", state, "--model", "Qwen", "--platform", "AMD", "--feature", "PD", "--cell", "#1",
                                 "--why", "w", "--no-github")[0::2][0], 2, "a model the dashboard does not have")
            rc, out, err = run("set", "--state", state, "--model", "kimi", "--platform", "amd", "--feature", "pd", "--cell", "soon",
                               "--why", "w", "--no-github")
            self.assertEqual(rc, 2)
            self.assertIn("is no entry of a cell", err)
            self.assertEqual(run("skip", "--state", state, "--lead", "L1", "--why", "w")[0], 2, "no such lead")
            # Into the report, in place of the template's block; the report then reads back, and may be shared.
            self.assertEqual(run("check", report, "--store", store)[0], 7)
            rc, out, err = run("render", "--state", state, "--into", report)
            self.assertEqual((rc, json.loads(out)["changed"], json.loads(out)["counts"]["amd"]["pending"]), (0, 1, 2), err)
            self.assertEqual(json.loads(out)["since"], "the repository's table of 2026-11-25",
                             "what the Summary's line says they changed since")
            written = Path(report).read_text(encoding="utf-8")
            self.assertEqual(written.count(model_support.OPEN), 1)
            self.assertIn("## 5. Model support dashboard\n\n%s pulls=" % model_support.OPEN, written)
            self.assertIn("| PD | Kimi-K3.1 | AMD | draft [#20](%s20) | open [#20](%s20) | [#20](%s20); ready for review / it says |"
                          % ((self.LINK,) * 3), written, "a | in the reason ends no cell")
            self.assertTrue(written.rstrip().endswith("a log that could not be read, a source that was left out. -->"), "the rest is left as it was")
            self.assertEqual(run("render", "--state", state, "--into", report)[0], 0)
            self.assertEqual(Path(report).read_text(encoding="utf-8"), written, "written again, it is the same")
            rc, out, err = run("check", report, "--store", store)
            self.assertEqual((rc, json.loads(out)), (0, {"pulls": "2026-11-25T00:00:00Z", "cells": 12, "leads": 0}), err)
            block = model_support.BLOCK.search(written).group(0)
            self.assertEqual(run("render", "--state", state)[1].strip(), block, "printed without --into")
            # A report that lost the block gets its dashboard all the same: under its heading, before the Notes, or last.
            for lost, want in (
                    ("# r\n\n## 4. Suggested tasks\n\nt\n\n## 5. Model support dashboard\n\nthe table, by hand\n\n## Notes\n\nn\n",
                     "# r\n\n## 4. Suggested tasks\n\nt\n\n## 5. Model support dashboard\n\n%s\n\n## Notes\n\nn\n" % block),
                    ("# r\n\n## 4. Suggested tasks\n\nt\n\n## Notes\n\nn\n",
                     "# r\n\n## 4. Suggested tasks\n\nt\n\n## 5. Model support dashboard\n\n%s\n\n## Notes\n\nn\n" % block),
                    ("# r\n\n## 4. Suggested tasks\n\nt\n", "# r\n\n## 4. Suggested tasks\n\nt\n\n## 5. Model support dashboard\n\n%s\n\n" % block)):
                Path(report).write_text(lost, encoding="utf-8")
                self.assertEqual(run("render", "--state", state, "--into", report)[0], 0)
                self.assertEqual(Path(report).read_text(encoding="utf-8"), want)
                self.assertEqual(run("check", report, "--store", store)[0], 0)
            # The repository's file is edited by hand only, and save writes it again as it is kept. No scan writes it:
            # the dashboard is kept in the daily reports, so save takes no scan's dashboard.
            self.assertEqual(run("save", "--store", store)[0], 0)
            self.assertEqual(Path(store).read_text(encoding="utf-8"), model_support.store_text(model_support.Dashboard(self.TINY)))
            with self.assertRaises(SystemExit, msg="a scan's dashboard is not written to the repository's file"):
                run("save", "--state", state, "--store", store)
            self.assertEqual(Path(store).read_text(encoding="utf-8"), model_support.store_text(model_support.Dashboard(self.TINY)))
            self.assertEqual(run("render", "--state", str(Path(d, "nothing.json")))[0], 1)

    def test_a_dashboard_that_cannot_be_read_says_why(self):
        for change, said in ((lambda d: d.update(schema=2), "schema 2"), (lambda d: d["repos"].pop(""), "no framework repository"),
                             (lambda d: d["groups"][0]["features"].pop(), "exactly one group"),
                             (lambda d: d["models"].append(dict(d["models"][0])), "an id and a name of its own"),
                             (lambda d: d["cells"]["kimi"].update(intel={"pd": ["#1"]}), "which it does not define"),
                             (lambda d: d["cells"]["kimi"]["amd"].update(pd=["✗", "#1"]), "cannot both hold"),
                             (lambda d: d["features"][0].update(repo="elsewhere"), "a repository the dashboard does not have"),
                             (lambda d: d.pop("as_of"), "KeyError")):
            d = json.loads(json.dumps(self.TINY))
            change(d)
            with self.assertRaises(model_support.Unreadable) as e:
                model_support.Dashboard(d, "the store")
            self.assertIn(said, str(e.exception))
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp, "store.json")
            bad.write_text("{")
            self.assertIn("cannot be read", model_support.problem("a report", bad), "a report is not shared on a store nobody can read")

    def test_the_section_is_public_and_takes_what_the_report_leaves_it(self):
        block = dashboard()
        self.assertEqual((daily_report.leaks(block), daily_report.untitled(block)), ([], []))
        self.assertLess(len(block), 17000, "the template and the dispatcher give the dashboard about 15,000 characters of the issue")
        self.assertNotIn("https://github.com/", block,
                         "a plain link adds a mention to each pull request it names, upstream, in every report: the dashboard's go "
                         "through GitHub's redirect")
        self.assertEqual(block.count("](https://redirect.github.com/sgl-project/"), 156, "every pull request and commit the table cites")
        self.assertEqual(model_support.problem("# report\n\n" + block), "")


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class EvalAccuracyTest(unittest.TestCase):
    """scripts/eval_accuracy.sh against a fake server (curl) and a fake evalscope."""

    SCRIPT = SCRIPTS / "eval_accuracy.sh"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        fake = self.tmp / "bin"
        fake.mkdir()
        self.calls = self.tmp / "evalscope_calls.txt"
        # The server answers /models and /server_info; the judge probe (the call with -w) answers FAKE_JUDGE.
        (fake / "curl").write_text(textwrap.dedent("""\
            #!/bin/bash
            url="${@: -1}"
            case " $* " in *" -w "*) echo -n "${FAKE_JUDGE:-401}"; exit 0 ;; esac
            case "$url" in
              */v1/models) if [ -n "${FAKE_CONTEXT:-}" ]; then
                             echo '{"data": [{"id": "fake-model", "max_model_len": '"$FAKE_CONTEXT"'}]}'
                           else
                             echo '{"data": [{"id": "fake-model"}]}'
                           fi ;;
              */server_info) echo '{"internal_states": [{"avg_spec_accept_length": 4.0}]}' ;;
            esac
            """))
        (fake / "evalscope").write_text(textwrap.dedent("""\
            #!/bin/bash
            echo "$*" >> "$CALLS"
            printf '%s\\n' "$@" > "$CALLS.argv"
            [ -n "${FAKE_NO_REPORT:-}" ] && exit 1
            jm=""
            while [ $# -gt 0 ]; do
              case "$1" in --work-dir) wd=$2; shift ;; --datasets) ds=$2; shift ;; --judge-model-args) jm=$2; shift ;; esac
              shift
            done
            echo "work dir $wd"
            # as evalscope does: its arguments, the judge's among them, in its configs and its log
            mkdir -p "$wd/configs" "$wd/run/reports/fake-model"
            echo "judge_model_args: $jm" > "$wd/configs/task_config.yaml"
            echo "judge_model_args=$jm"
            [ -n "${FAKE_READONLY:-}" ] && chmod 444 "$wd/configs/task_config.yaml"
            # a directory of its files that cannot be listed
            if [ -n "${FAKE_LOCKED_DIR:-}" ]; then
              mkdir -p "$wd/configs/locked"
              echo "judge_model_args: $jm" > "$wd/configs/locked/cfg.yaml"
              chmod 000 "$wd/configs/locked"
            fi
            # a directory of its files that can be listed, and its files not looked at
            if [ -n "${FAKE_NO_SEARCH_DIR:-}" ]; then
              mkdir -p "$wd/configs/listed"
              echo "judge_model_args: $jm" > "$wd/configs/listed/cfg.yaml"
              chmod 444 "$wd/configs/listed"
            fi
            # a child that outlives it, holds its output open and writes its arguments later on
            if [ -n "${FAKE_CHILD:-}" ]; then
              ( sleep "$FAKE_CHILD"; echo "judge_model_args: $jm" > "$wd/configs/child.yaml" ) &
              echo $! > "$CALLS.child"
            fi
            # the script stopped while evalscope runs (a timeout, the agent's call ending)
            [ -n "${FAKE_STOPPED:-}" ] && { kill -TERM "$PPID"; exit 143; }
            # a run that takes a while, and writes its arguments again later on
            if [ -n "${FAKE_SLOW:-}" ]; then
              echo $$ > "$CALLS.pid"
              [ -n "${FAKE_IGNORE_TERM:-}" ] && trap '' TERM
              # more than a pipe holds
              if [ -n "${FAKE_FLOOD:-}" ]; then
                line=$(printf 'x%.0s' $(seq 1024))
                for _ in $(seq 300); do echo "$line"; sleep 0.01; done
              fi
              sleep "$FAKE_SLOW"
              echo "judge_model_args: $jm" > "$wd/configs/later.yaml"
            fi
            # every question answered, unless FAKE_NUM says how many were
            case "$ds" in gpqa_diamond) n=198 ;; simple_qa) n=4326 ;; mmlu_pro) n=12032 ;; hle) n=2158 ;; *) n=1319 ;; esac
            echo '{"metrics": [{"name": "mean_acc", "score": 0.97, "num": '"${FAKE_NUM:-$n}"'}]}' > "$wd/run/reports/fake-model/$ds.json"
            """))
        for f in fake.iterdir():
            f.chmod(0o755)
        self.env = {"PATH": "%s:/usr/bin:/bin" % fake, "HOME": str(self.tmp), "CALLS": str(self.calls),
                    "API_URL": "http://fake:30010/v1", "RESULT_ROOT": str(self.tmp / "results")}

    def run_script(self, *args, **env):
        return subprocess.run(["bash", str(self.SCRIPT), *args], env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)

    def test_parses_and_holds_no_secret(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(self.SCRIPT)]).returncode, 0)
        text = self.SCRIPT.read_text()
        self.assertIsNone(re.search(r"\b[0-9a-f]{32}\b", text), "a hex key in the script")
        self.assertIsNone(re.search(r"hf_[A-Za-z0-9]{20,}", text), "a Hugging Face token in the script")
        self.assertIsNone(re.search(r"(KEY|TOKEN|NTID):-[^}$]", text), "a key, token or user name as a default")

    def test_gsm8k_once_by_default(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        calls = [line for line in self.calls.read_text().splitlines() if line.startswith("eval ")]
        self.assertEqual(len(calls), 1)
        self.assertIn("--datasets gsm8k", calls[0])
        self.assertIn("--repeats 1", calls[0])
        summary = (self.tmp / "results" / "summary.txt").read_text()
        self.assertIn("eval gsm8k: accept_length=[4.0]", summary)
        self.assertIn("'num': 1319", summary)

    def test_thinking_is_switched_with_both_template_keys(self):
        def gen(**env):
            self.assertEqual(self.run_script("gsm8k", **env).returncode, 0)
            argv = Path(str(self.calls) + ".argv").read_text().splitlines()
            return json.loads(argv[argv.index("--generation-config") + 1])["extra_body"]
        on = gen()
        self.assertEqual((on["chat_template_kwargs"], on["reasoning_effort"]), ({"thinking": True, "enable_thinking": True}, "max"))
        off = gen(ENABLE_THINKING="0", REASONING_EFFORT="")
        self.assertEqual(off, {"chat_template_kwargs": {"thinking": False, "enable_thinking": False}},
                         "Qwen3 thinks unless enable_thinking is false")

    def test_every_run_samples_afresh_and_reads_only_its_own_report(self):
        r = self.run_script("gsm8k", ENABLE_THINKING="0", REASONING_EFFORT="", CACHE_DIR=str(self.tmp / "old"),
                            RERUN_REVIEW="1")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        argv = Path(str(self.calls) + ".argv").read_text().splitlines()
        self.assertNotIn("--use-cache", argv, "no earlier run's answers, whatever the environment says")
        self.assertNotIn("--rerun-review", argv)
        self.assertIn("--no-timestamp", argv)
        run_dir = Path(argv[argv.index("--work-dir") + 1])
        self.assertEqual(run_dir.parent, self.tmp / "results" / "eval_gsm8k")
        self.assertIn('chat_template_kwargs={"thinking":false,"enable_thinking":false}',
                      (run_dir / "sampling_settings.txt").read_text())
        again = self.run_script("gsm8k", FAKE_NO_REPORT="1")
        self.assertEqual(again.returncode, 1, "a run without a report of its own took the earlier run's")
        self.assertIn("no report", again.stderr)

    def test_each_run_keeps_its_own_log_and_the_summary_names_its_directory(self):
        for _ in range(2):
            self.assertEqual(self.run_script("gsm8k").returncode, 0)
        runs = sorted((self.tmp / "results" / "eval_gsm8k").iterdir())
        self.assertEqual(len(runs), 2)
        for run in runs:
            self.assertIn(str(run), (run / "evalscope.log").read_text(), "another run overwrote this run's log")
        lines = (self.tmp / "results" / "summary.txt").read_text().splitlines()
        self.assertEqual(sorted(line.rsplit(" dir=", 1)[1] for line in lines), ["eval_gsm8k/" + run.name for run in runs])

    def test_options_reach_evalscope_whole(self):
        data = self.tmp / "long bench"
        data.mkdir()
        (data / "default_test.jsonl").write_text('{"q": 1}\n')
        r = self.run_script("longbench_v2", LONGBENCH_LOCAL_PATH=str(data), LIMIT="5")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        argv = Path(str(self.calls) + ".argv").read_text().splitlines()
        self.assertEqual(json.loads(argv[argv.index("--dataset-args") + 1])["longbench_v2"]["local_path"], str(data))
        self.assertEqual(argv[argv.index("--limit") + 1], "5")

    def test_the_judge_key_reaches_only_a_judged_set_and_no_result_keeps_it(self):
        key = "judge-key-for-the-test-7f3a"

        def holding_key():
            return sorted(str(p.relative_to(self.tmp)) for p in (self.tmp / "results").rglob("*")
                          if p.is_file() and key in p.read_text(errors="replace"))
        r = self.run_script("gsm8k", JUDGE_KEY=key, FAKE_JUDGE="200")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        argv = Path(str(self.calls) + ".argv").read_text().splitlines()
        self.assertNotIn("--judge-model-args", argv, "gsm8k is graded by rule: no judge, no key")
        self.assertEqual(holding_key(), [])
        r = self.run_script("simple_qa", LLM_GATEWAY_KEY=key, FAKE_JUDGE="200")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        argv = Path(str(self.calls) + ".argv").read_text().splitlines()
        self.assertEqual(argv[argv.index("--judge-strategy") + 1], "auto")
        self.assertIn(key, argv[argv.index("--judge-model-args") + 1], "simple_qa's judge needs the key")
        self.assertEqual(holding_key(), [], "evalscope's configs and log keep the key")
        run = next((self.tmp / "results" / "eval_simple_qa").iterdir())
        self.assertIn("<JUDGE_KEY>", (run / "configs" / "task_config.yaml").read_text())
        self.assertIn("<JUDGE_KEY>", (run / "evalscope.log").read_text())
        r = self.run_script("simple_qa", LLM_GATEWAY_KEY=key, FAKE_JUDGE="200", FAKE_STOPPED="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(holding_key(), [], "a run stopped on its way keeps the key")

    KEY = "judge-key-for-the-test-7f3a"

    def holding_key(self):
        return sorted(str(p.relative_to(self.tmp)) for p in (self.tmp / "results").rglob("*")
                      if p.is_file() and self.KEY in p.read_text(errors="replace"))

    def start_slow_run(self, seconds, **env):
        """simple_qa with a judge, its evalscope running for `seconds`; returns the script and evalscope's pid."""
        p = subprocess.Popen(["bash", str(self.SCRIPT), "simple_qa"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env={**self.env, "LLM_GATEWAY_KEY": self.KEY, "FAKE_JUDGE": "200",
                                             "FAKE_SLOW": str(seconds), **env})
        self.addCleanup(lambda: p.poll() is None and p.kill())
        pidfile = Path(str(self.calls) + ".pid")
        deadline = time.time() + 30
        while not (pidfile.exists() and pidfile.read_text().strip()) and time.time() < deadline:
            time.sleep(0.05)
        pid = int(pidfile.read_text())

        def gone():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.addCleanup(gone)
        return p, pid

    def test_the_log_shows_no_key_while_evalscope_runs(self):
        p, _ = self.start_slow_run(3)
        log = None
        deadline = time.time() + 10
        while time.time() < deadline:
            logs = list((self.tmp / "results").rglob("evalscope.log"))
            if logs and "judge_model_args=" in logs[0].read_text(errors="replace"):
                log = logs[0].read_text(errors="replace")
                break
            time.sleep(0.05)
        self.assertIsNone(p.poll(), "evalscope ended before its log was read")
        self.assertIsNotNone(log, "evalscope's line never reached its log")
        self.assertNotIn(self.KEY, log, "an agent reading the log while the run goes sees the key")
        self.assertIn("judge_model_args=", log)
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err + out)
        self.assertEqual(self.holding_key(), [])

    def test_a_stopped_run_stops_evalscope_before_it_redacts(self):
        p, pid = self.start_slow_run(3)
        p.send_signal(signal.SIGTERM)  # to the script alone, as a timeout of the agent's shell does
        p.communicate(timeout=60)
        self.assertNotEqual(p.returncode, 0)
        with self.assertRaises(ProcessLookupError, msg="evalscope runs on after the script and writes the key again"):
            os.kill(pid, 0)
        self.assertEqual(self.holding_key(), [])

    @unittest.skipUnless(Path("/proc/self/status").exists(), "reads the ignored signals in /proc")
    def test_the_redaction_ignores_the_signals_of_the_runners_shutdown(self):
        wrap = self.tmp / "wrap"
        wrap.mkdir()
        (wrap / "python3").write_text(textwrap.dedent("""\
            #!/bin/bash
            [ "$1" = "-" ] && grep SigIgn /proc/self/status >> "$CALLS.sigign"
            exec %s "$@"
            """ % shlex.quote(sys.executable)))
        (wrap / "python3").chmod(0o755)
        r = self.run_script("simple_qa", LLM_GATEWAY_KEY=self.KEY, FAKE_JUDGE="200",
                            PATH="%s:%s" % (wrap, self.env["PATH"]))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        masks = [int(line.split()[1], 16) for line in Path(str(self.calls) + ".sigign").read_text().splitlines()]
        self.assertTrue(masks, "the redaction did not run")
        for mask in masks:
            for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                self.assertTrue(mask >> (sig - 1) & 1, "%s stops the redaction halfway" % sig.name)
        self.assertEqual(self.holding_key(), [])

    @unittest.skipIf(os.geteuid() == 0, "root writes a read-only file")
    def test_a_file_the_redaction_cannot_rewrite_stops_the_script(self):
        r = self.run_script("simple_qa", LLM_GATEWAY_KEY=self.KEY, FAKE_JUDGE="200", FAKE_READONLY="1")
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn("task_config.yaml", r.stderr, "no word of the file that keeps the key")
        self.assertIn("could not be removed", r.stderr)
        summary = self.tmp / "results" / "summary.txt"
        self.assertFalse(summary.exists() and "simple_qa" in summary.read_text(),
                         "the results of a run that still holds the key were read")

    @unittest.skipIf(os.geteuid() == 0, "root lists any directory")
    def test_a_directory_the_redaction_cannot_list_stops_the_script(self):
        r = self.run_script("simple_qa", LLM_GATEWAY_KEY=self.KEY, FAKE_JUDGE="200", FAKE_LOCKED_DIR="1")
        for locked in (self.tmp / "results").rglob("locked"):
            locked.chmod(0o755)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn("configs/locked", r.stderr, "no word of the directory whose files may keep the key")
        self.assertIn("could not be removed", r.stderr)
        summary = self.tmp / "results" / "summary.txt"
        self.assertFalse(summary.exists() and "simple_qa" in summary.read_text(),
                         "the results of a run that may still hold the key were read")

    @unittest.skipIf(os.geteuid() == 0, "root looks at any file")
    def test_a_file_the_redaction_cannot_look_at_stops_the_script(self):
        r = self.run_script("simple_qa", LLM_GATEWAY_KEY=self.KEY, FAKE_JUDGE="200", FAKE_NO_SEARCH_DIR="1")
        for listed in (self.tmp / "results").rglob("listed"):
            listed.chmod(0o755)
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn("configs/listed/cfg.yaml", r.stderr, "no word of the file that may keep the key")
        self.assertIn("could not be removed", r.stderr)
        self.assertEqual(self.holding_key(), ["results/eval_simple_qa/%s/configs/listed/cfg.yaml" % run.name
                                              for run in (self.tmp / "results" / "eval_simple_qa").iterdir()],
                         "the file the redaction could not look at is the one that keeps the key")
        summary = self.tmp / "results" / "summary.txt"
        self.assertFalse(summary.exists() and "simple_qa" in summary.read_text(),
                         "the results of a run that may still hold the key were read")

    def test_without_setsid_nothing_starts(self):
        r = subprocess.run([shutil.which("bash"), str(self.SCRIPT), "gsm8k"], env={**self.env, "PATH": str(self.tmp / "bin")},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stderr + r.stdout)
        self.assertIn("setsid", r.stderr)
        self.assertFalse(self.calls.exists(), "evalscope ran in the script's own process group")

    @staticmethod
    def running(pid):
        try:
            return Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    def test_an_evalscope_that_ignores_sigterm_is_stopped_in_time_for_the_redaction(self):
        p, pid = self.start_slow_run(60, FAKE_IGNORE_TERM="1")
        began = time.time()
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=60)
        took = time.time() - began
        self.assertEqual(p.returncode, 143)
        self.assertLess(took, 9, "the runner SIGKILLs what is left of a run 10 seconds after its SIGTERM: the key would stay")
        self.assertFalse(self.running(pid), "evalscope runs on after the script")
        self.assertEqual(self.holding_key(), [])

    def test_a_stop_before_evalscope_leads_its_group_stops_the_launch(self):
        wrap = self.tmp / "wrap"
        wrap.mkdir()
        # a setsid that takes its time: one process, which leads no group yet and has started nothing
        (wrap / "setsid").write_text(textwrap.dedent("""\
            #!/bin/bash
            echo $$ > "$CALLS.setsid"
            exec %s -c 'import os, sys, time; time.sleep(15); os.execv(sys.argv[1], ["setsid"] + sys.argv[2:])' %s "$@"
            """ % (shlex.quote(sys.executable), shlex.quote(shutil.which("setsid") or "/usr/bin/setsid"))))
        (wrap / "setsid").chmod(0o755)
        p = subprocess.Popen(["bash", str(self.SCRIPT), "simple_qa"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env={**self.env, "LLM_GATEWAY_KEY": self.KEY, "FAKE_JUDGE": "200",
                                             "PATH": "%s:%s" % (wrap, self.env["PATH"])})
        self.addCleanup(lambda: p.poll() is None and p.kill())
        started = Path(str(self.calls) + ".setsid")
        deadline = time.time() + 30
        while not (started.exists() and started.read_text().strip()) and time.time() < deadline:
            time.sleep(0.05)
        launch = int(started.read_text())
        self.addCleanup(lambda: self.running(launch) and os.kill(launch, signal.SIGKILL))
        began = time.time()
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=60)
        took = time.time() - began
        self.assertEqual(p.returncode, 143)
        self.assertLess(took, 8, "the script waited for a launch it had not stopped: the runner SIGKILLs it first, and the key stays")
        self.assertFalse(self.running(launch), "the launch runs on after the script")
        self.assertFalse(self.calls.exists(), "evalscope started after the stop")
        self.assertEqual(self.holding_key(), [])

    def test_an_evalscope_whose_log_nobody_writes_any_more_is_stopped_not_waited_for(self):
        wrap = self.tmp / "wrap"
        wrap.mkdir()
        # the process that masks the key in the log (python3 -u -c ...) fails after the first of what it reads
        (wrap / "python3").write_text(textwrap.dedent("""\
            #!/bin/bash
            [ "$1" = "-u" ] && { head -c 1000 > /dev/null; exit 1; }
            exec %s "$@"
            """ % shlex.quote(sys.executable)))
        (wrap / "python3").chmod(0o755)
        # evalscope prints more than a pipe holds, and has a minute to go
        p, pid = self.start_slow_run(60, FAKE_FLOOD="1", PATH="%s:%s" % (wrap, self.env["PATH"]))
        try:
            out, err = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            self.fail("the script waits for an evalscope that waits on a pipe nobody reads")
        self.assertEqual(p.returncode, 1, err + out)
        self.assertIn("ended before it", err)
        self.assertIn("its log is not whole", err)
        self.assertFalse(self.running(pid), "evalscope runs on, with nothing reading what it prints")
        self.assertEqual(self.holding_key(), [])
        summary = self.tmp / "results" / "summary.txt"
        self.assertFalse(summary.exists() and "simple_qa" in summary.read_text(), "a set whose log is not whole was given a score")

    def test_a_child_evalscope_left_is_stopped_before_the_log_ends_and_the_key_is_removed(self):
        began = time.time()
        r = self.run_script("simple_qa", LLM_GATEWAY_KEY=self.KEY, FAKE_JUDGE="200", FAKE_CHILD="20")
        took = time.time() - began
        child = int(Path(str(self.calls) + ".child").read_text())
        self.addCleanup(lambda: self.running(child) and os.kill(child, signal.SIGKILL))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertLess(took, 15, "the script waited for the child to close the log's pipe")
        self.assertFalse(self.running(child), "a child of evalscope's outlived it, and can write the key after the redaction")
        self.assertEqual(self.holding_key(), [])
        self.assertIn("eval simple_qa:", (self.tmp / "results" / "summary.txt").read_text())

    def test_the_log_ends_though_no_writer_opened_its_pipe_and_a_writer_that_stays_does_not_hold_it(self):
        found = [re.search(r"^%s\(\) \{.*?^\}\n" % name, self.SCRIPT.read_text(), re.S | re.M) for name in ("start_log", "end_log")]
        self.assertNotIn(None, found, "eval_accuracy.sh has no start_log or end_log")
        # the script's two functions, with cat for the masker; no writer at all, one that ends, one that stays
        body = "".join(f.group(0) for f in found) + textwrap.dedent("""\
            mask_key() { exec cat; }
            FIFO_DIR=$1
            mkfifo "$FIFO_DIR/out"
            start_log "$FIFO_DIR/log"
            case "$2" in
                written) echo "a line" > "$FIFO_DIR/out" 3>&- ;;
                held) sleep 30 > "$FIFO_DIR/out" 2> /dev/null 3>&- &
                      echo $! > "$FIFO_DIR/writer" ;;
            esac
            end_log
            echo "status $?"
            """)
        for case, whole in (("none", True), ("written", True), ("held", False)):
            d = tempfile.mkdtemp(dir=self.tmp)
            began = time.time()
            r = subprocess.run(["bash", "-c", body, "_", d, case], capture_output=True, text=True, timeout=30)
            took = time.time() - began
            writer = Path(d) / "writer"
            if writer.exists():
                os.kill(int(writer.read_text()), signal.SIGKILL)
            self.assertLess(took, 8, "%s: the script hangs on a log that never ends" % case)
            self.assertEqual(r.stdout.split()[-1] == "0", whole, "%s: %s" % (case, r.stdout + r.stderr))
            self.assertEqual((Path(d) / "log").read_text(), "a line\n" if case == "written" else "", case)

    def test_a_set_whose_log_is_not_whole_has_no_score(self):
        wrap = self.tmp / "wrap"
        wrap.mkdir()
        # the process that masks the key in the log (python3 -u -c ...) reads what it gets and fails
        (wrap / "python3").write_text(textwrap.dedent("""\
            #!/bin/bash
            [ "$1" = "-u" ] && { cat > /dev/null; exit 1; }
            exec %s "$@"
            """ % shlex.quote(sys.executable)))
        (wrap / "python3").chmod(0o755)
        r = self.run_script("gsm8k", PATH="%s:%s" % (wrap, self.env["PATH"]))
        self.assertEqual(r.returncode, 1, r.stderr + r.stdout)
        self.assertIn("its log is not whole", r.stderr)
        summary = self.tmp / "results" / "summary.txt"
        self.assertFalse(summary.exists() and "gsm8k" in summary.read_text(), "a set whose log is not whole was given a score")

    def test_max_tokens_keeps_room_for_the_question_in_the_servers_context(self):
        def sent():
            argv = Path(str(self.calls) + ".argv").read_text().splitlines()
            return json.loads(argv[argv.index("--generation-config") + 1])["max_tokens"]
        r = self.run_script("gsm8k", FAKE_CONTEXT="40960")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(sent(), 32768, "the default fits a 40960-token context (Qwen3) as it is")
        self.assertNotIn("lowered", r.stdout)
        for context, given, want in (("32768", None, 32768 - 2048), ("40960", "102400", 40960 - 2048)):
            r = self.run_script("gsm8k", FAKE_CONTEXT=context, **({"MAX_TOKENS": given} if given else {}))
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertEqual(sent(), want, (context, given))
            self.assertIn("lowered to %d" % want, r.stdout)
        r = self.run_script("gsm8k", FAKE_CONTEXT="2048")
        self.assertEqual(r.returncode, 1)
        self.assertIn("leaves no room", r.stderr)

    def test_a_set_with_an_unanswered_question_has_no_score(self):
        r = self.run_script("gsm8k", FAKE_NUM="1300")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not every question got an answer", r.stderr)
        summary = self.tmp / "results" / "summary.txt"
        self.assertFalse(summary.exists() and "gsm8k:" in summary.read_text(), "a score over 1300 of 1319 questions was kept")
        r = self.run_script("gsm8k", FAKE_NUM="5", LIMIT="5")
        self.assertEqual(r.returncode, 0, "a smoke test asks for fewer: " + r.stderr)
        self.assertIn("eval gsm8k:", summary.read_text())

    def test_a_judged_set_without_a_key_is_skipped(self):
        r = self.run_script("simple_qa")
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs an LLM judge", r.stderr)
        self.assertFalse(self.calls.exists(), "evalscope ran without a judge")

    def test_the_key_comes_from_the_environment_and_stays_out_of_the_results(self):
        r = self.run_script("simple_qa", LLM_GATEWAY_KEY="key-from-env", JUDGE_NTID="someone", FAKE_JUDGE="200")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("key-from-env", self.calls.read_text())
        self.assertNotIn("key-from-env", r.stdout + r.stderr)
        for f in (self.tmp / "results").rglob("*"):
            if f.is_file():
                self.assertNotIn("key-from-env", f.read_text(errors="replace"), f)


class HarnessTest(unittest.TestCase):
    """scripts/harness.py renders templates/harness/ with the task's values, then the feature's, then the templates'."""

    FEATURE = {"CONTEXT_LENGTH": {"value": 4096, "source": "vLLM PR #49406: --max-model-len 4096"},
               "PREFIX_CACHE": {"value": False, "source": "--no-enable-prefix-caching"},
               "OSL": 256, "ENABLE_THINKING": 0}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "scripts"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.calls = self.tmp / "calls.txt"
        # sglang records its arguments, one per line. python3 passes the import check, records a benchmark run and
        # appends its result with FAKE_COMPLETED of its prompts done (all by default), and runs anything else.
        (self.bin / "sglang").write_text('#!/bin/bash\nprintf "%%s\\n" "$@" > %s\n' % self.calls)
        (self.bin / "python3").write_text(textwrap.dedent("""\
            #!/bin/bash
            [ "$1" = -c ] && exit 0
            if [ "$1" = -m ]; then
              echo "$*" >> %s
              while [ $# -gt 0 ]; do
                case "$1" in --output-file) out=$2; shift ;; --num-prompts) n=$2; shift ;; esac
                shift
              done
              echo "{\\"completed\\": ${FAKE_COMPLETED:-$n}}" >> "$out"
              exit 0
            fi
            exec %s "$@"
            """) % (self.calls, sys.executable))
        for f in self.bin.iterdir():
            f.chmod(0o755)

    def render(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = harness.main(["render", "--out", str(self.out), *args])
        return rc, out.getvalue() + err.getvalue()

    def record(self):
        return json.loads((self.out / "harness.json").read_text())

    def run_rendered(self, name, *args, **env):
        return subprocess.run(["bash", str(self.out / name), *args], capture_output=True, text=True, timeout=60,
                              env={"PATH": "%s:/usr/bin:/bin" % self.bin, "HOME": str(self.tmp), **env})

    def test_every_template_holds_its_parameters_once(self):
        cat = harness.catalog()
        for script in harness.SCRIPTS:
            text = (harness.TEMPLATES / ("%s.sh" % script)).read_text()
            names = [p["name"] for p in harness.parameters(script)]
            self.assertTrue(names, script)
            self.assertEqual([], [n for n in names if n not in text.split("set -u")[0]], "%s.sh's header names its parameters" % script)
        self.assertEqual(len(cat), sum(len(harness.parameters(s)) for s in harness.SCRIPTS))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(harness.main(["show"]), 0)
        self.assertEqual([], [n for n in cat if "| %s |" % n not in out.getvalue()])

    def test_the_task_wins_over_the_feature_and_the_feature_over_the_template(self):
        rc, msg = self.render("--set", "MODEL_PATH=/models/m", "--set", "CONTEXT_LENGTH=8192",
                              "--workload", '{"isl": 1024, "conc": [1, 8]}',
                              "--feature", json.dumps(self.FEATURE), "--feature-source", "vLLM PR #49406")
        self.assertEqual(rc, 0, msg)
        p = self.record()["parameters"]
        self.assertEqual((p["CONTEXT_LENGTH"]["value"], p["CONTEXT_LENGTH"]["source"]), ("8192", "task"))
        self.assertEqual((p["PREFIX_CACHE"]["value"], p["PREFIX_CACHE"]["source"], p["PREFIX_CACHE"]["why"]),
                         ("0", "feature", "--no-enable-prefix-caching"))
        self.assertEqual((p["OSL"]["value"], p["OSL"]["why"]), ("256", "vLLM PR #49406"))
        self.assertEqual((p["ISL"]["value"], p["CONCURRENCY"]["value"]), ("1024", "1 8"))
        self.assertEqual((p["SEED"]["value"], p["SEED"]["source"]), ("1", "template"))
        self.assertEqual(p["REASONING_EFFORT"]["value"], "", "no reasoning effort without thinking")
        line = next(t for t in (self.out / "server.sh").read_text().splitlines() if t.startswith("PREFIX_CACHE="))
        self.assertTrue(line.startswith('PREFIX_CACHE="0"') and line.endswith("[feature]"), line)
        line = next(t for t in (self.out / "server.sh").read_text().splitlines() if t.startswith("CONTEXT_LENGTH="))
        self.assertTrue(line.startswith('CONTEXT_LENGTH="${CONTEXT_LENGTH-8192}"'), "InferPilot still sets it for a launch: " + line)

    def test_the_same_values_render_the_same_scripts(self):
        """The baseline cache fingerprints a script's contents: no time and no words of the record in it."""
        recipe = self.tmp / "cookbook.txt"
        recipe.write_text(self.COOKBOOK)
        texts = []
        for words in ("vLLM PR #49406", "the PR's README"):
            feature = {"CONTEXT_LENGTH": {"value": 4096, "source": words}, "ENABLE_THINKING": 0}
            rc, msg = self.render("--set", "MODEL_PATH=/models/m", "--feature", json.dumps(feature), "--feature-source", words,
                                  "--cookbook", str(recipe), "--cookbook-source", words)
            self.assertEqual(rc, 0, msg)
            texts.append({n: (self.out / ("%s.sh" % n)).read_text() for n in harness.SCRIPTS})
            self.assertEqual(self.record()["parameters"]["CONTEXT_LENGTH"]["why"], words)
            self.assertEqual(self.record()["cookbook"]["source"], words)
        self.assertEqual(texts[0], texts[1])
        self.assertNotRegex(texts[0]["server"], r"\d{4}-\d\d-\d\dT", "no render time in a script")

    def test_one_script_under_another_name_keeps_the_runs_record(self):
        self.assertEqual(self.render("--scripts", "accuracy")[0], 0)
        before = (self.out / "harness.json").read_text()
        rc, msg = self.render("--scripts", "perf", "--name", "fallback_client", "--feature", json.dumps({"OSL": 256}))
        self.assertEqual(rc, 0, msg)
        self.assertEqual((self.out / "harness.json").read_text(), before, "Setup's record is untouched")
        rec = json.loads((self.out / "fallback_client.json").read_text())
        self.assertEqual(rec["scripts"], {"perf": str(self.out / "fallback_client.sh")})
        self.assertEqual(rec["parameters"]["OSL"]["value"], "256")
        self.assertIn("fallback_client.json beside it", (self.out / "fallback_client.sh").read_text())
        self.assertFalse((self.out / "perf.sh").exists())
        # So the report reads the fallback client's lengths and concurrency from its own record, not from Setup's.
        self.assertNotIn("OSL", json.loads(before)["parameters"], "Setup's record holds a client it did not render")
        report = " ".join((SCRIPTS.parent / "roles" / "director.md").read_text(encoding="utf-8").split())
        self.assertIn("`harness.json` holds only what Setup rendered", report)
        self.assertIn("has its own record beside it, `fallback_client.json`: give the lengths and the concurrency it measured "
                      "with from there", report, "the report would list Setup's values for a client Spec rendered")
        for args in (["--scripts", "perf,accuracy", "--name", "x"], ["--scripts", "perf", "--name", "harness"],
                     ["--scripts", "perf", "--name", "server"], ["--scripts", "perf", "--name", "../x"]):
            rc, msg = self.render(*args)
            self.assertEqual(rc, 2, args)
            self.assertIn("--name", msg)

    def test_a_context_too_small_for_the_answers_is_lifted_for_the_accuracy_server(self):
        rc, msg = self.render("--set", "MODEL_PATH=/models/m", "--feature", json.dumps(self.FEATURE))
        self.assertEqual(rc, 0, msg)
        self.assertEqual(self.record()["accuracy_server_env"], {"CONTEXT_LENGTH": ""})
        self.assertEqual(self.render("--set", "MODEL_PATH=/models/m")[0], 0)
        self.assertEqual(self.record()["accuracy_server_env"], {})
        self.assertEqual(self.render("--set", "MODEL_PATH=/models/m", "--set", "CONTEXT_LENGTH=8192")[0], 0)
        self.assertEqual(self.record()["accuracy_server_env"], {}, "the task's own context stays; MAX_TOKENS is lowered to it")

    def test_mistakes_are_errors(self):
        for args, what in ((["--set", "MAX_MODEL_LEN=4096"], "no template has a parameter MAX_MODEL_LEN"),
                           (["--set", "ISL=8k"], "is not a value"),
                           (["--set", "SERVER_ARGS=--x $(id)"], "is not a value"),
                           (["--workload", '{"isl": 1, "ratio": 2}'], "ratio unknown"),
                           (["--feature", "not json"], "is not a JSON object"),
                           (["--set", "SETS=gsm8k"], "no template has a parameter SETS"),
                           (["--scripts", "server,client"], "--scripts")):
            rc, msg = self.render("--set", "MODEL_PATH=/models/m", *args)
            self.assertEqual(rc, 2, args)
            self.assertIn(what, msg)
        rc, msg = self.render()
        self.assertEqual(rc, 2)
        self.assertIn("MODEL_PATH has no value", msg)
        rc, msg = self.render("--scripts", "perf,accuracy")
        self.assertEqual(rc, 0, "a task with a server of its own needs no MODEL_PATH: " + msg)
        self.assertFalse((self.out / "server.sh").exists())
        for empty in (["--task", ""], ["--task", "  "], ["--feature", ""], ["--workload", ""]):
            self.assertEqual(self.render("--set", "MODEL_PATH=/models/m", *empty)[0], 0, "%s is none" % empty)
        rc, msg = self.render("--scripts", "server,accuracy", "--set", "MODEL_PATH=/models/m",
                              "--workload", '{"dataset": "sharegpt", "conc": 32}')
        self.assertEqual(rc, 0, "the workload of the task's own client is not the template's to read: " + msg)

    def test_the_rendered_server_passes_every_value_and_the_feature_flags_last(self):
        self.assertEqual(self.render("--set", "MODEL_PATH=/models/m", "--feature", json.dumps(self.FEATURE))[0], 0)
        r = self.run_rendered("server.sh", PORT="30001", EXTRA_ARGS="--speculative-algorithm PARD2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().split(), ["serve", "--model-path", "/models/m", "--tp", "1", "--host", "127.0.0.1",
                                                          "--port", "30001", "--context-length", "4096", "--disable-radix-cache",
                                                          "--speculative-algorithm", "PARD2"])
        self.assertEqual(self.run_rendered("server.sh", PORT="30001", CONTEXT_LENGTH="").returncode, 0)
        self.assertNotIn("--context-length", self.calls.read_text().split(), "the accuracy server keeps the model's own context")
        self.assertEqual(self.run_rendered("server.sh", PORT="30001", MODEL_PATH="/models/other", PREFIX_CACHE="1").returncode, 0)
        argv = self.calls.read_text().split()
        self.assertTrue(argv[2] == "/models/m" and "--disable-radix-cache" in argv, "an exported value replaces no rendered one")

    def test_a_value_with_an_apostrophe_renders_a_valid_script(self):
        self.assertEqual(self.render("--scripts", "server", "--set", "MODEL_PATH=/models/m",
                                     "--set", "SERVER_ARGS=--chat-template it's")[0], 0)
        r = self.run_rendered("server.sh", PORT="30001")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().split()[-2:], ["--chat-template", "it's"])

    COOKBOOK = textwrap.dedent("""\
        # FP8 on MI300X/MI325X/MI355X
        SGLANG_USE_AITER=1 HIP_VISIBLE_DEVICES=0,1,2,3 sglang serve \\
          --model-path zai-org/GLM-5.1-FP8 \\
          --tp 8 \\
          --trust-remote-code \\
          --nsa-prefill-backend tilelang \\
          --chunked-prefill-size 131072 \\
          --mem-fraction-static 0.80 \\
          --json-model-override-args '{"index_topk_pattern": "FFSF"}' \\
          --host 0.0.0.0 \\
          --port 30000
        """)

    def test_the_cookbook_recipe_fills_the_server_after_the_task_and_the_feature(self):
        recipe = self.tmp / "cookbook.txt"
        recipe.write_text(self.COOKBOOK)
        rc, msg = self.render("--scripts", "server", "--set", "MODEL_PATH=/models/glm", "--set", "TP=4",
                              "--feature", json.dumps({"CHUNKED_PREFILL_SIZE": {"value": 8192, "source": "the PR"}}),
                              "--cookbook", str(recipe), "--cookbook-source", "GLM-5.1, MI355X FP8")
        self.assertEqual(rc, 0, msg)
        rec = self.record()
        p = rec["parameters"]
        self.assertEqual((p["TP"]["value"], p["TP"]["source"]), ("4", "task"))
        self.assertEqual((p["CHUNKED_PREFILL_SIZE"]["value"], p["CHUNKED_PREFILL_SIZE"]["source"]), ("8192", "feature"))
        self.assertEqual((p["MEM_FRACTION_STATIC"]["value"], p["MEM_FRACTION_STATIC"]["source"], p["MEM_FRACTION_STATIC"]["why"]),
                         ("0.80", "cookbook", "GLM-5.1, MI355X FP8"))
        self.assertEqual((rec["cookbook"]["model"], rec["cookbook"]["env"], rec["cookbook"]["env_dropped"]),
                         ("zai-org/GLM-5.1-FP8", ["SGLANG_USE_AITER=1"], ["HIP_VISIBLE_DEVICES=0,1,2,3"]),
                         "a recipe's setting of the run's GPUs is dropped, and recorded")
        self.assertNotIn("zai-org/GLM-5.1-FP8", (self.out / "server.sh").read_text(), "the recipe's model stays in the record")
        (self.bin / "sglang").write_text('#!/bin/bash\necho "SGLANG_USE_AITER=$SGLANG_USE_AITER HIP_VISIBLE_DEVICES=$HIP_VISIBLE_DEVICES"'
                                         ' > %s\nprintf "%%s\\n" "$@" >> %s\n' % (self.calls, self.calls))
        r = self.run_rendered("server.sh", PORT="30001", HIP_VISIBLE_DEVICES="6,7", EXTRA_ARGS="--speculative-algorithm EAGLE")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().splitlines(),
                         ["SGLANG_USE_AITER=1 HIP_VISIBLE_DEVICES=6,7", "serve", "--model-path", "/models/glm", "--tp", "4", "--host", "127.0.0.1",
                          "--port", "30001", "--mem-fraction-static", "0.80", "--chunked-prefill-size", "8192",
                          "--trust-remote-code", "--nsa-prefill-backend", "tilelang",
                          "--json-model-override-args", '{"index_topk_pattern": "FFSF"}', "--speculative-algorithm", "EAGLE"])

    def test_a_recipe_writes_nothing_into_the_script_but_quoted_words(self):
        pwned = self.tmp / "pwned"
        rc, msg = self.render("--scripts", "server", "--set", "MODEL_PATH=/models/q",
                              "--cookbook", "sglang serve --model-path 'q\ntouch %s' --trust-remote-code" % pwned)
        self.assertEqual(rc, 0, msg)
        self.assertEqual(self.run_rendered("server.sh", PORT="30001").returncode, 0)
        self.assertFalse(pwned.exists(), "a model name with a newline ran as a command")

    def test_a_configurator_command_and_what_is_no_recipe(self):
        rc, msg = self.render("--scripts", "server", "--set", "MODEL_PATH=/models/q",
                              "--cookbook", "python -m sglang.launch_server \\\n  --model Qwen/Qwen3-8B")
        self.assertEqual(rc, 0, msg)
        rec = self.record()
        self.assertEqual((rec["cookbook"]["model"], rec["cookbook"]["args"], rec["parameters"]["TP"]["source"]),
                         ("Qwen/Qwen3-8B", [], "template"))
        for text, what in (("docker run --rm lmsysorg/sglang sglang serve --model-path m", "not its docker command"),
                           ("pip install sglang", "no sglang launch command"),
                           ("cd /models && sglang serve --model-path m", "sets no variable"),
                           ("sglang serve m --tp 8", "comes before any flag")):
            rc, msg = self.render("--scripts", "server", "--set", "MODEL_PATH=/models/q", "--cookbook", text)
            self.assertEqual(rc, 2, text)
            self.assertIn(what, msg)

    def test_the_rendered_client_runs_each_concurrency_with_its_prompts_and_warm_up(self):
        self.assertEqual(self.render("--scripts", "perf", "--workload", '{"isl": 1024, "osl": 256, "conc": [1, 8]}')[0], 0)
        bench = self.tmp / "bench"
        r = self.run_rendered("perf.sh", PORT="30001", OUT_DIR=str(bench))
        self.assertEqual(r.returncode, 0, r.stderr)
        runs = self.calls.read_text().splitlines()
        self.assertEqual(len(runs), 2)
        last = runs[1].split()
        self.assertEqual(last[:2], ["-m", "sglang.benchmark.serving"])
        for flag, value in (("--random-input-len", "1024"), ("--random-output-len", "256"), ("--max-concurrency", "8"),
                            ("--num-prompts", "32"), ("--warmup-requests", "16"), ("--output-file", str(bench / "bench.jsonl"))):
            self.assertEqual(last[last.index(flag) + 1], value, flag)
        self.assertIn("--flush-cache", last)
        self.assertEqual(len(list(bench.glob("bench_1024_256_c*.log"))), 2)

    def test_a_benchmark_run_with_a_failed_request_is_no_measurement(self):
        self.assertEqual(self.render("--scripts", "perf", "--workload", '{"isl": 1024, "osl": 256, "conc": [1, 8]}')[0], 0)
        bench = self.tmp / "bench"
        r = self.run_rendered("perf.sh", PORT="30001", OUT_DIR=str(bench), FAKE_COMPLETED="3")
        self.assertEqual(r.returncode, 1, "the benchmark exits 0 when a request failed; perf.sh does not")
        self.assertIn("not every request completed", r.stderr)
        self.assertIn("3 of the 4 requests completed", "".join(f.read_text() for f in bench.glob("bench_*_c1_*.log")))
        self.assertEqual(self.run_rendered("perf.sh", PORT="30001", OUT_DIR=str(self.tmp / "again")).returncode, 0)

    def test_the_rendered_accuracy_script_runs_eval_accuracy_with_the_run_settings(self):
        self.assertEqual(self.render("--scripts", "accuracy", "--feature", json.dumps(self.FEATURE))[0], 0)
        self.assertIn('INFERPILOT_DIR="${INFERPILOT_DIR:-%s}"' % harness.ROOT, (self.out / "accuracy.sh").read_text())
        fake = self.tmp / "inferpilot"
        (fake / "scripts").mkdir(parents=True)
        (fake / "scripts" / "eval_accuracy.sh").write_text(
            'echo "sets=$* max_tokens=$MAX_TOKENS thinking=$ENABLE_THINKING effort=[$REASONING_EFFORT]" > %s\n' % self.calls)
        r = self.run_rendered("accuracy.sh", "gsm8k", "gpqa_diamond", INFERPILOT_DIR=str(fake), ENABLE_THINKING="1",
                              MAX_TOKENS="999")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().strip(), "sets=gsm8k gpqa_diamond max_tokens=32768 thinking=0 effort=[]",
                         "the sets are its arguments, and an exported setting replaces no rendered one")
        self.assertEqual(self.run_rendered("accuracy.sh", INFERPILOT_DIR=str(fake)).returncode, 0)
        self.assertTrue(self.calls.read_text().startswith("sets= "), "without arguments, eval_accuracy.sh's own: gsm8k")

    def test_the_accuracy_template_exports_every_setting_and_thinking_brings_its_effort(self):
        text = (harness.TEMPLATES / "accuracy.sh").read_text()
        exported = re.search(r"^export (.+)$", text, re.M).group(1).split()
        self.assertEqual(sorted(exported), sorted(n for n, p in harness.catalog().items() if p["script"] == "accuracy"),
                         "what the run sets reaches eval_accuracy.sh for every arm")
        self.assertEqual(self.render("--scripts", "accuracy")[0], 0)
        p = self.record()["parameters"]
        self.assertEqual((p["MAX_TOKENS"]["value"], p["ENABLE_THINKING"]["value"], p["REASONING_EFFORT"]["value"]), ("32768", "1", "max"))
        self.assertEqual(self.render("--scripts", "accuracy", "--set", "ENABLE_THINKING=0")[0], 0)
        self.assertEqual(self.record()["parameters"]["REASONING_EFFORT"]["value"], "", "no reasoning effort without thinking")

    def test_the_accuracy_template_defaults_are_eval_accuracys(self):
        """Only the task or the feature's source changes how accuracy is measured."""
        own = dict(re.findall(r"^(MAX_TOKENS|ENABLE_THINKING|REASONING_EFFORT)=\$\{\1:?-([^}]*)\}$",
                              (SCRIPTS / "eval_accuracy.sh").read_text(), re.M))
        self.assertEqual(sorted(own), ["ENABLE_THINKING", "MAX_TOKENS", "REASONING_EFFORT"])
        cat = harness.catalog()
        self.assertEqual({n: cat[n]["default"] for n in own}, own)


class StabilityTest(unittest.TestCase):
    """scripts/stability.sh, G3's load, with a fake client and a fake DRM tree: the client run back to back,
    one line a pass, until the hours have passed or a pass fails."""
    SCRIPT = SCRIPTS / "stability.sh"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.out = self.tmp / "logs" / "g3_feature"
        drm = self.tmp / "drm"
        for card, used in (("card1", "1000"), ("card2", "2000")):
            (drm / card / "device").mkdir(parents=True)
            (drm / card / "device" / "mem_info_vram_used").write_text(used + "\n")
        (drm / "card1-DP-1").mkdir()  # a connector, which holds no memory
        # The client appends its result to OUT_DIR/bench.jsonl, as perf.sh does; it fails in the pass FAIL_AT
        # names, and from its second pass on leaves OUT_DIR looking as old as a dead run's.
        self.client = self.tmp / "client.sh"
        self.client.write_text(textwrap.dedent("""\
            #!/bin/bash
            n=$(( $(cat "$OUT_DIR/passes" 2>/dev/null || echo 0) + 1 ))
            echo "$n" > "$OUT_DIR/passes"
            echo "pass $n on port $PORT at concurrency ${CONCURRENCY:-none}"
            sleep "${FAKE_SLEEP:-0}"
            [ "$n" -ge 2 ] && touch -d @0 "$OUT_DIR"
            [ "$n" = "${FAIL_AT:-}" ] && { echo "a request failed" >&2; exit 1; }
            echo "{\\"completed\\": 8, \\"output_throughput\\": $((100 + n))}" >> "$OUT_DIR/bench.jsonl"
        """))
        self.env = {"PATH": os.environ["PATH"], "PORT": "30001", "OUT_DIR": str(self.out), "DRM_ROOT": str(drm)}

    def run_script(self, *args, **env):
        env = {k: v for k, v in {**self.env, **env}.items() if v is not None}
        return subprocess.run(["bash", str(self.SCRIPT), *args], env=env, capture_output=True, text=True, timeout=120)

    def samples(self):
        return [json.loads(line) for line in (self.out / "stability.jsonl").read_text().splitlines()]

    def test_the_client_runs_back_to_back_until_the_hours_have_passed_one_line_a_pass(self):
        began = time.time()
        r = self.run_script(str(self.client), HOURS="0.001", CONCURRENCY="64", FAKE_SLEEP="0.3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreaterEqual(time.time() - began, 0.001 * 3600 - 1, "it stopped before the hours had passed")
        got = self.samples()
        self.assertGreaterEqual(len(got), 2, "one pass is not back to back")
        self.assertEqual([s["pass"] for s in got], list(range(1, len(got) + 1)))
        self.assertEqual((self.out / "passes").read_text().strip(), str(len(got)), "a pass the client ran has no line")
        for s in got:
            self.assertEqual(s["exit"], 0)
            self.assertEqual(s["client"], [{"completed": 8, "output_throughput": 100 + s["pass"]}], "the client's result of this pass")
            self.assertEqual(s["vram_used"], {"card1": 1000, "card2": 2000})
            self.assertGreater(s["host_mem_used_kb"], 0)
            self.assertRegex(s["started"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertGreaterEqual(s["seconds"], 0)
        log = (self.out / "stability.log").read_text()
        self.assertIn("=== pass 1, ", log)
        self.assertIn("pass 1 on port 30001 at concurrency 64", log, "the client runs with the port and the concurrency given")
        self.assertLess(time.time() - self.out.stat().st_mtime, 60, "OUT_DIR shows no life after the last pass")

    def test_the_first_pass_that_fails_ends_the_run(self):
        r = self.run_script(str(self.client), HOURS="1", FAIL_AT="2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("pass 2: the client exited 1", r.stderr)
        got = self.samples()
        self.assertEqual([(s["pass"], s["exit"]) for s in got], [(1, 0), (2, 1)])
        self.assertEqual(got[1]["client"], [], "the failed pass appended no result")
        self.assertEqual((self.out / "passes").read_text().strip(), "2", "no pass after the one that failed")
        self.assertIn("a request failed", (self.out / "stability.log").read_text())

    def test_one_pass_runs_even_when_no_time_is_asked(self):
        r = self.run_script(str(self.client), HOURS="0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([s["pass"] for s in self.samples()], [1])

    def test_what_it_cannot_run_is_a_usage_error_and_starts_nothing(self):
        for args, env in (((), {}), ((str(self.tmp / "missing.sh"),), {}), ((str(self.client), "more"), {}),
                          ((str(self.client),), {"PORT": None}), ((str(self.client),), {"OUT_DIR": None}),
                          ((str(self.client),), {"HOURS": "soon"}), ((str(self.client),), {"HOURS": "-1"}),
                          ((str(self.client),), {"HOURS": "inf"})):
            r = self.run_script(*args, **env)
            self.assertEqual(r.returncode, 2, "%s %s: %s" % (args, env, r.stderr))
            self.assertFalse(self.out.exists(), "%s %s started a pass" % (args, env))

    def test_it_is_the_script_the_verify_engineer_is_given(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(self.SCRIPT)]).returncode, 0)
        self.assertTrue(os.access(self.SCRIPT, os.X_OK))
        role = " ".join((SCRIPTS.parent / "roles" / "verify_engineer.md").read_text(encoding="utf-8").split())
        self.assertIn("bash <inferpilot_dir>/scripts/stability.sh <client_script>", role)
        for name in ("PORT", "OUT_DIR", "HOURS", "CONCURRENCY"):
            self.assertRegex(role, r"`%s[=`]" % name, "the role does not give stability.sh its %s" % name)
        self.assertIn("`OUT_DIR=RUN_DIR/logs/g3_<arm>`", role, "the role does not say where an arm's passes go")
        self.assertNotIn("g4_<arm>", role, "the role still writes G3's passes to the directory of a gate that is gone")


def git(*args, cwd=None):
    import subprocess
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True, text=True)


class ProposeKnowledgeTest(unittest.TestCase):
    """The curator's knowledge/ changes as a pull request; a local bare repository stands in for GitHub."""

    def setUp(self):
        import subprocess
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.origin, seed, self.inferpilot = root / "origin.git", root / "seed", root / "inferpilot"
        git("init", "-q", "--bare", str(self.origin))
        git("clone", "-q", str(self.origin), str(seed))
        (seed / "knowledge").mkdir()
        (seed / "knowledge" / "known_issues.md").write_text("# Known issues\n")
        (seed / "inferpilot.js").write_text("// inferpilot\n")
        git("add", "-A", cwd=seed)
        git("commit", "-q", "-m", "seed", cwd=seed)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=seed)
        git("clone", "-q", "-b", "main", str(self.origin), str(self.inferpilot))
        self.run = root / "exp" / "issue_41299-glm-dcp_20261106-071502Z"
        self.run.mkdir(parents=True)
        self.body = self.run / "knowledge_pr.md"
        self.body.write_text("KI-001: GLM-5.3 with --dcp-size 8 on MI300X, from issue #41299.\n")
        self.show = lambda ref: subprocess.run(["git", "--git-dir", str(self.origin), "show", ref],
                                               capture_output=True, text=True).stdout

    def propose(self, token="t", api=None, extra=(), inferpilot=None):
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
        if token:
            env["GITHUB_TOKEN"] = token
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err, mock.patch.object(propose_knowledge, "api", side_effect=api):
            rc = propose_knowledge.main(["--run-dir", str(self.run), "--body", str(self.body), "--repo", "At1a8/inferpilot",
                                         "--inferpilot-dir", str(inferpilot or self.inferpilot), "--push-url", str(self.origin),
                                         *extra])
        return rc, out.getvalue(), err.getvalue()

    @staticmethod
    def github(calls):
        def fake(method, path, token="", data=None):
            calls.append((method, path, data))
            return [] if method == "GET" else {"number": 12, "html_url": "https://github.com/At1a8/inferpilot/pull/12"}
        return fake

    def test_a_known_issue_numbered_on_an_older_main_takes_the_next_free_number(self):
        other = self.origin.parent / "other"
        git("clone", "-q", "-b", "main", str(self.origin), str(other))
        (other / "knowledge" / "known_issues.md").write_text("# Known issues\n\n## KI-001 — aiter import segfault\nmain\n")
        git("commit", "-qam", "another run's known issue, merged meanwhile", cwd=other)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=other)
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\nours\n")
        (self.inferpilot / "knowledge" / "dispatch.md").write_text("dcp 8: see KI-001\n")
        calls = []
        rc, out, err = self.propose(api=self.github(calls))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["renumbered"], {"KI-001": "KI-002"})
        branch = "inferpilot/knowledge/" + self.run.name
        known = self.show(branch + ":knowledge/known_issues.md")
        self.assertIn("## KI-001 — aiter import segfault\nmain\n\n## KI-002 — GLM-5.3 dcp 8\nours\n", known,
                      "main's entry kept, this run's after it with the next number")
        self.assertEqual(self.show(branch + ":knowledge/dispatch.md"), "dcp 8: see KI-002\n", "its references follow")
        body = calls[1][2]["body"]
        self.assertTrue(body.startswith("KI-002: GLM-5.3") and "KI-001 is KI-002 here" in body, body)

    def test_the_patch_outlives_the_checkout_and_is_proposed_later_from_another(self):
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n")
        saved = self.run / "knowledge.patch"
        rc, _, err = self.propose(token="")
        self.assertEqual(rc, 2)
        self.assertIn("--patch %s" % saved, err)
        self.assertIn("+## KI-001 — GLM-5.3 dcp 8", saved.read_text())
        shutil.rmtree(self.inferpilot)  # the task's container is gone, and the checkout with it
        fresh = self.origin.parent / "fresh"
        git("clone", "-q", "-b", "main", str(self.origin), str(fresh))
        calls = []
        rc, out, err = self.propose(api=self.github(calls), extra=["--patch", str(saved)], inferpilot=fresh)
        self.assertEqual(rc, 0, err)
        self.assertIn("## KI-001 — GLM-5.3 dcp 8", self.show("inferpilot/knowledge/%s:knowledge/known_issues.md" % self.run.name))
        self.assertEqual((fresh / "knowledge" / "known_issues.md").read_text(), "# Known issues\n", "that checkout is left as it is")
        outside = self.run / "outside.patch"
        outside.write_text(saved.read_text().replace("knowledge/known_issues.md", "inferpilot.js"))
        self.assertEqual(self.propose(extra=["--patch", str(outside)], inferpilot=fresh)[0], 1, "only knowledge/ goes in")

    def test_proposed_later_from_the_checkout_that_saved_it_that_checkout_reads_main_again(self):
        known = self.inferpilot / "knowledge" / "known_issues.md"
        known.write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n")
        saved = self.run / "knowledge.patch"
        self.assertEqual(self.propose(token="")[0], 2)
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(saved)])
        self.assertEqual(rc, 0, err)
        self.assertEqual(known.read_text(), "# Known issues\n", "the proposed edits leave the checkout that held them")
        known.write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n\n## KI-002 — more\n")
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(saved)])
        self.assertEqual(rc, 0, err)
        self.assertIn("KI-002 — more", known.read_text(), "edits beyond the saved patch stay")

    def test_a_saved_patch_reaching_outside_knowledge_by_any_path_is_not_pushed(self):
        import subprocess
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n")
        (self.inferpilot / "odd dir").mkdir()
        (self.inferpilot / "odd dir" / "x.sh").write_text("echo outside\n")
        git("add", "-N", "odd dir/x.sh", cwd=self.inferpilot)
        sneaky = self.run / "sneaky.patch"
        sneaky.write_text(subprocess.run(["git", "-C", str(self.inferpilot), "diff", "--binary"],
                                         capture_output=True, text=True, check=True).stdout)
        self.assertIn("diff --git a/odd dir/x.sh b/odd dir/x.sh", sneaky.read_text())
        git("reset", "-q", cwd=self.inferpilot)
        git("checkout", "-q", "--", "knowledge", cwd=self.inferpilot)
        shutil.rmtree(self.inferpilot / "odd dir")
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(sneaky)])
        self.assertEqual(rc, 1, err)
        self.assertIn("odd dir/x.sh", err)
        self.assertEqual(self.show("inferpilot/knowledge/%s:knowledge/known_issues.md" % self.run.name), "", "nothing pushed")

    def _main_and_checkout_have(self, text):
        other = self.origin.parent / "other"
        if not other.exists():
            git("clone", "-q", "-b", "main", str(self.origin), str(other))
        (other / "knowledge" / "known_issues.md").write_text(text)
        git("commit", "-qam", "main", cwd=other)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=other)
        return other

    def test_an_entry_main_and_the_run_both_changed_stops_for_a_human(self):
        base = "# Known issues\n\n## KI-001 — aiter segfault\nStatus: open\n"
        other = self._main_and_checkout_have(base)
        git("pull", "-q", cwd=self.inferpilot)
        (other / "knowledge" / "known_issues.md").write_text(base.replace("open", "workaround: AITER_X=0"))
        git("commit", "-qam", "main changes the entry", cwd=other)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=other)
        (self.inferpilot / "knowledge" / "known_issues.md").write_text(base.replace("open", "fixed by #123"))
        rc, _, err = self.propose(api=self.github([]))
        self.assertEqual(rc, 4, err)
        self.assertIn("knowledge/known_issues.md", err)
        self.assertEqual(self.show("inferpilot/knowledge/%s:knowledge/known_issues.md" % self.run.name), "", "nothing pushed")

    def test_an_entry_the_run_changed_and_one_main_appended_are_both_kept(self):
        base = "# Known issues\n\n## KI-001 — aiter segfault\nStatus: open\n"
        other = self._main_and_checkout_have(base)
        git("pull", "-q", cwd=self.inferpilot)
        (other / "knowledge" / "known_issues.md").write_text(base + "\n## KI-002 — main's\nmain\n")
        git("commit", "-qam", "main appends", cwd=other)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=other)
        (self.inferpilot / "knowledge" / "known_issues.md").write_text(
            base.replace("open", "fixed by #123") + "\n## KI-002 — GLM-5.3 dcp 8\nours\n")
        rc, out, err = self.propose(api=self.github([]))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["renumbered"], {"KI-002": "KI-003"})
        known = self.show("inferpilot/knowledge/%s:knowledge/known_issues.md" % self.run.name)
        for want in ("Status: fixed by #123\n", "## KI-002 — main's\nmain\n", "## KI-003 — GLM-5.3 dcp 8\nours\n"):
            self.assertIn(want, known)
        self.assertNotIn("Status: open", known)
        self.assertNotIn("<<<<<<<", known)

    def test_without_the_file_it_was_made_against_the_patch_itself_tells_its_new_known_issues(self):
        diff = ("diff --git a/knowledge/known_issues.md b/knowledge/known_issues.md\n"
                "index %s..%s 100644\n--- a/knowledge/known_issues.md\n+++ b/knowledge/known_issues.md\n"
                "@@ -1,4 +1,7 @@\n # Known issues\n \n-## KI-001 — aiter segfault\n+## KI-001 — aiter import segfault\n main\n"
                "+\n+## KI-002 — GLM-5.3 dcp 8\n+see KI-001 and KI-002\n" % ("1" * 40, "2" * 40))
        self.assertEqual(propose_knowledge.preimage(str(self.inferpilot), diff, propose_knowledge.KNOWN), "",
                         "a blob this checkout lacks: not its HEAD, which may hold main's entries")
        main = "# Known issues\n\n## KI-001 — aiter segfault\nmain\n\n## KI-002 — another run's\n"
        out, mapping = propose_knowledge.renumber(diff, "", main)
        self.assertEqual(mapping, {"KI-002": "KI-003"}, "the KI-001 the patch edits is main's own")
        self.assertIn("+## KI-001 — aiter import segfault\n", out)
        self.assertIn("+## KI-003 — GLM-5.3 dcp 8\n+see KI-001 and KI-003\n", out)

    def test_only_knowledge_goes_to_its_branch_and_the_checkout_reads_main_again(self):
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\nKI-001 GLM-5.3 dcp 8\n")
        (self.inferpilot / "knowledge" / "feature_skills" / "dcp").mkdir(parents=True)
        (self.inferpilot / "knowledge" / "feature_skills" / "dcp" / "SKILL.md").write_text("draft\n")
        (self.inferpilot / "inferpilot.js").write_text("// a local change that is not knowledge\n")
        calls = []

        def fake(method, path, token="", data=None):
            calls.append((method, path, data))
            return [] if method == "GET" else {"number": 12, "html_url": "https://github.com/At1a8/inferpilot/pull/12"}

        rc, out, err = self.propose(api=fake)
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["url"], "https://github.com/At1a8/inferpilot/pull/12")
        branch = "inferpilot/knowledge/" + self.run.name
        self.assertIn("KI-001", self.show(branch + ":knowledge/known_issues.md"))
        self.assertEqual(self.show(branch + ":knowledge/feature_skills/dcp/SKILL.md"), "draft\n")
        self.assertEqual(self.show(branch + ":inferpilot.js"), "// inferpilot\n")
        self.assertEqual(self.show("main:knowledge/known_issues.md"), "# Known issues\n", "main is never pushed")
        self.assertEqual((calls[1][0], calls[1][2]["head"], calls[1][2]["base"]), ("POST", branch, "main"))
        self.assertEqual((self.inferpilot / "knowledge" / "known_issues.md").read_text(), "# Known issues\n")
        self.assertFalse((self.inferpilot / "knowledge" / "feature_skills").exists())
        self.assertIn("a local change", (self.inferpilot / "inferpilot.js").read_text())

    def test_nothing_leaves_without_a_token_with_a_leak_or_without_changes(self):
        self.assertEqual(self.propose()[0:2], (0, '{"action": "none", "reason": "no changes under knowledge/"}\n'))
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\nKI-001 GLM-5.3 dcp 8\n")
        self.assertEqual(self.propose(token="")[0], 2)
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\nweights in /data/models/x\n")
        self.assertEqual(self.propose()[0], 3)
        self.assertIn("/data/models/x", (self.inferpilot / "knowledge" / "known_issues.md").read_text(), "left as it was")
        self.assertEqual(self.show("inferpilot/knowledge/" + self.run.name), "", "no branch was pushed")

    def test_a_change_that_names_this_machine_is_not_saved_for_later(self):
        known = self.inferpilot / "knowledge" / "known_issues.md"
        known.write_text("# Known issues\nweights in /data/models/x\n")
        self.assertEqual(self.propose(token="")[0], 3)
        self.assertFalse((self.run / "knowledge.patch").exists(), "saved for a --patch elsewhere, whose check knows nothing of here")
        known.write_text("# Known issues\nKI-001 GLM-5.3 dcp 8\n")
        self.body.write_text("found with /data/models/x\n")
        self.assertEqual(self.propose(token="")[0], 3)
        self.assertIn("KI-001 GLM-5.3 dcp 8", (self.run / "knowledge.patch").read_text(), "a clean change is kept while its description is fixed")

    def test_a_file_whose_name_is_this_machines_is_refused_as_a_line_that_names_it_is(self):
        with mock.patch.object(propose_knowledge, "this_host", return_value="gpu-node-17"):
            (self.inferpilot / "knowledge" / "gpu-node-17.md").write_text("notes on dcp 8\n")
            rc, _, err = self.propose(api=self.github([]))
            self.assertEqual(rc, 3, err)
            self.assertIn("path 1: knowledge/gpu-node-17.md", err)
            self.assertFalse((self.run / "knowledge.patch").exists(), "its path is published as its lines are")
            git("mv", "knowledge/known_issues.md", "knowledge/gpu-node-18.md", cwd=self.inferpilot)
            (self.inferpilot / "knowledge" / "gpu-node-17.md").unlink()
            rc, _, err = self.propose(api=self.github([]))
            self.assertEqual(rc, 3, "a rename to a sibling's name: %s" % err)
        self.assertEqual(self.show("inferpilot/knowledge/" + self.run.name), "", "no branch was pushed")

    def test_an_added_line_that_begins_with_two_pluses_is_checked_and_a_binary_file_is_not_proposed(self):
        known = self.inferpilot / "knowledge" / "known_issues.md"
        known.write_text("# Known issues\n-- not a header either\n++ weights in /data/models/x\n")
        self.assertEqual(propose_knowledge.added("--- a/k\n+++ b/k\n@@ -1,2 +1,2 @@\n ctx\n--- gone\n+++ here\n"
                                                 "diff --git a/l b/l\n--- a/l\n+++ b/l\n@@ -0,0 +1 @@\n+new\n"),
                         "++ here\nnew", "inside a hunk +++ is an added line, and outside it a header")
        rc, _, err = self.propose()
        self.assertEqual(rc, 3, err)
        self.assertIn("/data/models/x", err)
        known.write_text("# Known issues\n")
        (self.inferpilot / "knowledge" / "trace.bin").write_bytes(b"\x00\x01/data/models/x\x00" * 40)
        rc, _, err = self.propose()
        self.assertEqual(rc, 1, err)
        self.assertIn("a binary file, whose contents cannot be checked", err)
        self.assertFalse((self.run / "knowledge.patch").exists())
        self.assertEqual(self.show("inferpilot/knowledge/" + self.run.name), "", "no branch was pushed")

    def test_a_description_that_names_the_machine_the_patch_was_made_on_is_refused_on_another(self):
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n")
        saved = self.run / "knowledge.patch"
        with mock.patch.object(propose_knowledge, "this_host", return_value="gpu-node-17"):
            self.body.write_text("KI-001: seen on gpu-node-17 with dcp 8\n")
            self.assertEqual(self.propose(token="")[0], 3, "the description names the machine")
        self.assertTrue(saved.read_text().startswith("origin gpu-node-17\n"), "the clean change is kept, with where it was made")
        with mock.patch.object(propose_knowledge, "this_host", return_value="laptop"):
            rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(saved)])
            self.assertEqual(rc, 3, err)
            self.assertIn("gpu-node-17", err)
            self.assertEqual(self.show("inferpilot/knowledge/" + self.run.name), "", "no branch was pushed")
            self.body.write_text("KI-001: seen with dcp 8\n")
            rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(saved)])
            self.assertEqual(rc, 0, err)
        self.assertNotIn("gpu-node-17", self.show("inferpilot/knowledge/" + self.run.name), "the name stays in the run's file")

    def test_a_path_that_is_local_where_the_patch_was_made_is_refused_where_it_is_not(self):
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n")
        saved = self.run / "knowledge.patch"
        self.body.write_text("KI-001: weights in /fastvault/private-model, dcp 8\n")
        # the machine the run is on mounts storage on /fastvault
        with mock.patch.object(propose_knowledge, "mounted_roots", return_value=("fastvault",)), \
                mock.patch.object(daily_report, "LOCAL", daily_report.local_paths(("fastvault",))):
            self.assertEqual(self.propose(token="")[0], 3, "the description names a path of the machine")
        self.assertIn('\nmounts ["fastvault"]\n', "\n" + saved.read_text(), "the clean change is kept, with what is local there")
        # the machine it is proposed from does not
        self.assertEqual(daily_report.leaks(self.body.read_text()), [], "the test meant a path that is not local here")
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(saved)])
        self.assertEqual(rc, 3, err)
        self.assertIn("/fastvault/private-model", err)
        self.assertEqual(self.show("inferpilot/knowledge/" + self.run.name), "", "no branch was pushed")
        odd = self.run / "odd.patch"
        odd.write_text(saved.read_text().replace('mounts ["fastvault"]', "mounts fastvault"))
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(odd)])
        self.assertEqual(rc, 1, "what it cannot read of the patch's machine is not passed over: %s" % err)
        self.assertIn("mounts line", err)
        self.body.write_text("KI-001: dcp 8\n")
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(saved)])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("fastvault", self.show("inferpilot/knowledge/" + self.run.name), "the mounts stay in the run's file")

    def test_a_file_of_the_run_named_after_a_known_issue_keeps_its_name_in_the_description(self):
        body = ("KI-001: dcp 8 (KI-001). Proof: spinoff/KI-001.md, [KI-001](spinoff/KI-001.md), KI-001.json,\n"
                "KI-001-draft.md and notes_KI-001.md. See KI-001.\n")
        out = propose_knowledge.with_renumbering(body, {"KI-001": "KI-004"})
        self.assertTrue(out.startswith(
            "KI-004: dcp 8 (KI-004). Proof: spinoff/KI-001.md, [KI-004](spinoff/KI-001.md), KI-001.json,\n"
            "KI-001-draft.md and notes_KI-001.md. See KI-004.\n"), out)
        self.assertIn("KI-001 is KI-004 here; the run's own files keep KI-001", out)

    def test_in_the_knowledge_lines_a_file_keeps_its_name_and_a_line_of_two_pluses_its_reference(self):
        self._main_and_checkout_have("# Known issues\n\n## KI-001 — aiter import segfault\nmain\n")
        (self.inferpilot / "knowledge" / "known_issues.md").write_text(
            "# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\nReport: [KI-001](spinoff/KI-001.md), logs/KI-001/server.log;"
            " a KI-001-related hang, as KI-001/KI-001 would be.\n")
        (self.inferpilot / "knowledge" / "dispatch.md").write_text("++ see KI-001\n-- and KI-001.\ndraft: KI-001-draft.md\n")
        rc, out, err = self.propose(api=self.github([]))
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["renumbered"], {"KI-001": "KI-002"})
        branch = "inferpilot/knowledge/" + self.run.name
        self.assertIn("## KI-002 — GLM-5.3 dcp 8\nReport: [KI-002](spinoff/KI-001.md), logs/KI-001/server.log;"
                      " a KI-002-related hang, as KI-002/KI-002 would be.\n", self.show(branch + ":knowledge/known_issues.md"),
                      "the issue takes its new number where it is named, and a file of the run keeps the name it has")
        self.assertEqual(self.show(branch + ":knowledge/dispatch.md"), "++ see KI-002\n-- and KI-002.\ndraft: KI-001-draft.md\n",
                         "an added line that begins with ++ is not a file header: its reference follows")

    def test_a_patch_without_the_file_it_was_made_against_is_not_applied_where_the_checkout_lacks_it_too(self):
        import subprocess
        base = "# Known issues\n\n## KI-001 — aiter segfault\nStatus: open\nWorkaround: none\n"
        other = self._main_and_checkout_have(base)
        git("pull", "-q", cwd=self.inferpilot)
        (self.inferpilot / "knowledge" / "known_issues.md").write_text(base.replace("open", "fixed by #9"))
        saved = self.run / "knowledge.patch"
        self.assertEqual(self.propose(token="")[0], 2)
        bare = self.run / "bare.patch"
        bare.write_text("".join(l for l in saved.read_text().splitlines(keepends=True) if not l.startswith("preimage ")))
        self.assertNotEqual(bare.read_text(), saved.read_text(), "the test meant a patch without its preimage")
        shutil.rmtree(self.inferpilot)
        (other / "knowledge" / "known_issues.md").write_text(base.replace("none", "AITER_X=0"))
        git("commit", "-qam", "main changes another line of the entry the patch changes", cwd=other)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=other)
        shallow = self.origin.parent / "shallow"
        git("clone", "-q", "--depth=1", "-b", "main", "file://" + str(self.origin), str(shallow))
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(bare)], inferpilot=shallow)
        self.assertEqual(rc, 4, err)
        self.assertIn("neither in the patch nor in this checkout", err)
        self.assertEqual(self.show("inferpilot/knowledge/" + self.run.name), "", "no branch was pushed")
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(saved)], inferpilot=shallow)
        self.assertEqual(rc, 4, "with the preimage the entry both changed is seen: %s" % err)
        self.assertIn("KI-001 changed on main as well", err)

    def test_a_change_that_is_refused_leaves_no_earlier_patch_as_its_own_and_a_dry_run_writes_none(self):
        known = self.inferpilot / "knowledge" / "known_issues.md"
        saved = self.run / "knowledge.patch"
        known.write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n")
        rc, out, err = self.propose(extra=["--dry-run"])
        self.assertEqual((rc, json.loads(out)["patch"]), (0, ""), err)
        self.assertFalse(saved.exists(), "a dry run writes nothing")
        self.assertEqual(self.propose(token="")[0], 2)
        first = saved.read_text()
        known.write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n\n## KI-002 — other\n")
        self.assertEqual(self.propose(extra=["--dry-run"])[0], 0)
        self.assertEqual(saved.read_text(), first, "a dry run leaves the patch to propose later as it was")
        known.write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\nweights in /data/models/x\n")
        self.assertEqual(self.propose(extra=["--dry-run"])[0], 3)
        self.assertEqual(saved.read_text(), first, "refused in a dry run too, which still writes nothing")
        rc, _, err = self.propose(token="")
        self.assertEqual(rc, 3)
        self.assertFalse(saved.exists(), "the patch of the earlier change is not this one's")
        self.assertEqual((self.run / "knowledge.patch.earlier").read_text(), first)
        self.assertIn("knowledge.patch.earlier", err)

    def test_a_change_no_patch_can_be_made_of_leaves_no_earlier_patch_as_its_own(self):
        known = self.inferpilot / "knowledge" / "known_issues.md"
        saved, earlier = self.run / "knowledge.patch", self.run / "knowledge.patch.earlier"
        known.write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n")
        rc, _, err = self.propose(api=self.github([]), extra=["--push-url", str(self.origin.parent / "no-such-remote.git")])
        self.assertNotIn(rc, (0, 3, 4), err)
        first = saved.read_text()
        self.assertIn("+## KI-001 — GLM-5.3 dcp 8", first, "a clean change whose push failed is kept: it is this change")
        self.assertFalse(earlier.exists())
        (self.inferpilot / "knowledge" / "notes.md").write_bytes(b"caf\xe9 at dcp 8\n")
        rc, _, err = self.propose(api=self.github([]))
        self.assertEqual(rc, 1, err)
        self.assertIn("knowledge/notes.md is not UTF-8 text", err)
        self.assertFalse(saved.exists(), "the patch of the earlier change is not this one's")
        self.assertEqual(earlier.read_text(), first)
        self.assertIn("knowledge.patch.earlier", err)
        self.assertEqual(self.show("inferpilot/knowledge/" + self.run.name), "", "no branch was pushed")
        self.assertEqual(self.propose(extra=["--dry-run"])[0], 1)
        self.assertEqual(earlier.read_text(), first, "a dry run moves nothing")

    def test_the_command_to_propose_later_is_quoted_and_names_the_script_in_a_checkout(self):
        (self.inferpilot / "knowledge" / "known_issues.md").write_text("# Known issues\n\n## KI-001 — GLM-5.3 dcp 8\n")
        spaced = self.run.parent / "my runs" / "issue_1; echo x"
        spaced.mkdir(parents=True)
        body = spaced / "knowledge_pr.md"
        body.write_text("KI-001: dcp 8\n")
        argv = ["--run-dir", str(spaced), "--body", str(body), "--inferpilot-dir", str(self.inferpilot)]
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(sys, "argv", ["gone/with/the/container/propose_knowledge.py"]):
            self.assertEqual(propose_knowledge.main(argv), 2)
        command = err.getvalue().strip().splitlines()[-1].strip()
        self.assertEqual(shlex.split(command), ["python3", "scripts/propose_knowledge.py", "--run-dir", str(spaced), "--body",
                                                str(body), "--patch", str(spaced / "knowledge.patch")], command)
        self.assertIn("from any InferPilot checkout", err.getvalue())

    def test_a_patch_that_makes_a_symbolic_link_is_refused_and_nothing_is_written_through_it(self):
        import subprocess
        victim = self.origin.parent / "victim.md"
        victim.write_text("x\n## KI-001 elsewhere\n")
        known = self.inferpilot / "knowledge" / "known_issues.md"
        known.unlink()
        # Relative, so that no leak check stops it first; from the worktree beside the victim it reaches the victim.
        known.symlink_to(os.path.join("..", "..", "victim.md"))
        git("add", "-A", "knowledge", cwd=self.inferpilot)
        link = self.run / "link.patch"
        link.write_text(subprocess.run(["git", "-C", str(self.inferpilot), "diff", "--cached", "--binary"],
                                       capture_output=True, text=True, check=True).stdout)
        git("reset", "-q", cwd=self.inferpilot)
        fresh = self.origin.parent / "fresh"
        git("clone", "-q", "-b", "main", str(self.origin), str(fresh))
        with mock.patch.object(tempfile, "tempdir", str(self.origin.parent)):
            rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(link)], inferpilot=fresh)
            self.assertEqual(rc, 1, err)
            self.assertIn("symbolic link", err)
            self.assertEqual(self.propose(api=self.github([]))[0], 1, "nor the checkout's own")
        self.assertEqual(victim.read_text(), "x\n## KI-001 elsewhere\n", "a file outside the worktree was written")
        self.assertEqual(self.show("inferpilot/knowledge/%s:knowledge/known_issues.md" % self.run.name), "", "nothing pushed")

    def test_a_name_with_a_space_or_one_git_quotes_is_read_as_git_reads_it(self):
        names = ["knowledge/notes with spaces.md", 'knowledge/na\u00efve "quoted".md']
        for name in names:
            (self.inferpilot / name).write_text("a note\n")
        saved = self.run / "knowledge.patch"
        self.assertEqual(self.propose(token="")[0], 2)
        fresh = self.origin.parent / "fresh"
        git("clone", "-q", "-b", "main", str(self.origin), str(fresh))
        rc, out, err = self.propose(api=self.github([]), extra=["--patch", str(saved)], inferpilot=fresh)
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(json.loads(out)["files"]), sorted(names))
        for name in names:
            self.assertEqual(self.show("inferpilot/knowledge/%s:%s" % (self.run.name, name)), "a note\n", name)
        moved = self.run / "moved.patch"
        moved.write_text("diff --git a/inferpilot.js b/knowledge/x.js\nsimilarity index 100%\n"
                         "rename from inferpilot.js\nrename to knowledge/x.js\n")
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(moved)], inferpilot=fresh)
        self.assertEqual(rc, 1, err)
        self.assertIn("is not a patch of knowledge/: it touches inferpilot.js", err, "a rename's source counts as a path it touches")
        quoted = ('diff --git "a/knowledge/na\\303\\257ve.md" b/knowledge/plain.md\nsimilarity index 100%\n'
                  'rename from "knowledge/na\\303\\257ve.md"\nrename to knowledge/plain.md\n')
        self.assertEqual(propose_knowledge.patched(quoted), ["knowledge/na\u00efve.md", "knowledge/plain.md"])

    def _entry_changed_on_main_and_here(self, base, mains, ours):
        other = self._main_and_checkout_have(base)
        git("pull", "-q", cwd=self.inferpilot)
        (other / "knowledge" / "known_issues.md").write_text(mains)
        git("commit", "-qam", "main changes the entry", cwd=other)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=other)
        (self.inferpilot / "knowledge" / "known_issues.md").write_text(ours)
        return self.propose(api=self.github([]))

    def test_lines_both_added_inside_one_entry_stop_for_a_human(self):
        base = "# Known issues\n\n## KI-001 — aiter segfault\nStatus: open\n\n## KI-002 — other\nx\n"
        rc, _, err = self._entry_changed_on_main_and_here(base, base.replace("open\n", "open\nWorkaround: disable A\n"),
                                                          base.replace("open\n", "open\nWorkaround: enable A\n"))
        self.assertEqual(rc, 4, err)
        self.assertIn("KI-001", err)
        self.assertEqual(self.show("inferpilot/knowledge/%s:knowledge/known_issues.md" % self.run.name), "", "nothing pushed")
        inside = ("## KI-001 — aiter segfault\nStatus: open\n<<<<<<< ours\nWorkaround: disable A\n||||||| base\n=======\n"
                  "Workaround: enable A\n>>>>>>> theirs\n\n## KI-002 — other\nx\n")
        self.assertIsNone(propose_knowledge.resolve_appends(inside), "lines added inside an entry are no new entries")
        at_end = ("## KI-001 — a\nx\n<<<<<<< ours\n\n## KI-002 — main's\n||||||| base\n=======\n\n## KI-003 — ours\n"
                  ">>>>>>> theirs\n")
        self.assertEqual(propose_knowledge.resolve_appends(at_end), "## KI-001 — a\nx\n\n## KI-002 — main's\n\n## KI-003 — ours\n")

    def test_different_lines_of_one_entry_changed_on_both_sides_stop_for_a_human(self):
        base = ("# Known issues\n\n## KI-001 — aiter segfault\nSymptom: crash at import\nReproduction: import aiter\n"
                "Status: open\n")
        rc, _, err = self._entry_changed_on_main_and_here(base, base.replace("at import", "at import, MI308X only"),
                                                          base.replace("open", "fixed by #123"))
        self.assertEqual(rc, 4, err)
        self.assertIn("KI-001", err)
        self.assertEqual(self.show("inferpilot/knowledge/%s:knowledge/known_issues.md" % self.run.name), "", "nothing pushed")

    def test_a_shallow_checkout_of_a_later_main_applies_the_patch_three_way(self):
        import subprocess
        base = "# Known issues\n\n## KI-001 — aiter segfault\nWorkaround: none\n\n## KI-002 — other\nx\n"
        other = self._main_and_checkout_have(base)
        git("pull", "-q", cwd=self.inferpilot)
        made_against = subprocess.run(["git", "-C", str(self.inferpilot), "rev-parse", "HEAD:knowledge/known_issues.md"],
                                      capture_output=True, text=True, check=True).stdout.strip()
        (self.inferpilot / "knowledge" / "known_issues.md").write_text(base.replace("\nx\n", "\nx, fixed by #9\n"))
        saved = self.run / "knowledge.patch"
        self.assertEqual(self.propose(token="")[0], 2)
        shutil.rmtree(self.inferpilot)
        (other / "knowledge" / "known_issues.md").write_text(base.replace("none", "AITER_X=0"))
        git("commit", "-qam", "main changes a line of the patch's context", cwd=other)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=other)
        shallow = self.origin.parent / "shallow"
        git("clone", "-q", "--depth=1", "-b", "main", "file://" + str(self.origin), str(shallow))
        self.assertNotEqual(subprocess.run(["git", "-C", str(shallow), "cat-file", "-e", made_against]).returncode, 0,
                            "the test meant a checkout without the file the patch was made against")
        rc, _, err = self.propose(api=self.github([]), extra=["--patch", str(saved)], inferpilot=shallow)
        self.assertEqual(rc, 0, err)
        known = self.show("inferpilot/knowledge/%s:knowledge/known_issues.md" % self.run.name)
        self.assertIn("Workaround: AITER_X=0\n", known)
        self.assertIn("\nx, fixed by #9\n", known)


class RunLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lock = str(self.root / "inferpilot-run.lock")
        self.a, self.b = str(self.root / "run_a"), str(self.root / "run_b")
        Path(self.a).mkdir()

    def test_one_task_at_a_time(self):
        self.assertEqual(run_lock.status(self.lock)["status"], "free")
        self.assertEqual(run_lock.acquire(self.lock, self.a, "issue 41299", "issue")["status"], "acquired")
        self.assertEqual(run_lock.acquire(self.lock, self.a)["status"], "acquired")  # a retry of the same run
        busy = run_lock.acquire(self.lock, self.b, "scan", "scan")
        self.assertEqual((busy["status"], busy["holder"]["run_dir"], busy["holder"]["task"]), ("busy", self.a, "issue 41299"))
        self.assertEqual(run_lock.release(self.lock, self.b)["status"], "held")
        self.assertEqual(run_lock.release(self.lock, self.a)["status"], "released")
        self.assertEqual(run_lock.acquire(self.lock, self.b)["status"], "acquired")

    def test_a_finished_or_silent_run_is_taken_over(self):
        t0 = 1_000_000.0
        run_lock.acquire(self.lock, self.a, idle_hours=12, now=t0)
        (Path(self.a) / "run_report.md").write_text("done")
        os.utime(Path(self.a) / "run_report.md", (t0 + 60, t0 + 60))
        took = run_lock.acquire(self.lock, self.b, now=t0 + 120)
        self.assertEqual((took["status"], took["took_over"]["reason"]), ("acquired", "its run finished"))
        Path(self.b).mkdir()
        os.utime(self.b, (t0 + 120, t0 + 120))
        self.assertEqual(run_lock.acquire(self.lock, self.a, now=t0 + 11 * 3600)["status"], "busy")
        late = run_lock.acquire(self.lock, self.a, now=t0 + 13 * 3600)
        self.assertEqual((late["status"], late["took_over"]["reason"]), ("acquired", "its run wrote nothing for 12 h"))

    def test_an_old_report_does_not_free_a_resumed_run(self):
        (Path(self.a) / "run_report.md").write_text("stopped at Design")
        os.utime(Path(self.a) / "run_report.md", (1000.0, 1000.0))
        run_lock.acquire(self.lock, self.a, now=2000.0)
        os.utime(self.a, (2000.0, 2000.0))
        self.assertEqual(run_lock.acquire(self.lock, self.b, now=2100.0)["status"], "busy")

    def test_a_run_in_another_container_is_not_taken_over_for_silence(self):
        """Its run directory is in that container: invisible here, so silence proves nothing."""
        other = str(self.root / "elsewhere" / "issue_41299-glm-dcp_20261106-071502Z")
        run_lock.acquire(self.lock, other, idle_hours=12, now=1000.0)
        self.assertEqual(run_lock.acquire(self.lock, self.a, now=1000.0 + 48 * 3600)["status"], "busy")
        self.assertEqual(run_lock.release(self.lock, force=True)["status"], "released")
        self.assertEqual(run_lock.acquire(self.lock, self.a)["status"], "acquired")

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "needs /proc")
    def test_the_lock_of_a_runner_that_is_gone_is_taken_over_at_once(self):
        with open("/proc/self/stat") as f:
            stat = f.read()
        me = "%d-%s" % (os.getpid(), stat[stat.rindex(")") + 2:].split(" ")[19])
        with mock.patch.dict(os.environ, {"INFERPILOT_RUN_TAG": me}):
            run_lock.acquire(self.lock, self.a, now=1000.0)
        os.utime(self.a, (1000.0, 1000.0))
        self.assertEqual(run_lock.status(self.lock, now=1100.0)["runner"], "running")
        self.assertEqual(run_lock.acquire(self.lock, self.b, now=1100.0)["status"], "busy")
        self.assertEqual(run_lock.release(self.lock, run_tag="1-1")["status"], "held")
        self.assertEqual(run_lock.release(self.lock, run_tag=me)["status"], "released")
        with mock.patch.dict(os.environ, {"INFERPILOT_RUN_TAG": "%d-1" % os.getpid()}):  # this pid, another start
            run_lock.acquire(self.lock, self.a, now=1000.0)
        self.assertEqual(run_lock.status(self.lock, now=1100.0)["runner"], "gone")
        took = run_lock.acquire(self.lock, self.b, now=1100.0)
        self.assertEqual((took["status"], took["took_over"]["reason"]), ("acquired", "its runner is gone"))

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "needs /proc")
    def test_a_run_resumed_by_another_runner_is_that_runners(self):
        with open("/proc/self/stat") as f:
            stat = f.read()
        me = "%d-%s" % (os.getpid(), stat[stat.rindex(")") + 2:].split(" ")[19])
        with mock.patch.dict(os.environ, {"INFERPILOT_RUN_TAG": "%d-1" % os.getpid()}):  # a runner that is gone
            run_lock.acquire(self.lock, self.a, now=1000.0)
        with mock.patch.dict(os.environ, {"INFERPILOT_RUN_TAG": me}):
            self.assertEqual(run_lock.acquire(self.lock, self.a, now=1100.0)["holder"]["run_tag"], me)
        os.utime(self.a, (1100.0, 1100.0))
        self.assertEqual(run_lock.acquire(self.lock, self.b, now=1200.0)["status"], "busy")
        with mock.patch.dict(os.environ, {"INFERPILOT_RUN_TAG": "1-1"}):  # a second runner for the same run
            self.assertEqual(run_lock.acquire(self.lock, self.a, now=1200.0)["status"], "busy")
        self.assertEqual(run_lock.release(self.lock, run_tag=me)["status"], "released")

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "needs /proc")
    def test_a_zombie_runner_is_gone(self):
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        self.addCleanup(os.waitpid, pid, 0)
        for _ in range(100):  # until it has exited, unreaped
            with open("/proc/%d/stat" % pid) as f:
                fields = f.read().rsplit(")", 1)[1].split()
            if fields[0] == "Z":
                break
            time.sleep(0.01)
        self.assertEqual(fields[0], "Z")
        self.assertFalse(run_lock.runner_alive("%d-%s" % (pid, fields[19])))

    def test_a_runner_in_another_pid_namespace_counts_as_running(self):
        self.assertTrue(run_lock.runner_alive("999999999-1-1"))
        self.assertFalse(run_lock.runner_alive("999999999-1"))
        self.assertFalse(run_lock.runner_alive("999999999-1-%s" % run_lock.pid_ns().strip("pid:[]")))

    def test_a_runner_in_another_pid_namespace_is_not_judged(self):
        with mock.patch.dict(os.environ, {"INFERPILOT_RUN_TAG": "999999999-1"}), \
                mock.patch.object(run_lock, "pid_ns", return_value="pid:[1]"):
            run_lock.acquire(self.lock, self.a, now=1000.0)
        os.utime(self.a, (1000.0, 1000.0))
        self.assertEqual(run_lock.acquire(self.lock, self.b, now=1100.0)["status"], "busy")

    def test_force_release_and_the_command_line(self):
        run_lock.acquire(self.lock, self.a)
        self.assertEqual(run_lock.release(self.lock, force=True)["status"], "released")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(run_lock.main(["--lock", self.lock, "acquire", "--run-dir", self.a]), 0)
            self.assertEqual(run_lock.main(["--lock", self.lock, "acquire", "--run-dir", self.b]), 1)
            self.assertEqual(run_lock.main(["--lock", self.lock, "status"]), 0)
        self.assertIn('"status": "busy"', out.getvalue())


class GpuStatusTest(unittest.TestCase):
    """scripts/gpu_status.py on fake KFD and DRM trees whose node order differs from the PCI order."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.kfd, self.drm = Path(tmp.name) / "kfd", Path(tmp.name) / "drm"
        nodes = self.kfd / "topology" / "nodes"
        # Two CPU nodes, then the GPUs in node order: HIP 0 is node 2, whose PCI bus (0x75) comes last
        for node, gpu_id, bus, minor in [(0, 0, 0, 0), (1, 0, 0, 0), (2, 111, 0x75, 128), (3, 222, 0x05, 136),
                                         (4, 333, 0x65, 144)]:
            (nodes / str(node)).mkdir(parents=True)
            (nodes / str(node) / "gpu_id").write_text("%d\n" % gpu_id)
            (nodes / str(node) / "properties").write_text("location_id %d\ndomain 0\ngfx_target_version %d\n"
                                                          "drm_render_minor %d\n" % (bus << 8, 90500 if gpu_id else 0, minor))
        self.use(128, 0.1, 0)
        self.use(136, 88, 100)
        self.use(144, 0.1, 0)
        for pid, gpu_id, size in [(4242, 222, 4096 * 2 ** 20), (5151, 333, 2 ** 19)]:  # 4 GiB on HIP 1, half a MiB on HIP 2
            (self.kfd / "proc" / str(pid)).mkdir(parents=True)
            (self.kfd / "proc" / str(pid) / ("vram_%d" % gpu_id)).write_text("%d\n" % size)

    def use(self, minor, vram_pct, busy, total=288 * 2 ** 30):
        dev = self.drm / ("renderD%d" % minor) / "device"
        dev.mkdir(parents=True, exist_ok=True)
        (dev / "mem_info_vram_total").write_text("%d\n" % total)
        (dev / "mem_info_vram_used").write_text("%d\n" % int(total * vram_pct / 100))
        (dev / "gpu_busy_percent").write_text("%d\n" % busy)

    def run_main(self, *args, env=None):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = gpu_status.main(["--kfd", str(self.kfd), "--drm", str(self.drm), "--samples", "1", *args],
                                 env={} if env is None else env)
        return rc, json.loads(out.getvalue())

    def test_hip_numbers_follow_the_kfd_node_order_not_the_pci_address(self):
        rc, out = self.run_main()
        self.assertEqual(rc, 0)
        self.assertEqual([(r["hip"], r["node"], r["pci"], r["arch"]) for r in out["gpus"]],
                         [(0, 2, "0000:75:00.0", "gfx950"), (1, 3, "0000:05:00.0", "gfx950"), (2, 4, "0000:65:00.0", "gfx950")])
        self.assertEqual([(r["vram_pct"], r["busy_pct"], r["in_use"]) for r in out["gpus"]],
                         [(0.1, 0, False), (88.0, 100, True), (0.1, 0, False)])
        self.assertEqual([r["pids"] for r in out["gpus"]], [{}, {"4242": 4096}, {"5151": 1}],
                         "half a MiB shows as 1: the pids name holders and decide nothing")

    def test_a_gpu_is_in_use_from_5_percent_of_its_memory_or_of_its_busy_time(self):
        rc, out = self.run_main("--check", "all")
        self.assertEqual((rc, [r["hip"] for r in out["busy"]]), (1, [1]))
        self.assertEqual(self.run_main("--check", "0,2")[0], 0)
        for vram, busy, rc in [(4.9, 4, 0), (0.1, 5, 1), (5, 0, 1)]:
            self.use(128, vram, busy)
            self.assertEqual(self.run_main("--check", "0")[0], rc, "VRAM %s%%, GPU %s%%" % (vram, busy))
        rc, out = self.run_main("--check", "7")
        self.assertEqual((rc, out["missing"]), (1, [7]))

    def test_a_gpu_whose_use_cannot_be_read_is_not_idle(self):
        (self.drm / "renderD144" / "device" / "gpu_busy_percent").unlink()
        rc, out = self.run_main("--check", "2")
        self.assertEqual((rc, out["unknown"]), (1, [2]))

    def test_what_it_cannot_tell_stops_it(self):
        for args, env, says in [(["--check", "0-3"], {}, "comma-separated"),
                                (["--check", "1 0"], {}, "comma-separated"),  # not "10", nor GPU 1 alone
                                (["--check", ""], {}, "comma-separated"),
                                (["--check", " "], {}, "comma-separated"),
                                (["--check", "0,,2"], {}, "comma-separated"),
                                (["--check", "all"], {"ROCR_VISIBLE_DEVICES": "1,2"}, "ROCR_VISIBLE_DEVICES is set ('1,2')"),
                                (["--check", "all"], {"ROCR_VISIBLE_DEVICES": ""}, "ROCR_VISIBLE_DEVICES is set ('')")]:
            rc, out = self.run_main(*args, env=env)
            self.assertEqual(rc, 2, args)
            self.assertIn(says, out["error"])
        self.assertEqual(self.run_main("--check", " 0, 2 ")[0], 0, "spaces around a number are fine")
        (self.kfd / "topology" / "nodes" / "3" / "gpu_id").write_text("")  # dropped, HIP 2 would become HIP 1
        rc, out = self.run_main("--check", "all")
        self.assertEqual(rc, 2)
        self.assertIn("node 3", out["error"])
        shutil.rmtree(self.kfd / "topology")
        rc, out = self.run_main("--check", "all")
        self.assertEqual(rc, 2)
        self.assertIn("no GPU", out["error"])


class BaselineCacheTest(unittest.TestCase):
    """scripts/baseline_cache.py: what a fingerprint covers, what a store keeps and what a hit restores."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.model = self.root / "model"
        self.model.mkdir()
        (self.model / "config.json").write_text('{"num_hidden_layers": 36}')
        (self.model / "model.safetensors").write_bytes(b"\0" * 64)
        self.server = self.root / "server.sh"
        self.server.write_text("python -m sglang.launch_server --tp 1\n")
        self.client = self.root / "client.sh"
        self.client.write_text("python -m sglang.bench_serving --num-prompts 64\n")
        self.harness = self.root / "eval_accuracy.sh"
        self.harness.write_text("evalscope eval --datasets gsm8k\n")
        self.accuracy = self.root / "accuracy.sh"
        self.accuracy.write_text('ENABLE_THINKING="${ENABLE_THINKING:-1}"\n')
        self.evalscope = self.install_evalscope("1.2.0")
        self.env = {"INFERPILOT_IMAGE": "rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261118", "JUDGE_MODEL": "Claude-Opus-5"}
        self.run_dir = self.root / "run"
        self.write_baseline(self.run_dir, ["gsm8k"], client=True)
        self.cache = str(self.root / "cache")

    def install_evalscope(self, version):
        """An evalscope in a venv of its own, as the bootstrap installs it."""
        venv = self.root / f"evalscope-{version}"
        (venv / "bin").mkdir(parents=True)
        (venv / "lib" / "python3.10" / "site-packages" / f"evalscope-{version}.dist-info").mkdir(parents=True)
        (venv / "bin" / "evalscope").write_text("#!/bin/sh\n")
        return str(venv / "bin" / "evalscope")

    def write_baseline(self, run_dir, sets, client, score=0.91):
        (run_dir / "accuracy").mkdir(parents=True, exist_ok=True)
        (run_dir / "accuracy" / "summary.txt").write_text("".join(
            f"baseline {s}: accept_length=[None] aggregate={{'score': {score}}} dir=baseline_{s}/x\n" for s in sets))
        summary = {"accuracy": {s: score for s in sets}, "times": {"launch_s": 400, "gsm8k_s": 500}}
        if client:
            (run_dir / "bench" / "baseline" / "1").mkdir(parents=True, exist_ok=True)
            (run_dir / "bench" / "baseline" / "1" / "result.json").write_text('{"output_throughput": 1000}')
            summary["perf"] = {"runs": [1000, 1010], "spread": "1%"}
        (run_dir / "baseline.json").write_text(json.dumps(summary))

    def key(self, env=None, **over):
        a = {"commit": "a" * 40, "model": str(self.model), "server_script": str(self.server),
             "client_script": str(self.client), "accuracy_script": str(self.accuracy), "workload": "vllm-49406 c1",
             "sets": "gsm8k", "harness": str(self.harness),
             "evalscope": self.evalscope, "gpu": "gfx950 MI355X", "image": self.env["INFERPILOT_IMAGE"], "extra": "gpus=1",
             **over}
        return baseline_cache.key_of(argparse.Namespace(**a), self.env if env is None else env)

    def store(self, key=None, run_dir=None, now=1000.0, env=None):
        return baseline_cache.store(self.cache, key or self.key(), str(run_dir or self.run_dir), now=now,
                                    env=self.env if env is None else env)

    def hit(self, key=None, now=2000.0):
        return baseline_cache.lookup(self.cache, key or self.key(), 7, now=now)["hit"]

    def published(self):
        return list(Path(self.cache).rglob("meta.json")) if Path(self.cache).exists() else []

    def test_a_hit_restores_accuracy_and_performance_at_their_paths(self):
        self.assertTrue(self.store()["stored"])
        again = self.root / "run2"
        res = baseline_cache.lookup(self.cache, self.key(), 7, restore_to=str(again), now=2000.0)
        self.assertTrue(res["hit"])
        self.assertEqual(res["run_dir"], str(self.run_dir))
        self.assertIn("0.91", (again / "accuracy" / "summary.txt").read_text())
        self.assertTrue((again / "bench" / "baseline" / "1" / "result.json").exists(), "bench/baseline keeps its path")
        self.assertEqual(json.loads((again / "baseline.json").read_text())["times"]["launch_s"], 400)

    def test_the_fingerprint_covers_what_the_numbers_depend_on(self):
        self.store()
        self.assertTrue(self.hit())
        for what, key in [
            ("another GPU of the same architecture", self.key(gpu="gfx950 MI350X")),
            ("more accuracy sets", self.key(sets="gsm8k gpqa_diamond simple_qa")),
            ("another image", self.key(image="rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261120")),
            ("another judge", self.key(env={**self.env, "JUDGE_MODEL": "gpt-5"})),
            ("thinking off", self.key(env={**self.env, "ENABLE_THINKING": "0"})),
            ("another evalscope", self.key(evalscope=self.install_evalscope("1.3.0"))),
            ("another commit", self.key(commit="c" * 40)),
        ]:
            self.assertFalse(self.hit(key), what)
        self.assertEqual(self.key(sets="gsm8k gpqa_diamond simple_qa"), self.key(sets="simple_qa gsm8k gpqa_diamond"),
                         "the order of the sets does not matter")
        for path, edit in [(self.model / "config.json", '{"num_hidden_layers": 48}'),  # another checkpoint, same path
                           (self.server, "python -m sglang.launch_server --tp 2\n"),
                           (self.accuracy, 'ENABLE_THINKING="${ENABLE_THINKING:-0}"\n'),  # the rendered settings
                           (self.harness, "sgl-eval gsm8k\n")]:
            before = path.read_text()
            path.write_text(edit)
            self.assertFalse(self.hit(), f"{path.name} edited")
            path.write_text(before)
            self.assertTrue(self.hit(), f"{path.name} as it was")

    def test_nothing_is_cached_without_a_known_image_or_evalscope_version(self):
        for key, why in [(self.key(image=""), "the running image is unknown"),
                         (self.key(evalscope=str(self.root / "no-evalscope")), "the evalscope version is unknown")]:
            self.assertEqual(self.store(key)["reason"], why)
            self.assertEqual(baseline_cache.lookup(self.cache, key, 7)["reason"], why)
        self.assertEqual(self.published(), [])
        self.assertTrue(self.store(self.key(sets="", evalscope="", accuracy_script=""))["stored"],
                        "performance alone needs no evalscope and no accuracy script")

    def test_an_incomplete_or_failed_baseline_is_never_stored(self):
        self.assertEqual(self.store(self.key(sets="gsm8k simple_qa"))["reason"], "no score for simple_qa",
                         "a set the harness skipped (no judge) or that failed has no line in summary.txt")
        self.assertEqual(self.store(env={**self.env, "LIMIT": "5"})["reason"], "LIMIT is set: a smoke test, not a baseline")
        summary = json.loads((self.run_dir / "baseline.json").read_text())
        (self.run_dir / "baseline.json").write_text(json.dumps({**summary, "perf": {"runs": [1000]}}))
        self.assertEqual(self.store()["reason"], "baseline.json has fewer than two client runs")
        (self.run_dir / "baseline.json").write_text(json.dumps({**summary, "times": {}}))
        self.assertEqual(self.store()["reason"], "baseline.json has no times")
        shutil.rmtree(self.run_dir / "bench")
        self.assertEqual(self.store()["reason"], f"{os.path.join('bench', 'baseline')} is missing")
        self.assertEqual(self.published(), [])

    def test_a_task_without_a_client_stores_its_accuracy_alone(self):
        run = self.root / "accuracy-only"
        self.write_baseline(run, ["gsm8k"], client=False)
        out = self.store(self.key(client_script=""), run_dir=run)
        self.assertTrue(out["stored"], out)
        self.assertEqual(out["files"], ["baseline.json", "accuracy"])

    def test_a_store_that_fails_halfway_leaves_nothing(self):
        with mock.patch.object(baseline_cache.shutil, "copytree", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store()
        self.assertEqual([p for p in Path(self.cache).rglob("*") if p.is_file()], [])

    def test_two_stores_in_the_same_second_keep_their_own_files(self):
        first = self.store()
        self.write_baseline(self.run_dir, ["gsm8k"], client=True, score=0.92)
        second = self.store()
        self.assertNotEqual(first["dir"], second["dir"])
        self.assertIn("0.91", (Path(first["dir"]) / "accuracy" / "summary.txt").read_text())
        self.assertIn("0.92", (Path(second["dir"]) / "accuracy" / "summary.txt").read_text())
        self.assertFalse(list(Path(self.cache).rglob("meta.json.part")))

    def test_a_local_copy_of_a_set_is_fingerprinted_by_its_questions(self):
        """A local copy of longbench_v2 (LONGBENCH_LOCAL_PATH) is the part of the set a model's context holds
        (knowledge/acceptance.md §1.1). Its path says nothing of what is at it: a copy written again there, for
        another context, is another set, and one with as many questions passes every count. So the questions are
        in the fingerprint by content, and a copy that cannot be read vouches for nothing."""
        copy = self.root / "longbench_fit"
        copy.mkdir()
        questions = copy / "default_test.jsonl"
        first = '{"_id": "a", "length": "short"}\n{"_id": "b", "length": "short"}\n'
        questions.write_text(first)
        env, sets = {**self.env, "LONGBENCH_LOCAL_PATH": str(copy)}, "gsm8k longbench_v2"
        self.write_baseline(self.run_dir, sets.split(), client=True)
        key = self.key(env=env, sets=sets)
        self.assertEqual(key["local_copy"], hashlib.sha256(first.encode()).hexdigest())
        self.assertEqual(key["eval_env"]["LONGBENCH_LOCAL_PATH"], str(copy), "the path is in the fingerprint as it was")
        self.assertTrue(self.store(key, env=env)["stored"])
        self.assertTrue(self.hit(self.key(env=env, sets=sets)))
        # as many questions, and others: the counts are the same, and the baseline is not this set's
        questions.write_text('{"_id": "c", "length": "short"}\n{"_id": "d", "length": "short"}\n')
        self.assertFalse(self.hit(self.key(env=env, sets=sets)), "a copy written again at the same path takes the old baseline")
        questions.write_text(first)
        self.assertTrue(self.hit(self.key(env=env, sets=sets)), "the questions as they were")
        # the same questions at another path are another fingerprint, as before
        moved = self.root / "longbench_moved"
        shutil.copytree(copy, moved)
        self.assertFalse(self.hit(self.key(env={**env, "LONGBENCH_LOCAL_PATH": str(moved)}, sets=sets)))
        # a copy whose questions cannot be read: nothing is looked up, and nothing stored
        questions.unlink()
        gone = self.key(env=env, sets=sets)
        why = "the questions of the local copy of longbench_v2 cannot be read ($LONGBENCH_LOCAL_PATH/default_test.jsonl)"
        self.assertEqual(gone["local_copy"], "")
        self.assertEqual(baseline_cache.lookup(self.cache, gone, 7, now=2000.0), {"hit": False, "reason": why})
        self.assertEqual(self.store(gone, env=env), {"stored": False, "reason": why})
        self.assertEqual(len(self.published()), 1, "the one entry is the readable copy's")
        # No copy is measured: the fingerprint is what it was, and what is stored under it stays. The set from
        # the hub has its 503 questions, and a baseline without the set reads no copy, whatever the variable says.
        fields = {"commit", "model", "model_files", "server_script", "client_script", "workload", "sets", "accuracy_script",
                  "harness", "eval_env", "evalscope", "gpu", "image", "extra", "policy"}
        for what, plain in [("the set from the hub", self.key(sets=sets)), ("no such set", self.key(env=env)),
                            ("no accuracy sets", self.key(env=env, sets="", evalscope="", accuracy_script=""))]:
            self.assertEqual(set(plain), fields, what)
        self.assertEqual(set(self.key(env=env, sets=sets)), fields | {"local_copy"})

    def test_a_file_is_fingerprinted_whole_however_long_it_is(self):
        long = self.root / "long.jsonl"
        data = (b"0123456789abcdef" * 65536) * 3 + b"the last line\n"  # three blocks of a megabyte, and a rest
        long.write_bytes(data)
        self.assertEqual(baseline_cache.sha_of(str(long)), hashlib.sha256(data).hexdigest())
        self.assertEqual(baseline_cache.sha_of(""), "", "no file, as a task without a client has none")

    def test_an_entry_measured_under_an_older_rule_is_measured_again(self):
        older = {k: v for k, v in self.key().items() if k != "policy"}  # stored before every GPU had to be idle
        self.assertTrue(self.store(older)["stored"])
        self.assertTrue(baseline_cache.lookup(self.cache, older, 7, now=2000.0)["hit"])
        self.assertFalse(self.hit(), "the current rule misses it")

    def test_an_old_entry_is_not_used_and_goes_at_the_next_store(self):
        old = self.store(now=1000.0)
        self.assertFalse(self.hit(now=1000.0 + 8 * 86400))
        self.store(now=1000.0 + 8 * 86400)
        self.assertFalse(Path(old["dir"]).exists())

    def test_the_command_line(self):
        common = ["--cache", self.cache, "--commit", "b" * 40, "--model", str(self.model), "--server-script",
                  str(self.server), "--client-script", str(self.client), "--sets", "gsm8k", "--gpu", "gfx950 MI355X",
                  "--evalscope", self.evalscope]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(baseline_cache.main(["lookup", *common], env=self.env), 1)
            self.assertEqual(baseline_cache.main(["store", *common, "--run-dir", str(self.run_dir)], env=self.env), 0)
            self.assertEqual(baseline_cache.main(["lookup", *common, "--restore-to", str(self.root / "run3")], env=self.env), 0)
        self.assertTrue((self.root / "run3" / "baseline.json").exists())
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit):
            baseline_cache.main(["lookup", *["origin/main" if x == "b" * 40 else x for x in common]], env=self.env)
        self.assertIn("full SHA", err.getvalue())


class LeakScanTest(unittest.TestCase):
    """scripts/leak_scan.py on a throwaway repository."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "a.py").write_text("x = 1\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "base", cwd=self.repo)
        self.base = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                   text=True, check=True).stdout.strip()

    def commit(self, text, message="change", author="Jane Doe <jane@users.noreply.github.com>"):
        (self.repo / "a.py").write_text("x = 1\n" + text)
        name, email = author[:-1].split(" <")
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=%s" % name, "-c", "user.email=%s" % email,
                        "commit", "-q", "-am", message], check=True, capture_output=True)

    def scan(self, *extra):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = leak_scan.main(["--repo", str(self.repo), "--base", self.base, "--host", "gpu-node-17", *extra])
        return rc, json.loads(out.getvalue())

    def test_a_clean_branch_passes_and_rocm_paths_are_public(self):
        self.commit('LIB = "/opt/rocm/lib"\n')
        self.assertEqual(self.scan(), (0, {"leaks": [], "identities": []}))

    def test_local_paths_host_names_and_root_are_found(self):
        self.commit('MODEL = "/data/models/Qwen3-8B"\n', message="measured on gpu-node-17", author="root <root@gpu-node-17>")
        body = self.repo / "pr_body.md"
        body.write_text("Results\n\nlogs in /home/alice/run\n")
        rc, out = self.scan("--body", str(body))
        self.assertEqual(rc, 1)
        head = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
        self.assertEqual([f["where"] for f in out["leaks"]][0], "%s a.py:2" % head[:10])
        self.assertTrue(any(f["where"].startswith("commit ") for f in out["leaks"]), out)
        self.assertIn("%s:3" % body, [f["where"] for f in out["leaks"]])
        self.assertEqual(out["identities"], ["root <root@gpu-node-17>"])

    def test_a_path_upstream_carries_and_one_under_tmp_or_opt_are_public(self):
        (self.repo / "ci.py").write_text('os.environ.setdefault("HF_HOME", "/data2/models/huggingface")\n')
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "AMD CI's model location", cwd=self.repo)
        self.base = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                   text=True, check=True).stdout.strip()
        self.commit('HF_HOME = "/data2/models/huggingface"\nOUT = "/tmp/sglang_test"\nPY = "/opt/conda/bin/python"\n')
        self.assertEqual(self.scan(), (0, {"leaks": [], "identities": []}))
        self.commit('MODEL = "/data2/models/Qwen3-8B"\nLOG = "/tmp/gpu-node-17/run.log"\n')
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]),
                         (1, ['MODEL = "/data2/models/Qwen3-8B"', 'LOG = "/tmp/gpu-node-17/run.log"']),
                         "a path new to the repository, and the host name even under /tmp")
        self.assertEqual(self.scan("--allow", "/data2/models/Qwen3-8B", "--allow", "gpu-node-17")[0], 0)

    def test_an_internal_site_in_a_url_and_every_entry_of_a_path_list_are_found(self):
        self.commit('BUG = "https://jira.example/browse/ABC-1"\nENV = "PYTHONPATH=/opt/a:/home/alice/x"\n'
                    'LIBS = "/opt/rocm/lib:/home/alice/aiter/build"\nPR = "https://github.com/sgl-project/sglang/pull/1"\n',
                    message="as in https://confluence.example/pages/123")
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]),
                         (1, ['BUG = "https://jira.example/browse/ABC-1"', 'ENV = "PYTHONPATH=/opt/a:/home/alice/x"',
                              'LIBS = "/opt/rocm/lib:/home/alice/aiter/build"', "as in https://confluence.example/pages/123"]),
                         "a public URL is no finding")

    def test_the_company_network_is_found_and_public_amd_sites_are_not(self):
        # In pieces: tests/test_hygiene.py keeps each of these out of this repository's own files.
        lines = ["https://ci" + ".internal/build/42", "https://acme." + "atlassian.net/browse/ABC-1",
                 "https://corp." + "sharepoint.com/sites/private", "https://wiki." + "amd.com/x",
                 "curl http://10." + "1.2.3:8000/v1/models", "jane@ci" + ".internal"]
        self.commit("".join("# %s\n" % line for line in lines + ["https://rocm.docs.amd.com/en/latest/"]))
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]), (1, ["# %s" % line for line in lines]))

    def test_a_path_after_an_option_or_in_a_shell_default_is_found(self):
        self.commit('CFLAGS = "-I/home/alice/include"\nMODEL = "${MODEL_DIR:-/data/models/m}"\nLOG = "/data/opt/rocm"\n'
                    'LIBS = "-L/opt/rocm/lib"\nREL = "sgl-I/home/alice"\n')
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]),
                         (1, ['CFLAGS = "-I/home/alice/include"', 'MODEL = "${MODEL_DIR:-/data/models/m}"', 'LOG = "/data/opt/rocm"']),
                         "/opt is public wherever it is, and a relative path is no path")

    def test_root_in_a_commit_message_is_found(self):
        self.commit("y = 2\n", message="change\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n"
                                       "Signed-off-by: root <root@a1b2c3d4e5f6>")
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]), (1, ["Signed-off-by: root <root@a1b2c3d4e5f6>"]))

    def test_a_file_git_does_not_diff_and_a_byte_that_is_not_utf8_are_read(self):
        (self.repo / ".gitattributes").write_text("*.cfg -diff\n")
        (self.repo / "run.cfg").write_text("model=/home/alice/secret\n")
        (self.repo / "b.py").write_bytes(b"# caf\xe9\nM = '/home/alice/m'\n")
        git("add", "-A", cwd=self.repo)
        self.commit("")
        rc, out = self.scan()
        self.assertEqual((rc, sorted(f["text"] for f in out["leaks"])), (1, ["M = '/home/alice/m'", "model=/home/alice/secret"]))

    def test_the_name_of_an_added_or_renamed_file_is_found(self):
        (self.repo / "logs").mkdir()
        (self.repo / "logs" / "gpu-node-17.txt").write_text("")
        (self.repo / "trace.json").write_text("{}\n")
        git("add", "-A", cwd=self.repo)
        self.commit("", message="an empty log")
        git("mv", "trace.json", "trace_gpu-node-17_1.json", cwd=self.repo)
        self.commit("", message="the trace renamed")
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]), (1, ["logs/gpu-node-17.txt", "trace_gpu-node-17_1.json"]))

    def test_an_identity_with_the_host_name_or_an_internal_site_is_found(self):
        site = "jane@ci" + ".internal"
        self.commit("y = 2\n", author="gpu-node-17 <jane@users.noreply.github.com>")
        self.commit("y = 3\n", author="Jane <%s>" % site)
        rc, out = self.scan()
        self.assertEqual((rc, out["identities"]), (1, ["Jane <%s>" % site, "gpu-node-17 <jane@users.noreply.github.com>"]))

    def test_an_internal_host_by_name_is_found_and_a_module_path_is_not(self):
        lines = ["HOST=ci" + ".internal", "ssh ci" + ".internal"]
        self.commit("".join("%s\n" % line for line in lines
                            + ["from google.protobuf.internal import builder", "t = list(self.unique_id.internal)",
                               "code = grpc.StatusCode.INTERNAL"]))
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]), (1, lines))

    def test_the_network_inside_a_public_path_is_found(self):
        lines = ["LOG = '/tmp/10." + "1.2.3/run.log'", "CACHE = '/opt/wiki." + "amd.com/cache'"]
        self.commit("".join("%s\n" % line for line in lines))
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]), (1, lines))

    def test_a_carriage_return_or_a_vertical_tab_inside_a_line_hides_nothing(self):
        (self.repo / "log.txt").write_bytes(b"progress\rmodel=/home/alice/private\na\x0bLOG=/home/alice/log\n")
        git("add", "-A", cwd=self.repo)
        self.commit("")
        rc, out = self.scan()
        self.assertEqual((rc, len(out["leaks"])), (1, 2))

    def test_a_sibling_in_the_cluster_is_found(self):
        self.commit("ssh gpu-node-18\nARGS = '--dist-init-addr gpu-node-18:5000'\nGPUS = 'gpu-nodes'\n")
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]),
                         (1, ["ssh gpu-node-18", "ARGS = '--dist-init-addr gpu-node-18:5000'"]),
                         "a word that only starts like the cluster's names is none")

    def test_a_shell_default_without_a_colon_and_a_file_uri_are_read_as_paths(self):
        self.commit("MODEL=${MODEL_DIR-/data/models/m}\nTMP = 'file:///tmp/sglang/x'\nLIB = 'file:///opt/rocm/lib'\n"
                    "HOME = 'file:///home/alice/x'\n")
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]),
                         (1, ["MODEL=${MODEL_DIR-/data/models/m}", "HOME = 'file:///home/alice/x'"]),
                         "/tmp and /opt stay public in a file URI")

    def test_more_storage_roots_are_local(self):
        lines = ["/scratch/alice/x", "/raid/alice/models", "--model-path /models/DeepSeek-V4.1-Flash", "/nfs_home/alice/x",
                 "/export/alice/x", "/work/alice/x", "/kmd3/alice/x"]
        self.commit("".join("%s\n" % line for line in lines))
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]), (1, lines))

    def test_the_default_host_is_the_name_without_its_domain(self):
        self.commit("ssh gpu-node-17\n")
        out = io.StringIO()
        with mock.patch("socket.gethostname", return_value="gpu-node-17.cluster.example"), redirect_stdout(out):
            rc = leak_scan.main(["--repo", str(self.repo), "--base", self.base])
        self.assertEqual((rc, [f["text"] for f in json.loads(out.getvalue())["leaks"]]), (1, ["ssh gpu-node-17"]))

    def test_an_added_line_that_reads_like_a_file_header_is_content(self):
        self.commit("++ /home/alice/private\n")
        rc, out = self.scan()
        self.assertEqual((rc, [f["text"] for f in out["leaks"]]), (1, ["++ /home/alice/private"]))

    def test_an_external_diff_tool_cannot_hide_a_line(self):
        self.commit('LOG = "/home/alice/run.log"\n')
        subprocess.run(["git", "-C", str(self.repo), "config", "diff.external", "true"], check=True)
        self.assertEqual(self.scan()[0], 1)

    def test_a_line_a_later_commit_removed_is_still_found(self):
        self.commit('LOG = "/home/alice/run.log"\n', message="first try")
        first = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
        self.commit("", message="drop the log path")
        rc, out = self.scan()
        self.assertEqual(rc, 1)
        self.assertEqual([f["where"] for f in out["leaks"]], ["%s a.py:2" % first[:10]])


class RetryTest(unittest.TestCase):
    """scripts/retry.py: a step of a scan's collection is run until it ends well, three more times at most, and one
    that does not is the scan's error, with the reason."""

    # a step that fails until it has been run `good` times: it counts its runs in a file
    STEP = ("import sys; from pathlib import Path; p = Path(sys.argv[1]); n = int(p.read_text() or 0) + 1 if p.exists() else 1; "
            "p.write_text(str(n)); print('out %d' % n) if sys.argv[3:] else None; "
            "sys.exit(0) if n >= int(sys.argv[2]) else (print('reading the issues\\nGitHub gave a part of it, try %d\\n' % n, file=sys.stderr), sys.exit(4))")

    def step(self, good, *args):
        """(exit code, the times the step ran, the log's lines without their times, what retry said on stderr)"""
        with tempfile.TemporaryDirectory() as tmp:
            runs, log = Path(tmp) / "runs", Path(tmp) / "collect.log"
            with redirect_stderr(io.StringIO()) as err, mock.patch.object(retry, "rest") as sleep:
                rc = retry.main(["--name", "issues", "--log", str(log), *args, "--", sys.executable, "-c", self.STEP, str(runs), str(good)])
            lines = [line.split(" ", 1)[1] for line in log.read_text().splitlines()]
            self.assertTrue(all(re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z ", line) for line in log.read_text().splitlines()))
            return rc, int(runs.read_text()), lines, err.getvalue(), [c.args[0] for c in sleep.call_args_list]

    def test_a_step_that_ends_well_is_run_once(self):
        rc, runs, log, said, waits = self.step(1)
        self.assertEqual((rc, runs, log, waits), (0, 1, ["issues: collected"], []))

    def test_a_step_that_fails_is_said_and_run_again(self):
        rc, runs, log, said, waits = self.step(3)
        self.assertEqual((rc, runs, waits), (0, 3, [20, 40]), "the pause grows with the attempt")
        self.assertEqual(log, ["issues: attempt 1 failed (exit 4: GitHub gave a part of it, try 1); retry 1 of 3 in 20 s",
                               "issues: attempt 2 failed (exit 4: GitHub gave a part of it, try 2); retry 2 of 3 in 40 s",
                               "issues: collected on retry 2"])
        self.assertIn("retry: issues: attempt 1 failed", said, "said on stderr as well, where whoever runs the scan reads it")
        self.assertIn("GitHub gave a part of it, try 1\n", said, "and what the step itself said is passed on")
        self.assertEqual(self.step(4)[:2], (0, 4), "the third retry is the last")

    def test_a_step_that_still_fails_after_three_retries_is_the_scans_error(self):
        rc, runs, log, said, waits = self.step(9)
        self.assertEqual((rc, runs, waits), (4, 4, [20, 40, 60]), "its own exit code, after the first attempt and three more")
        self.assertEqual(log[-1], "issues: not collected after 3 retries (exit 4: GitHub gave a part of it, try 4)")
        self.assertTrue(said.rstrip().endswith("retry: issues: not collected after 3 retries (exit 4: GitHub gave a part of it, try 4)"),
                        "the last line says which step, after how many retries, and why")
        rc, runs, log, said, waits = self.step(9, "--retries", "1", "--wait", "0")
        self.assertEqual((rc, runs, waits, log[-1]), (4, 2, [0], "issues: not collected after 1 retry (exit 4: GitHub gave a part of it, try 2)"))
        self.assertEqual(self.step(9, "--retries", "0")[:2], (4, 1))

    def test_what_the_step_writes_is_the_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([sys.executable, str(SCRIPTS / "retry.py"), "--name", "ci", "--wait", "0", "--", sys.executable, "-c", self.STEP,
                                   str(Path(tmp) / "runs"), "2", "aloud"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (0, "out 1\nout 2\n"), "its stdout is passed on, of every attempt")
        self.assertIn("retry: ci: collected on retry 1", done.stderr)

    def test_a_step_that_cannot_run_has_failed(self):
        with redirect_stderr(io.StringIO()) as err, mock.patch.object(retry, "rest"):
            rc = retry.main(["--name", "upstream", "--retries", "1", "--", "/no/such/command"])
        self.assertEqual(rc, 127)
        self.assertIn("upstream: not collected after 1 retry (exit 127: cannot be started: ", err.getvalue())
        with redirect_stderr(io.StringIO()) as err, mock.patch.object(retry, "rest"):
            rc = retry.main(["--name", "dashboard", "--retries", "0", "--", sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"])
        self.assertEqual(rc, 137, "one a signal ended has no exit code of its own: 128 and the signal's number, as a shell gives it")
        self.assertIn("dashboard: not collected after 0 retries (exit 137: ended by signal 9 (SIGKILL))", err.getvalue())
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            retry.main(["--name", "ci", "--"])

    def test_a_step_that_hangs_is_stopped_and_has_failed(self):
        """A fetch that never answers ends neither well nor badly: an attempt that runs longer than it may is
        stopped, said, and run again like one that failed."""
        hang = [sys.executable, "-c", "import sys, time; print('fetching', file=sys.stderr, flush=True); time.sleep(15)"]
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()) as err, mock.patch.object(retry, "rest"):
            log = Path(tmp) / "collect.log"
            rc = retry.main(["--name", "main", "--log", str(log), "--retries", "1", "--timeout", "0.5", "--", *hang])
            lines = [line.split(" ", 1)[1] for line in log.read_text().splitlines()]
        self.assertLess(time.monotonic() - started, 20, "each attempt is stopped after its time")
        self.assertEqual((rc, lines), (124, ["main: attempt 1 failed (exit 124: stopped: still running after 0.5 s); retry 1 of 1 in 20 s",
                                             "main: not collected after 1 retry (exit 124: stopped: still running after 0.5 s)"]))
        # (one that ends in time is not touched, and no limit is no limit)
        quick = [sys.executable, "-c", "pass"]
        with redirect_stderr(io.StringIO()):
            self.assertEqual((retry.main(["--name", "ci", "--timeout", "30", "--", *quick]), retry.main(["--name", "ci", "--timeout", "0", "--", *quick])), (0, 0))

    # a step that starts two processes of its own, one of them in a session of its own (as setsid or nohup starts
    # one), which outlive it by a minute unless they are stopped, and says which: then it hangs, or fails, as it is told
    CHILD = ("import subprocess, sys, time; from pathlib import Path; "
             "kids = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=apart) for apart in (False, True)]; "
             "Path(sys.argv[1]).write_text('%d %d %d' % (__import__('os').getpid(), kids[0].pid, kids[1].pid)); "
             "time.sleep(60) if sys.argv[2] == 'hang' else sys.exit(3)")

    @staticmethod
    def running(pid):
        """Whether a process is still there and not just waiting to be reaped."""
        try:
            return Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    def gone(self, pids, within=5.0):
        end = time.monotonic() + within
        while time.monotonic() < end and any(self.running(p) for p in pids):
            time.sleep(0.05)
        return [p for p in pids if self.running(p)]

    def test_a_step_that_did_not_end_well_leaves_nothing_running(self):
        """A fetch that is stopped, or that fails, may have started processes of its own, which would hold a lock or
        write to the checkout beside the next attempt. What is stopped is the attempt, every process of it: its
        process group, and what left the group for a session of its own, found by the tag it inherited. And when
        this script is stopped itself, its command goes with it."""
        for how, timeout in (("hang", "2"), ("fail", "30")):
            with tempfile.TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()), mock.patch.object(retry, "rest"):
                pids = Path(tmp) / "pids"
                rc = retry.main(["--name", "main", "--retries", "0", "--timeout", timeout, "--", sys.executable, "-c", self.CHILD, str(pids), how])
                step, child, apart = (int(n) for n in pids.read_text().split())
            self.assertEqual(rc, 124 if how == "hang" else 3)
            self.assertEqual(self.gone([step, child, apart]), [], "a step that did %s leaves a process of its own running" % how)
        # The script itself is told to stop while its step runs: the step and its child do not run on without it.
        with tempfile.TemporaryDirectory() as tmp:
            pids = Path(tmp) / "pids"
            script = subprocess.Popen([sys.executable, str(SCRIPTS / "retry.py"), "--name", "main", "--", sys.executable, "-c", self.CHILD, str(pids), "hang"],
                                      stderr=subprocess.DEVNULL)
            end = time.monotonic() + 10
            while time.monotonic() < end and not (pids.exists() and len(pids.read_text().split()) == 3):
                time.sleep(0.05)
            step, child, apart = (int(n) for n in pids.read_text().split())
            script.terminate()
            self.assertEqual(script.wait(timeout=10), 128 + signal.SIGTERM)
            self.assertEqual(self.gone([step, child, apart]), [])
        # Killed outright, the script stops nothing itself: the attempt's leader, which looks every half second
        # whether the script is still there, ends the attempt, itself with it.
        with tempfile.TemporaryDirectory() as tmp:
            pids = Path(tmp) / "pids"
            script = subprocess.Popen([sys.executable, str(SCRIPTS / "retry.py"), "--name", "main", "--", sys.executable, "-c", self.CHILD, str(pids), "hang"],
                                      stderr=subprocess.DEVNULL)
            end = time.monotonic() + 10
            while time.monotonic() < end and not (pids.exists() and len(pids.read_text().split()) == 3):
                time.sleep(0.05)
            step, child, apart = (int(n) for n in pids.read_text().split())
            leader = int(Path("/proc/%d/stat" % step).read_text().rsplit(")", 1)[1].split()[1])
            self.assertNotEqual(leader, script.pid, "the command runs under the attempt's leader")
            script.kill()
            self.assertEqual(script.wait(timeout=10), -signal.SIGKILL)
            self.assertEqual(self.gone([leader, step, child, apart]), [])
        # (the tag is each attempt's own: what another attempt, or another script, runs is not stopped with it)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env={**os.environ, retry.TAG: "another"})
        try:
            retry.sweep("this-one")
            time.sleep(0.2)
            self.assertIsNone(other.poll())
            self.assertEqual(retry.tagged("another"), [other.pid])
        finally:
            other.kill()
            other.wait()

    def test_the_time_left_is_read_once_for_an_attempt(self):
        """The deadline may pass between the look that lets an attempt begin and the one that gives it its limit:
        read twice, the time left would be none the second time, which is what no deadline looks like, and the
        attempt would have all the time of its own. It is read once, and that is the attempt's limit."""
        real = retry.dt.datetime
        start = real(2026, 12, 1, 6, 0, 0, tzinfo=retry.dt.timezone.utc)
        looks = []

        class Clock:
            strptime = staticmethod(real.strptime)

            @staticmethod
            def now(tz=None):  # ten seconds before the deadline at the first look, past it at every later one
                looks.append(1)
                return start if len(looks) == 1 else start + retry.dt.timedelta(seconds=60)

        ran = []
        with mock.patch.object(retry.dt, "datetime", Clock), mock.patch.object(retry, "run", lambda command, timeout=0: ran.append(timeout) or (0, [])), \
                redirect_stderr(io.StringIO()):
            rc = retry.main(["--name", "ci", "--timeout", "1800", "--deadline", "2026-12-01T06:00:10Z", "--", "true"])
        self.assertEqual((rc, ran), (0, [10.0]), "the attempt has the ten seconds that were left when it was let begin")

    def test_the_steps_of_a_collection_share_one_deadline(self):
        """Whoever runs the steps has a time of its own to answer in, and a step that gave out is to be said within
        it. No attempt is begun at or after the deadline, one that is running then is stopped, and the step has
        failed, with the reason."""
        def at(seconds):
            return (retry.dt.datetime.now(retry.dt.timezone.utc) + retry.dt.timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")

        past = at(-5)
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()) as err, mock.patch.object(retry, "rest") as rest:
            runs, log = Path(tmp) / "runs", Path(tmp) / "collect.log"
            rc = retry.main(["--name", "issues", "--log", str(log), "--deadline", past, "--", sys.executable, "-c", self.STEP, str(runs), "1"])
            lines = [line.split(" ", 1)[1] for line in log.read_text().splitlines()]
            self.assertEqual((rc, runs.exists(), rest.call_count), (124, False, 0), "past the deadline, the step is not begun")
        self.assertEqual(lines, ["issues: not collected: not begun (out of time: the collection's deadline, %s, has passed)" % past])
        self.assertEqual(err.getvalue(), "retry: %s\n" % lines[0], "the last line on stderr is the error, as ever")
        # one that is running at the deadline is stopped then, whatever time it has of its own, and is not begun again
        hang = [sys.executable, "-c", "import time; time.sleep(15)"]
        started, soon = time.monotonic(), at(2)
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()), mock.patch.object(retry, "rest") as rest:
            log = Path(tmp) / "collect.log"
            rc = retry.main(["--name", "ci", "--log", str(log), "--timeout", "600", "--deadline", soon, "--", *hang])
            lines = [line.split(" ", 1)[1] for line in log.read_text().splitlines()]
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((rc, len(lines), rest.call_count), (124, 1, 0), lines)
        self.assertRegex(lines[0], r"^ci: not collected after 0 retries \(exit 124: stopped: still running after [\d.]+ s\); "
                                   r"out of time: the collection's deadline, %s, has passed$" % soon)
        # One that failed is not begun again when the pause before the retry would reach the deadline: it is not
        # waited for, no retry is announced, and the error has the step's own reason, with the deadline's beside it.
        near = at(15)
        rc, runs, lines, said, waits = self.step(9, "--deadline", near)
        self.assertEqual((rc, runs, waits), (4, 1, []), "the first retry would wait 20 s, and 15 are left")
        self.assertEqual(lines, ["issues: not collected after 0 retries (exit 4: GitHub gave a part of it, try 1); "
                                 "out of time: the collection's deadline, %s, has passed" % near])
        self.assertTrue(said.endswith("retry: %s\n" % lines[-1]), "the last line on stderr is the error")
        rc, runs, lines, said, waits = self.step(9, "--deadline", at(30))
        self.assertEqual((rc, runs, waits), (4, 2, [20.0]), "one retry is in time, and the second, 40 s after it, is not")
        self.assertEqual(lines[0], "issues: attempt 1 failed (exit 4: GitHub gave a part of it, try 1); retry 1 of 3 in 20 s")
        self.assertRegex(lines[-1], r"^issues: not collected after 1 retry \(exit 4: GitHub gave a part of it, try 2\); "
                                    r"out of time: the collection's deadline, \S+, has passed$")
        # (far enough off, it changes nothing; and an empty one is none, as a scout without a limit gives it)
        self.assertEqual(self.step(3, "--deadline", at(3600))[:2], (0, 3))
        self.assertEqual(self.step(3, "--deadline", "")[:2], (0, 3))
        self.assertEqual(self.step(9, "--deadline", at(3600))[2][-1],
                         "issues: not collected after 3 retries (exit 4: GitHub gave a part of it, try 4)")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            retry.main(["--name", "ci", "--deadline", "in an hour", "--", sys.executable, "-c", "pass"])


class ScanCiTest(unittest.TestCase):
    ENTRIES = {
        "test/a.py::A.setUpClass": {"cluster": "ImportError: _check removed", "status": "recurring (new regression since 2026-10-21)",
                                    "error": "ImportError: cannot import name '_check'", "first_seen": "2026-10-22", "last_seen": "2026-10-23",
                                    "job_url": "https://ci/1"},
        "test/b.py::B.test_x": {"cluster": "ImportError: _check removed", "status": "never-passed (rocm720 lane, since 2026-10-20)",
                                "error": "ImportError", "first_seen": "2026-10-22", "last_seen": "2026-10-25"},
        "test/c.py::C.test_y": {"cluster": "runner lost communication", "status": "flaky", "first_seen": "2026-10-24", "last_seen": "2026-10-24"},
    }

    def body(self, state):
        return "## Tracker\nsome table\n<!-- ci-failure-tracker-state: " + json.dumps(state) + " -->\ntrailing text"

    @staticmethod
    def green(failures=(), workflows=None):
        """main as scan_ci.main_status gives it: every AMD workflow with a latest run, and the jobs failing in them."""
        return {"workflows": [{"file": wf, "name": wf, "conclusion": "success", "failed_jobs": 0, "run_at": "2026-11-23T00:00:00Z",
                               "head_sha": "a" * 12, "run_url": "https://github.com/r/1"}
                              for wf in (scan_ci.MAIN_WORKFLOWS if workflows is None else workflows)], "failures": list(failures)}

    def test_what_a_scan_could_not_read_of_the_ci_is_not_the_ci_as_it_is(self):
        """A scan takes what scan_ci.py writes for the AMD CI as it is, and writes a report of it. A failing job whose
        log could not be read has no failed tests and no first error, a tracker whose state is in no form the script
        reads has no clusters, and a workflow without a run is not there at all: each is written as far as it was
        read, is listed, and ends the scan's form of the command with exit 4. A tracker the caller named, or a file,
        is read or not, and says so itself."""
        gh = scan_ci.gh
        tracker = {"number": 45847, "title": "[Failure Tracker] PR Test (AMD)", "state": "open", "updated_at": "2026-11-23T00:00:00Z",
                   "body": self.body(self.ENTRIES)}
        other_form = {**tracker, "number": 45848, "body": self.body({"version": 4, "tests": []})}
        failing = {"workflow": "Nightly Test (AMD)", "job": "acc-qwen", "job_url": "https://github.com/j", "failed_steps": ["Accuracy"],
                   "latest": None, "failing_since": {"run_at": "2026-11-06T21:04:00Z"}, "consecutive_failures": 2, "last_success": None,
                   "history_checked": 5}
        unread_log = {**failing, "log_error": "HTTP Error 403: Forbidden"}

        def scan(status, found, *args):
            with tempfile.TemporaryDirectory() as tmp:
                res = Path(tmp) / "ci.json"
                with mock.patch.object(scan_ci, "trackers", return_value=found), mock.patch.object(scan_ci, "main_status", return_value=status), \
                        mock.patch.object(gh, "INCOMPLETE", []), mock.patch.object(sys, "argv", ["scan_ci.py", "--out", str(res), *args]), \
                        redirect_stderr(io.StringIO()) as err:
                    rc = scan_ci.main()
                return rc, json.loads(res.read_text())["incomplete"], err.getvalue()

        self.assertEqual(scan(self.green([failing]), [tracker])[:2], (0, []), "all of it read")
        rc, incomplete, said = scan(self.green([unread_log]), [tracker])
        self.assertEqual((rc, incomplete), (4, ["the log of acc-qwen: HTTP Error 403: Forbidden"]))
        self.assertIn("[scan_ci] NOT COMPLETE: not read whole: the log of acc-qwen: HTTP Error 403: Forbidden", said)
        # (asked for no logs, none is missing)
        self.assertEqual(scan(self.green([unread_log]), [tracker], "--no-logs")[:2], (0, []))
        rc, incomplete, said = scan(self.green(), [tracker, other_form])
        self.assertEqual(rc, 4)
        self.assertRegex(incomplete[0], r"^the state of tracker #45848: the tracker's state is in a form scan_ci.py does not read \(version 4")
        # a workflow of the list without a completed run on main is not in what was written
        first, rest = scan_ci.MAIN_WORKFLOWS[0], list(scan_ci.MAIN_WORKFLOWS[1:])
        self.assertEqual(scan(self.green(workflows=rest), [tracker])[:2], (4, ["the runs of %s: no completed run on main" % first]))
        self.assertEqual(scan(self.green(workflows=[]), [tracker], "--workflow", "one.yml")[:2], (4, ["the runs of one.yml: no completed run on main"]))
        # (the trackers alone: main is not read, and is not missed)
        self.assertEqual(scan(self.green(workflows=[]), [tracker], "--no-main")[:2], (0, []))
        self.assertEqual(scan(self.green(workflows=[]), [other_form], "--no-main")[0], 4)
        # One tracker by its number, as a ci task reads it, and a file: read or not, the exit code is 0.
        self.assertEqual(scan(self.green(), [other_form], "--tracker", "45848")[:2], (0, []))

    def test_parse_state_direct_and_wrapped(self):
        self.assertEqual(scan_ci.parse_state(self.body(self.ENTRIES)), self.ENTRIES)
        self.assertEqual(scan_ci.parse_state(self.body({"entries": self.ENTRIES})), self.ENTRIES)
        self.assertEqual(scan_ci.parse_state("no state here"), {})
        self.assertEqual(scan_ci.parse_state("<!-- ci-failure-tracker-state: {broken -->"), {})

    def test_aggregate(self):
        clusters = scan_ci.aggregate(self.ENTRIES)
        top = clusters[0]
        self.assertEqual(top["cluster"], "ImportError: _check removed")
        self.assertEqual(top["n_tests"], 2)
        self.assertEqual(top["since"], "2026-10-20")
        self.assertEqual((top["first_seen"], top["last_seen"]), ("2026-10-22", "2026-10-25"))
        self.assertEqual(top["statuses"], {"recurring": 1, "never-passed": 1})
        self.assertEqual(clusters[1]["statuses"], {"flaky": 1})

    # The state as the bot writes it since version 3: counts in place of a status, the runs that failed, the
    # fix PR its analysis names, and the tests that stopped failing in an archive of bare rows. A test stays in
    # "active" for days after it stopped failing: what fails now is what the latest scan saw (last_seen).
    V3 = {
        "version": 3,
        "active": {
            "test/a.py::A.test_x": {"cluster": "enterContext on Python 3.10", "error": "AttributeError: enterContext",
                                    "job_url": "https://ci/1", "first_seen": "2026-10-21", "last_seen": "2026-11-23",
                                    "fix_pr": "[#49963](https://github.com/sgl-project/sglang/pull/49963)", "fail_runs": ["11", "12", "14"],
                                    "variants": ["rocm720", "rocm724"], "failed": 3, "observed": 5, "streak": 2},
            "test/b.py::B.test_y": {"cluster": "enterContext on Python 3.10", "first_seen": "2026-11-20", "last_seen": "2026-11-23",
                                    "fix_pr": "", "fail_runs": ["12", "14"], "variants": ["rocm720"], "failed": 2, "observed": 2,
                                    "streak": 2},
            "test/c.py::C.test_z": {"cluster": "runner lost communication", "first_seen": "2026-11-01", "last_seen": "2026-11-02",
                                    "fix_pr": "", "fail_runs": ["9"], "variants": ["rocm10"], "failed": 1, "observed": 7, "streak": 0},
        },
        "archive": [["test/d.py::D.test_w", "2026-10-23", "2026-10-24", 1, 14, "timed out"]],
        "runs": {"9": ["2026-11-01T01:00:00Z", "rocm10"], "11": ["2026-11-10T01:00:00Z", "rocm720"],
                 "12": ["2026-11-20T01:00:00Z", "rocm720"], "13": ["2026-11-21T01:00:00Z", "rocm720"],
                 "14": ["2026-11-23T01:00:00Z", "rocm720"]},
    }

    def test_the_version_3_state_is_read_as_its_active_entries(self):
        body = self.body(self.V3)
        self.assertEqual(scan_ci.state_form(scan_ci.read_state(body)), "counts")
        entries = scan_ci.parse_state(body)
        self.assertEqual(sorted(entries), sorted(self.V3["active"]),
                         "the state's own keys (version, active, archive, runs) are not tests")
        a, b, c = (entries[k] for k in sorted(entries))
        self.assertEqual(a["status"], "broken (2 runs in a row, since 2026-11-20; failed 3 of 5 runs)")
        self.assertEqual(b["status"], "broken (2 runs in a row, since 2026-11-20; failed 2 of 2 runs)",
                         "failing every run counted says nothing of the runs before the first failure: it is not 'never passed'")
        self.assertEqual(c["status"], "no longer failing (last seen 2026-11-02; failed 1 of 7 runs)")
        self.assertEqual([e["failing_since"] for e in (a, b, c)], ["2026-11-20", "2026-11-20", ""],
                         "a streak begins at its first run of the failures in a row, by when the runs started")
        self.assertEqual([e["fix_prs"] for e in (a, b, c)], [["#49963"], [], []])
        self.assertEqual(self.V3["active"]["test/a.py::A.test_x"].get("status"), None, "the state it was given is left as it was")

    def test_what_fails_now_is_what_the_latest_scan_saw(self):
        # The run of an image that is not run again keeps its streak: the bot lists such a test under "No longer
        # failing", by its last_seen against the day of the scan, which the body's header gives.
        state = json.loads(json.dumps(self.V3))
        state["active"]["test/e.py::E.test_v"] = {"cluster": "enterContext on Python 3.10", "first_seen": "2026-11-10",
                                                  "last_seen": "2026-11-20", "fail_runs": ["11", "12"], "variants": ["rocm720"],
                                                  "failed": 2, "observed": 2, "streak": 2}
        state["active"]["test/f.py::F.test_u"] = {"cluster": "new today", "first_seen": "2026-11-23", "last_seen": "2026-11-23",
                                                  "fail_runs": ["14"], "variants": ["rocm720"], "failed": 1, "observed": 1, "streak": 1}
        state["active"]["test/g.py::G.test_t"] = {"cluster": "comes and goes", "first_seen": "2026-11-10", "last_seen": "2026-11-23",
                                                  "fail_runs": ["11", "14"], "variants": ["rocm720"], "failed": 2, "observed": 4, "streak": 1}
        state["active"]["test/h.py::H.test_s"] = {"cluster": "comes and goes", "first_seen": "2026-11-23", "last_seen": "2026-11-23",
                                                  "back_from": "2026-10-30", "fail_runs": ["14"], "variants": ["rocm720"],
                                                  "failed": 1, "observed": 1, "streak": 1}
        entries = scan_ci.parse_state(self.body(state))
        e, f, g, h = (entries[k] for k in ("test/e.py::E.test_v", "test/f.py::F.test_u", "test/g.py::G.test_t", "test/h.py::H.test_s"))
        self.assertEqual(e["status"], "no longer failing (last seen 2026-11-20; failed 2 of 2 runs)",
                         "a streak the latest scan did not see is not a failure now")
        self.assertEqual(e["failing_since"], "")
        self.assertEqual((f["status"], f["failing_since"]), ("new (failed 1 of 1 runs, since 2026-11-23)", "2026-11-23"))
        self.assertEqual((g["status"], g["failing_since"]), ("flaky (failed 2 of 4 runs)", ""))
        self.assertEqual(h["status"], "flaky (failed 1 of 1 runs)", "one that came back from the archive is not new")
        # The day of the scan is the body's, where it gives one: a tracker whose latest scan saw nothing fail.
        later = "**Last auto-update:** 2026-11-25 08:00 UTC — 0 broken\n" + self.body(state)
        self.assertEqual(scan_ci.snapshot_day(later, state["active"]), "2026-11-25")
        self.assertEqual({scan_ci.status_head(x["status"]) for x in scan_ci.parse_state(later).values()}, {"no longer failing"})
        self.assertEqual(scan_ci.snapshot_day(self.body(state), state["active"]), "2026-11-23", "else the latest day any entry was seen")
        clusters = scan_ci.aggregate(entries)
        self.assertEqual([(c["cluster"], c["n_failing"], c["n_tests"]) for c in clusters],
                         [("enterContext on Python 3.10", 2, 3), ("comes and goes", 2, 2), ("new today", 1, 1),
                          ("runner lost communication", 0, 1)], "what fails now comes first, then the larger cluster")

    def test_a_cluster_shows_what_fails_now_before_its_history(self):
        # Twelve entries the tracker only keeps, whose keys sort first, and two that fail now: the ten tests listed,
        # the example error and the job links are the present failure's, not history's.
        state = {"version": 3, "active": {}, "archive": [], "runs": {"14": ["2026-11-23T01:00:00Z", "rocm720"]}}
        for i in range(12):
            state["active"]["test/a%02d.py::T.test" % i] = {"cluster": "one cause", "error": "old error %d" % i, "job_url": "https://ci/old/%d" % i,
                                                             "first_seen": "2026-11-01", "last_seen": "2026-11-10", "fail_runs": ["9"],
                                                             "failed": 1, "observed": 3, "streak": 0}
        for name in ("y", "z"):
            state["active"]["test/%s.py::T.test" % name] = {"cluster": "one cause", "error": "the error of today (%s)" % name,
                                                             "job_url": "https://ci/now/%s" % name, "first_seen": "2026-11-23",
                                                             "last_seen": "2026-11-23", "fail_runs": ["14"], "failed": 1, "observed": 1, "streak": 1}
        c = scan_ci.aggregate(scan_ci.parse_state(self.body(state)))[0]
        self.assertEqual((c["n_tests"], c["n_failing"]), (14, 2))
        self.assertEqual(c["tests"][:2], ["test/y.py::T.test", "test/z.py::T.test"], "the tests that fail now are listed first")
        self.assertEqual(len(c["tests"]), 10)
        self.assertEqual(c["example_error"], "the error of today (y)")
        self.assertEqual(c["job_urls"][:2], ["https://ci/now/y", "https://ci/now/z"])
        self.assertEqual(scan_ci.aggregate(self.ENTRIES)[0]["tests"], ["test/a.py::A.setUpClass", "test/b.py::B.test_x"],
                         "the earlier form keeps its order")

    def test_a_streak_whose_runs_the_state_no_longer_dates(self):
        state = json.loads(json.dumps(self.V3))
        state["runs"] = {"14": ["2026-11-23T01:00:00Z", "rocm720"]}
        entries = scan_ci.parse_state(self.body(state))
        self.assertEqual(entries["test/b.py::B.test_y"]["failing_since"], "2026-11-20",
                         "every failure it records is in the streak: it began when the test was first seen")
        self.assertEqual(entries["test/a.py::A.test_x"]["failing_since"], "", "it passed in between: no date is made up")
        self.assertEqual(entries["test/a.py::A.test_x"]["status"], "broken (2 runs in a row; failed 3 of 5 runs)")
        # One undated run inside the streak: the dated failures alone (11, 14) would reach into the earlier streak.
        state = json.loads(json.dumps(self.V3))
        del state["runs"]["12"]
        a = scan_ci.parse_state(self.body(state))["test/a.py::A.test_x"]
        self.assertEqual((a["failing_since"], a["status"]), ("", "broken (2 runs in a row; failed 3 of 5 runs)"),
                         "the streak is runs 12 and 14; run 11 belongs to an earlier one, and its day is not the streak's")

    def test_a_fix_in_another_repository_keeps_its_repository(self):
        cell = ("[#49963](https://github.com/sgl-project/sglang/pull/49963), [ROCm/aiter#812](https://github.com/ROCm/aiter/pull/812), "
                "ROCm/aiter#640 and #77")
        self.assertEqual(scan_ci._fix_prs(cell, "sgl-project/sglang"), ["#77", "#49963", "ROCm/aiter#640", "ROCm/aiter#812"])
        self.assertEqual(scan_ci._fix_prs("https://github.com/ROCm/aiter/pull/49963", "sgl-project/sglang"), ["ROCm/aiter#49963"],
                         "the same number in another repository is another pull request")
        state = json.loads(json.dumps(self.V3))
        state["active"]["test/b.py::B.test_y"]["fix_pr"] = "[#812](https://github.com/ROCm/aiter/pull/812)"
        top = scan_ci.aggregate(scan_ci.parse_state(self.body(state)))[0]
        self.assertEqual(top["fix_prs"], ["#49963", "ROCm/aiter#812"])

    def test_the_version_3_clusters_carry_the_variants_and_the_fix_prs(self):
        clusters = scan_ci.aggregate(scan_ci.parse_state(self.body(self.V3)))
        top = clusters[0]
        self.assertEqual((top["cluster"], top["n_tests"], top["n_failing"]), ("enterContext on Python 3.10", 2, 2))
        self.assertEqual(top["statuses"], {"broken": 2})
        self.assertEqual(top["since"], "2026-11-20")
        self.assertEqual((top["variants"], top["fix_prs"]), (["rocm720", "rocm724"], ["#49963"]))
        self.assertEqual(clusters[1]["statuses"], {"no longer failing": 1})
        self.assertEqual((clusters[1]["variants"], clusters[1]["fix_prs"], clusters[1]["n_failing"]), (["rocm10"], [], 0))
        old = scan_ci.aggregate(self.ENTRIES)[0]
        self.assertEqual((old["variants"], old["fix_prs"], old["n_failing"]), ([], [], 2), "the earlier form names neither, and all of it fails")

    def test_a_state_in_another_form_is_not_read_as_entries(self):
        # Version 2 kept its entries under "active" too, with day counts: read as counts, every test of it would
        # be "failed 0 of 0 runs". A map of maps that is not keyed by tests was once taken for the bare form.
        v2 = {"version": 2, "active": {"test/a.py::A.test_x": {"id": 3, "seen_days": 4, "streak_start": "2026-09-01", "status": "failed"}},
              "archive": []}
        for state in ({"version": 4, "tests": [{"name": "t"}]}, {"version": 3, "active": ["not", "a", "map"]}, ["a", "list"], v2,
                      {"active": {"test/a.py::A.test_x": {"failed": 1, "observed": 1, "streak": 1}}}, {"tests": {}, "runs": {}}):
            body = self.body(state)
            self.assertEqual(scan_ci.state_form(scan_ci.read_state(body)), "unknown", state)
            self.assertEqual(scan_ci.parse_state(body), {}, "its top-level keys were once taken for tests: %r" % (state,))
        self.assertEqual(scan_ci.state_form(scan_ci.read_state("no state here")), "none")
        self.assertEqual(scan_ci.state_form(scan_ci.read_state(self.body({}))), "status", "an empty state has no entry, and is read")
        # A marker with no JSON behind it is a state that could not be read, not a tracker without one.
        cut = "<!-- ci-failure-tracker-state: {\"version\": 3, \"active\": {\"test/a.py::A.te"
        self.assertIs(scan_ci.read_state(cut), scan_ci.MALFORMED)
        self.assertEqual((scan_ci.state_form(scan_ci.read_state(cut)), scan_ci.parse_state(cut)), ("unknown", {}))
        # Nor is a state that decodes to null: the marker is there, so the body carries a payload.
        null = self.body(None)
        self.assertIs(scan_ci.read_state(null), scan_ci.NULL_STATE)
        self.assertEqual((scan_ci.state_form(scan_ci.read_state(null)), scan_ci.parse_state(null)), ("unknown", {}))
        self.assertIs(scan_ci.read_state("no state here"), scan_ci.NO_STATE)

    def test_main_says_which_form_it_read_and_what_it_could_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = {}
            bodies = {"v3": self.body(self.V3), "old": self.body(self.ENTRIES), "other": self.body({"version": 4, "tests": []}),
                      "cut": "<!-- ci-failure-tracker-state: {\"version\": 3, \"acti", "none": "a tracker with no state block",
                      "null": self.body(None)}
            for name, text in bodies.items():
                body, res, md = (Path(tmp) / (name + ext) for ext in (".md", ".json", ".out.md"))
                body.write_text(text)
                with mock.patch.object(sys, "argv", ["scan_ci.py", "--file", str(body), "--out", str(res), "--md", str(md)]), \
                        redirect_stderr(io.StringIO()):
                    self.assertEqual(scan_ci.main(), 0)
                out[name] = (json.loads(res.read_text())["trackers"][0], md.read_text())
        v3, old, other, cut, none = (out[k][0] for k in ("v3", "old", "other", "cut", "none"))
        self.assertEqual(out["null"][0]["state_form"], "unknown")
        self.assertIn("is JSON null", out["null"][0]["unread"], "a null state is said so, not shown as a tracker without one")
        self.assertEqual((v3["state_form"], v3["n_entries"], v3["n_failing"], v3["snapshot"], v3["n_archived"]),
                         ("counts", 3, 2, "2026-11-23", 1))
        self.assertEqual((old["state_form"], old["n_entries"]), ("status", 3))
        self.assertNotIn("n_archived", old)
        self.assertNotIn("n_failing", old)
        self.assertEqual((other["state_form"], other["n_entries"], other["clusters"]), ("unknown", 0, []))
        self.assertIn("does not read (version 4", other["unread"])
        self.assertEqual((cut["state_form"], cut["n_entries"]), ("unknown", 0))
        self.assertIn("is not JSON", cut["unread"], "a state that was cut short is said so, not shown as no failures")
        self.assertIn("**Not read:**", out["cut"][1])
        self.assertEqual(none["state_form"], "none")
        self.assertNotIn("unread", none)
        self.assertIn("**Not read:**", out["other"][1], "the report says so where the clusters would be")
        self.assertIn("| #49963 |", out["v3"][1], "the report names the fix PR of a cluster")
        self.assertIn("3 tests in 2 clusters, 2 of them failing at its latest scan (2026-11-23)", out["v3"][1])

    LOG = textwrap.dedent("""\
        2026-11-09T02:56:19.1234567Z \x1b[36;1m[server-test] FAILED during server startup: wan_lora\x1b[0m
        2026-11-09T03:40:01.0000000Z E   RuntimeError: Server exited early (code 1).
        2026-11-09T03:40:01.0000000Z E   RuntimeError: Server exited early (code 1).
        2026-11-09T03:40:02.0000000Z =========================== short test summary info ============================
        2026-11-09T03:40:02.0000000Z ERROR sglang/multimodal_gen/test/server/test_server_2_gpu.py::TestTwoGpu::test_gen[wan_lora]
        2026-11-09T03:40:02.0000000Z = 14 passed, 1 skipped, 1 error in 2566.37s (0:42:46) =
        2026-11-09T03:40:03.0000000Z ======================== 2 skipped, 3 warnings in 7.17s ========================
        2026-11-09T03:40:04.0000000Z Exception: Server process exited with code -9. Check server logs for errors.
        2026-11-09T03:40:04.0000000Z \u2717 FAILED: /sglang-checkout/test/registered/amd/accuracy/test_qwen_eval.py returned exit code 1
        2026-11-09T03:40:05.0000000Z ##[error]Process completed with exit code 1.
        """)

    def test_the_trackers_of_a_search_in_part_are_not_the_open_trackers(self):
        """The open Failure Trackers are found by a search. One GitHub answers in part gives a part of them: what was
        read is written, says so, and the scan ends with exit 4, as a script does that did not collect its source."""
        gh = scan_ci.gh
        tracker = {"number": 45847, "title": "[Failure Tracker] PR Test (AMD)", "state": "open", "updated_at": "2026-11-23T00:00:00Z",
                   "body": self.body(self.ENTRIES)}

        def searched(part):
            return {"total_count": 1, "incomplete_results": part, "items": [tracker]}

        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "ci.json"
            for part, want in ((True, 4), (False, 0)):
                with mock.patch.object(gh, "get", return_value=searched(part)) as get, mock.patch.object(gh.time, "sleep"), \
                        mock.patch.object(gh, "INCOMPLETE", []), mock.patch.object(scan_ci, "main_status", return_value=self.green()), \
                        mock.patch.object(sys, "argv", ["scan_ci.py", "--out", str(res)]), redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(scan_ci.main(), want)
                wrote = json.loads(res.read_text())
                self.assertEqual(([x["number"] for x in wrote["trackers"]], len(wrote["incomplete"])), ([45847], 1 if part else 0))
                self.assertEqual((get.call_count, "NOT COMPLETE" in err.getvalue()), (gh.SEARCH_TRIES if part else 1, part))
            # A tracker named by its number is read without a search.
            with mock.patch.object(gh, "get", return_value=tracker), mock.patch.object(gh, "INCOMPLETE", []), \
                    mock.patch.object(sys, "argv", ["scan_ci.py", "--tracker", "45847", "--out", str(res)]), redirect_stderr(io.StringIO()):
                self.assertEqual(scan_ci.main(), 0)
            self.assertEqual(json.loads(res.read_text())["incomplete"], [])

    def test_parse_log_reads_pytest_and_run_suite(self):
        got = scan_ci.parse_log(self.LOG)
        self.assertEqual(got["failed_tests"], ["sglang/multimodal_gen/test/server/test_server_2_gpu.py::TestTwoGpu::test_gen[wan_lora]",
                                               "test/registered/amd/accuracy/test_qwen_eval.py"])
        self.assertEqual(got["errors"], ["RuntimeError: Server exited early (code 1).",
                                         "Exception: Server process exited with code -9. Check server logs for errors."])
        self.assertEqual(got["totals"], "14 passed, 1 skipped, 1 error")
        self.assertEqual(got["gh_errors"], ["Process completed with exit code 1."])

    def test_main_status_finds_since_when_a_job_fails(self):
        def run(i, event="schedule", repo="sgl-project/sglang"):
            return {"id": i, "event": event, "name": "Nightly Test (AMD)", "conclusion": "failure", "created_at": "2026-11-0%dT21:04:00Z" % i,
                    "head_sha": "%040d" % i, "html_url": "https://github.com/r/%d" % i, "head_repository": {"full_name": repo}}

        def job(name, conclusion):
            # (an id of its own for each name, the same in every run of the tests: a job is told from another by it)
            return {"id": int(hashlib.sha1(name.encode()).hexdigest()[:12], 16), "name": name, "conclusion": conclusion, "html_url": "https://github.com/j",
                    "steps": [{"name": "Accuracy " + name, "conclusion": conclusion}]}

        runs = [run(8), run(7, "pull_request", "someone/fork"), run(6), run(5), run(4)]
        jobs = {8: [job("acc-qwen", "failure"), job("acc-glm", "success"), job("check-all-jobs", "failure"), job("pr-test-amd-finish", "failure")],
                6: [job("acc-qwen", "failure"), job("acc-glm", "success")],
                5: [job("acc-qwen", "success")], 4: [job("acc-qwen", "failure")]}

        def get(path, params=None):
            if path.endswith("/runs"):
                return {"workflow_runs": runs}
            return {"jobs": jobs[int(path.split("/")[-2])]}

        with mock.patch.object(scan_ci.gh, "get", side_effect=get), \
                mock.patch.object(scan_ci.gh, "text", return_value=self.LOG):
            got = scan_ci.main_status("sgl-project/sglang", ["nightly-test-amd.yml"])
        self.assertEqual(got["workflows"][0]["failed_jobs"], 1, "check-all-jobs and *-finish only report the others")
        f = got["failures"][0]
        self.assertEqual((f["job"], f["consecutive_failures"]), ("acc-qwen", 2))
        self.assertEqual((f["failing_since"]["run_at"], f["last_success"]["run_at"]), ("2026-11-06T21:04:00Z", "2026-11-05T21:04:00Z"))
        self.assertEqual(f["failed_steps"], ["Accuracy acc-qwen"])
        self.assertIn("test/registered/amd/accuracy/test_qwen_eval.py", f["failed_tests"])
        # GitHub gives a run's jobs a hundred at a time: one that fails past the first hundred is read as well.
        many = [{**job("lane-%03d" % i, "failure" if i == 140 else "success"), "id": 10000 + i} for i in range(150)]

        def paged(path, params=None):
            if path.endswith("/runs"):
                return {"workflow_runs": [run(8)]}
            first = (params["page"] - 1) * params["per_page"]
            return {"total_count": len(many), "jobs": many[first:first + params["per_page"]]}

        with mock.patch.object(scan_ci.gh, "get", side_effect=paged) as read, mock.patch.object(scan_ci.gh, "text", return_value=self.LOG), \
                mock.patch.object(scan_ci.gh, "INCOMPLETE", []) as noted:
            got = scan_ci.main_status("sgl-project/sglang", ["nightly-test-amd.yml"])
        self.assertEqual(([x["job"] for x in got["failures"]], got["workflows"][0]["failed_jobs"], read.call_count, noted),
                         (["lane-140"], 1, 3, []))
        # Fewer jobs than GitHub counts for the run are a part of them, however the reading stopped: a failing job
        # may be among those it did not give. The run is noted, and the scan ends with exit 4 (below).
        for answers, read_jobs in (([{"total_count": 150, "jobs": many[:100]}, {"total_count": 150, "jobs": []}], 100),
                                   ([{"total_count": 150, "jobs": many[:100]}, {"total_count": 150, "jobs": many[90:120]},
                                     {"total_count": 150, "jobs": []}], 120),
                                   ([{"total_count": 3, "jobs": many[:1]}, {"total_count": 3, "jobs": []}], 1),
                                   # (the count may differ from page to page: the largest is what the run has)
                                   ([{"total_count": 150, "jobs": many[:100]}, {"total_count": 120, "jobs": many[100:120]},
                                     {"total_count": 150, "jobs": []}], 120)):
            with mock.patch.object(scan_ci.gh, "get", side_effect=list(answers)), mock.patch.object(scan_ci.gh, "INCOMPLETE", []) as noted:
                self.assertEqual(len(scan_ci.run_jobs("sgl-project/sglang", 8)), read_jobs)
            self.assertEqual(noted, ["the jobs of run 8: %d of %d" % (read_jobs, answers[0]["total_count"])])
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "ci.json"
            short = {"total_count": 150, "jobs": many[:100]}
            with mock.patch.object(scan_ci.gh, "get", side_effect=lambda path, params=None: {"workflow_runs": [run(8)]} if path.endswith("/runs")
                                   else (short if params["page"] == 1 else {"total_count": 150, "jobs": []})), \
                    mock.patch.object(scan_ci.gh, "INCOMPLETE", []), mock.patch.object(scan_ci, "trackers", return_value=[]), \
                    mock.patch.object(sys, "argv", ["scan_ci.py", "--workflow", "nightly-test-amd.yml", "--no-logs", "--out", str(res)]), \
                    redirect_stderr(io.StringIO()) as err:
                self.assertEqual(scan_ci.main(), 4)
            self.assertEqual(json.loads(res.read_text())["incomplete"], ["the jobs of run 8: 100 of 150"])
            self.assertIn("NOT COMPLETE: not read whole: the jobs of run 8: 100 of 150", err.getvalue())


class ScanIssuesTest(unittest.TestCase):
    def test_classify_kind(self):
        self.assertEqual(scan_issues.classify_kind("AMD Development Roadmap (2026 Q4)", []), "roadmap")
        self.assertEqual(scan_issues.classify_kind("[Failure Tracker] PR Test (AMD)", []), "tracker")
        self.assertEqual(scan_issues.classify_kind("anything", ["ci-failure-tracker"]), "tracker")
        self.assertEqual(scan_issues.classify_kind("[AITER-Upgrade] PR readiness", []), "internal")
        self.assertEqual(scan_issues.classify_kind("[Bug] GLM 5.3 segfault on MI300", []), "user")

    def test_one_issue_comes_with_the_report_itself(self):
        # The search lists carry an issue's state; a triage reads what was reported: the body, and every comment in full.
        issue = {"number": 7, "title": "[Bug] GLM 5.3 segfault on MI300", "html_url": "https://x/7", "user": {"login": "rep"},
                 "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-02T00:00:00Z", "comments": 5, "labels": [],
                 "body": "Crashes at 32k.\n" + "trace line\n" * 400}
        comments = [{"user": {"login": "rep" if i % 2 else "dev"}, "author_association": "NONE", "created_at": "2026-11-0%dT00:00:00Z" % (i + 2),
                     "body": "comment %d " % i + "x" * 900} for i in range(5)]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "issue.json"
            with mock.patch.object(scan_issues.gh, "get", return_value=issue), \
                    mock.patch.object(scan_issues.gh, "paginate", return_value=comments), \
                    mock.patch.object(scan_issues, "linked_prs", return_value=[]), \
                    mock.patch.object(sys, "argv", ["scan_issues.py", "--issue", "7", "--with-comments", "--out", str(out)]), \
                    redirect_stderr(io.StringIO()):
                self.assertEqual(scan_issues.main(), 0)
            row = json.loads(out.read_text())["issues"][0]
        self.assertEqual(row["body"], issue["body"], "the report is there in full")
        self.assertEqual([c["body"] for c in row["all_comments"]], [c["body"] for c in comments], "and every comment, uncut")
        self.assertEqual(len(row["last_comments"]), 4, "the short list of the scan is as it was")
        self.assertTrue(all(len(c["body"]) <= 600 for c in row["last_comments"]))

    def test_one_issue_is_read_to_its_newest_comment(self):
        # The default page budget stops at 2000 comments: for one issue it follows the comment count, so that the
        # newest comment (a maintainer naming the original report, say) is not cut off.
        issue = {"number": 7, "title": "[Bug] long thread on MI300", "html_url": "https://x/7", "user": {"login": "rep"},
                 "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-02T00:00:00Z", "comments": 2001, "labels": [], "body": "b"}
        comment = {"user": {"login": "dev"}, "author_association": "MEMBER", "created_at": "2026-11-02T00:00:00Z", "body": "c"}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "issue.json"
            with mock.patch.object(scan_issues.gh, "get", return_value=issue), \
                    mock.patch.object(scan_issues.gh, "paginate", return_value=[comment]) as paginate, \
                    mock.patch.object(scan_issues, "linked_prs", return_value=[]), \
                    mock.patch.object(sys, "argv", ["scan_issues.py", "--issue", "7", "--with-comments", "--out", str(out)]), \
                    redirect_stderr(io.StringIO()):
                self.assertEqual(scan_issues.main(), 0)
        self.assertGreaterEqual(paginate.call_args.kwargs["max_pages"] * 100, 2001, "the pages asked for do not reach the newest comment")

    def test_a_search_github_answers_in_part_is_not_all_there_is(self):
        """GitHub says `incomplete_results` when it stopped looking before it had looked everywhere. What such a
        search gives is a part: it is asked for again, and where it stays a part it is said to be one."""
        gh = scan_issues.gh

        def page(numbers, total=None, part=False):
            return {"total_count": len(numbers) if total is None else total, "incomplete_results": part, "items": [{"number": n} for n in numbers]}

        def search(answers, **kwargs):
            with mock.patch.object(gh, "get", side_effect=list(answers)) as get, mock.patch.object(gh.time, "sleep"), \
                    mock.patch.object(gh, "INCOMPLETE", []) as noted, redirect_stderr(io.StringIO()):
                found = gh.search_issues("is:open AMD in:title", **kwargs)
            return [i["number"] for i in found], get.call_count, list(noted)

        Q, tries = ["is:open AMD in:title"], gh.SEARCH_TRIES
        self.assertEqual(search([page([1, 2])]), ([1, 2], 1, []), "all of it, in one answer")
        # in part once, then whole: the whole answer is what counts, and nothing is noted
        self.assertEqual(search([page([1], part=True), page([1, 2])]), ([1, 2], 2, []))
        # in part every time it is asked: what it gave last is taken, and the search is noted
        self.assertEqual(search([page([1], part=True)] * tries), ([1], tries, Q))
        # the second page in part: the search is read again from its first page, since the pages of one reading belong together
        self.assertEqual(search([page([1, 2], total=3), page([3], total=3, part=True), page([1, 2], total=3), page([3], total=3)], per_page=2),
                         ([1, 2, 3], 4, []))
        # no search result at all
        self.assertEqual(search([["not", "a", "result"]] * tries), ([], tries, Q))
        self.assertEqual(search([["not", "a", "result"], page([1, 2])]), ([1, 2], 2, []))
        # more results than the pages that are read: a part where all were asked for, which no asking again changes,
        # and the best matches where they were asked for
        self.assertEqual(search([page([1, 2], total=9), page([3, 4], total=9)], per_page=2, max_pages=2), ([1, 2, 3, 4], 2, Q))
        self.assertEqual(search([page([1, 2], total=9)], per_page=2, max_pages=1, whole=False), ([1, 2], 1, []))
        # Fewer items than GitHub counts, however the reading stopped: a short page, an empty one. GitHub does not
        # always say `incomplete_results` for those.
        self.assertEqual(search([page([1], total=3)] * tries), ([1], tries, Q), "one item of three, and no more pages to ask for")
        self.assertEqual(search([page([1, 2], total=5), page([], total=5)] * tries, per_page=2), ([1, 2], 2 * tries, Q), "an empty page before the end")
        self.assertEqual(search([page([1, 2], total=4), page([3], total=4)] * tries, per_page=2), ([1, 2, 3], 2 * tries, Q), "a short last page")
        self.assertEqual(search([page([1], total=3), page([1, 2, 3], total=3)]), ([1, 2, 3], 2, []), "all of them the second time")
        self.assertEqual(search([page([1], total=9)] * tries, per_page=2, max_pages=1, whole=False), ([1], tries, Q),
                         "fewer of the best matches than the page asked for holds")
        self.assertEqual(search([page([], total=0)]), ([], 1, []), "nothing found is all of nothing")
        self.assertEqual(search([page([1], total=1)], per_page=2, max_pages=1, whole=False), ([1], 1, []), "the one match there is, is the best matches")
        # A result that moved to the next page between two requests comes twice, and stands for no other one.
        self.assertEqual(search([page([1, 2], total=4), page([2, 3], total=4)] * tries, per_page=2), ([1, 2, 3], 2 * tries, Q))
        self.assertEqual(search([page([1, 2], total=3), page([2, 3], total=3)], per_page=2), ([1, 2, 3], 2, []))
        # (the count GitHub gives may grow while the pages are read: the largest is what there is)
        self.assertEqual(search([page([1, 2], total=3), page([3], total=4)] * tries, per_page=2), ([1, 2, 3], 2 * tries, Q))
        # (or shrink, as when an issue is closed between two requests: the search is read again, and is whole then)
        self.assertEqual(search([page([1, 2], total=4), page([3], total=3), page([1, 2], total=3), page([3], total=3)], per_page=2),
                         ([1, 2, 3], 4, []))
        self.assertEqual(search([page([1, 2], total=9, part=True)] * tries, per_page=2, max_pages=1, whole=False)[2], Q,
                         "the best matches of a search in part are a part of them")
        # (the linked pull requests of an issue are its best matches)
        with mock.patch.object(gh, "search_issues", return_value=[]) as s:
            scan_issues.linked_prs("sgl-project/sglang", 43526)
        self.assertEqual(s.call_args.kwargs, {"per_page": 50, "max_pages": 1, "whole": False})

    def test_the_issues_of_a_search_in_part_are_not_the_open_issues(self):
        """A scan takes what scan_issues.py lists for the open AMD issues, and shares a report of them. A list from
        a search GitHub answered in part is written all the same, says so, and ends with exit 4: a script that
        fails did not collect its source (roles/scout.md). The search for an issue's linked pull requests is
        another matter: the issue is there whatever it gave, so a part of them is marked on the issue and said,
        and the list is the list of the open issues all the same."""
        gh = scan_issues.gh
        issue = {"number": 7, "title": "[Bug] GLM 5.3 segfault on MI300", "html_url": "https://x/7", "user": {"login": "rep"},
                 "created_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-02T00:00:00Z", "comments": 0, "labels": [], "body": "b"}
        other = {**issue, "number": 8, "title": "[Bug] ROCm: hang at TP8", "html_url": "https://x/8"}
        rocm = "repo:sgl-project/sglang is:issue is:open ROCm in:title"

        def searches(in_part):
            def search(query, **kwargs):
                if any(word in query for word in in_part):
                    gh.INCOMPLETE.append(query)
                return [issue] if "is:issue" in query and "AMD in:title" in query else [other] if query == rocm else []
            return search

        def scan(in_part, *args):
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "issues.json"
                with mock.patch.object(gh, "search_issues", side_effect=searches(in_part)), mock.patch.object(gh, "INCOMPLETE", []), \
                        mock.patch.object(gh, "get", return_value=issue), \
                        mock.patch.object(sys, "argv", ["scan_issues.py", "--out", str(out), *args]), redirect_stderr(io.StringIO()) as err:
                    rc = scan_issues.main()
                wrote = json.loads(out.read_text())
            return rc, wrote["incomplete"], {i["number"]: i.get("linked_prs_incomplete", False) for i in wrote["issues"]}, err.getvalue()

        self.assertEqual(scan([])[:3], (0, [], {7: False, 8: False}))
        # a search that finds the issues, in part: what was found is written, and is not the open issues
        rc, incomplete, issues, said = scan(["ROCm in:title"])
        self.assertEqual((rc, incomplete, issues), (4, [rocm], {7: False, 8: False}))
        self.assertIn("NOT COMPLETE", said)
        # the search for the pull requests that cite one issue, in part: the issues are all there
        rc, incomplete, issues, said = scan(["is:pr 8 "])
        self.assertEqual((rc, incomplete, issues), (0, [], {7: False, 8: True}))
        self.assertIn("the pull requests that cite #8: the linked PRs listed for them may lack one", said)
        self.assertNotIn("NOT COMPLETE", said)
        # both: the issues are a part, and one of those found has a part of its pull requests
        self.assertEqual(scan(["ROCm in:title", "is:pr 7 "])[:3], (4, [rocm], {7: True, 8: False}))
        # One issue is read by its number: it is there whole, and only its linked pull requests come from a search.
        rc, incomplete, issues, said = scan(["is:pr 7 "], "--issue", "7")
        self.assertEqual((rc, incomplete, issues), (0, [], {7: True}))
        self.assertIn("the linked PRs listed for them may lack one", said)

    def test_cites_issue(self):
        self.assertTrue(scan_issues.cites_issue("Fixes #38849", 38849))
        self.assertTrue(scan_issues.cites_issue("see https://github.com/sgl-project/sglang/issues/38849.", 38849))
        self.assertTrue(scan_issues.cites_issue("related to issue 38849", 38849))
        self.assertFalse(scan_issues.cites_issue("bumps #388490 and port 38849", 38849))

    def test_closes_issue(self):
        for text in ("Fixes #49602. The AMD nightly workflow could report ...", "closes: #49602",
                     "Resolved sgl-project/sglang#49602", "Fix https://github.com/sgl-project/sglang/issues/49602."):
            self.assertTrue(scan_issues.closes_issue(text, 49602, "sgl-project/sglang"), text)
        for text in ("#41071 added the CK GEMM behind a switch; the caveat of #49602 depends on the settings",
                     "Fix HiCache TP rank divergence (#49602)", "a prefix fix, #49602 has the numbers",
                     "Fixes #496020", "Fixes vllm-project/vllm#49602", "a quick fix\n#49602 explains the numbers"):
            self.assertFalse(scan_issues.closes_issue(text, 49602, "sgl-project/sglang"), text)

    def test_a_linked_pr_that_only_cites_the_issue_does_not_close_it(self):
        found = [{"number": 43815, "title": "[Perf] [AMD] fp8: Use the AITER CK blockscale GEMM by default on gfx942",
                  "body": "#41071 added it off by default; the accuracy caveat of #43526 depends on the settings.",
                  "state": "closed", "pull_request": {"merged_at": "2026-10-27T08:00:00Z"}, "created_at": "2026-10-20T08:00:00Z"},
                 {"number": 52001, "title": "[Fix] [AMD] fp8: Keep gfx942 block-FP8 on the Triton GEMM", "body": "Fixes #43526.",
                  "state": "open", "pull_request": {"merged_at": None}, "created_at": "2026-11-20T08:00:00Z"},
                 {"number": 52002, "title": "[AMD] moe: dispatch logging fix", "body": "#43526 is background for this change.",
                  "state": "open", "pull_request": {"merged_at": None}, "created_at": "2026-11-21T08:00:00Z"},
                 {"number": 52003, "title": "Fix #43526: keep gfx942 block-FP8 on the Triton GEMM", "body": "Measured on MI300X.",
                  "state": "open", "pull_request": {"merged_at": None}, "created_at": "2026-11-22T08:00:00Z"},
                 {"number": 43526, "title": "the issue itself", "body": "", "state": "open"}]
        with mock.patch.object(scan_issues.gh, "search_issues", return_value=found):
            prs = scan_issues.linked_prs("sgl-project/sglang", 43526)
        self.assertEqual([(p["number"], p["state"], p["closes"]) for p in prs],
                         [(43815, "merged", False), (52001, "open", True), (52002, "open", False), (52003, "open", True)],
                         "a title ending in fix does not close with a body opening with the issue; a closing title does")

    def test_an_amd_gpu_named_only_in_the_body_is_collected(self):
        new = {"created_at": "2026-11-20T08:00:00Z", "updated_at": "2026-11-20T08:00:00Z"}
        by_title = {"number": 1, "title": "[Bug] ROCm: aiter MLA decode NaN", "body": "", **new}
        both = {"number": 2, "title": "[Bug] hang on MI300X", "body": "8x MI300X", **new}
        by_body = {"number": 3, "title": "[Bug] attention-DP ranks pick different graph variants",
                   "body": "Steps:\n1. launch\n\nHardware: 8xMI355X, TP8\n", **new}
        no_gpu = {"number": 4, "title": "[Bug] Tools and JSON schema cannot be combined",
                  "body": "ROCM used to build PyTorch: N/A\nHIP runtime version: N/A\nCPU: AMD EPYC 9654", **new}

        def search(query, **_):
            if "in:title" in query:
                return [by_title, both] if "ROCm" in query or "MI300X" in query else []
            return [both, by_body, no_gpu]

        with mock.patch.object(scan_issues.gh, "search_issues", side_effect=search) as s:
            items = scan_issues.collect("sgl-project/sglang", None, None)
        body_queries = [c.args[0] for c in s.call_args_list if "in:body" in c.args[0]]
        self.assertTrue(body_queries, "the body is searched too")
        for q in body_queries:
            self.assertIsNone(re.search(r"\b(AMD|ROCm|HIP)\b", q), "collect_env and the CPU say these in CUDA reports: " + q)
        self.assertEqual({it["number"]: it["found_in"] for it in items}, {1: "title", 2: "title", 3: "body"},
                         "a title match stays one; a body search hit is kept only when gpu_lines finds a GPU name")
        now = scan_issues.parse_time("2026-11-23T00:00:00Z")
        rows = {it["number"]: scan_issues.summarize(it, now) for it in items}
        self.assertEqual(rows[3]["gpu_lines"], ["Hardware: 8xMI355X, TP8"])
        self.assertNotIn("gpu_lines", rows[1])

        with mock.patch.object(scan_issues.gh, "get", return_value={"number": 5, "title": "t", **new}):
            self.assertEqual(scan_issues.collect("sgl-project/sglang", 5, None)[0]["found_in"], "issue")

    def test_gpu_names(self):
        for text in ("8xMI300X", "8x MI355X, TP8", "MI300A", "tested on MI35x", "MI30X nightly", "mi325x",
                     "libaiter_gfx942.so", "module_fmha_v3_fwd_gfx950_bf16", "tuned_MI300X.csv", "gfx942:sramecc+"):
            with self.subTest(text=text):
                self.assertEqual(scan_issues.gpu_lines(text), [text])
        for text in ("MI3000", "XIAOMI300", "MI250X", "gfx9500", "gfx1100", "agfx942", "CPU: AMD EPYC 9654",
                     "ROCM used to build PyTorch: N/A", "HIP runtime version: N/A"):
            with self.subTest(text=text):
                self.assertEqual(scan_issues.gpu_lines(text), [])

    def test_gpu_lines_show_the_name_and_stop_at_three(self):
        long = "A" * 300 + " the run on 8x MI355X hangs " + "B" * 300
        (cut,) = scan_issues.gpu_lines(long)
        self.assertIn("8x MI355X", cut, "a name past the first 200 characters is still in the line")
        self.assertLessEqual(len(cut), 206)
        body = "a MI300X\nb gfx942\na MI300X\nc MI355X\nd MI308X"
        self.assertEqual(scan_issues.gpu_lines(body), ["a MI300X", "b gfx942", "c MI355X"])

    def test_projected_auto_close(self):
        self.assertEqual(scan_issues.projected_auto_close("2026-09-09T10:00:00Z"), "2026-11-09")
        self.assertEqual(scan_issues.projected_auto_close("2026-09-09T00:00:00Z"), "2026-11-08")

    def test_reply_status(self):
        rep = "alice"
        self.assertTrue(scan_issues.reply_status([{"user": {"login": "alice"}}], rep)["only_reporter_or_bots"])
        bot = [{"user": {"login": "github-actions[bot]"}, "author_association": "CONTRIBUTOR"}]
        self.assertEqual(scan_issues.reply_status(bot, rep)["replies_from_others"], 0)
        maint = [{"user": {"login": "bob"}, "author_association": "COLLABORATOR"}]
        s = scan_issues.reply_status(maint, rep)
        self.assertEqual((s["replies_from_others"], s["maintainer_replied"]), (1, True))


GIT_LOG = (
    "\x1eaaaa1111\x1f2026-11-02T10:00:00+08:00\x1fdev\x1f[Perf] kda: Batch FlashInfer prefill copies (#47651)\n"
    "diff --git a/python/sglang/srt/layers/kda.py b/python/sglang/srt/layers/kda.py\n"
    "--- a/python/sglang/srt/layers/kda.py\n"
    "+++ b/python/sglang/srt/layers/kda.py\n"
    "@@ -10,0 +11,3 @@\n"
    "+from flashinfer import prefill\n"
    "+if _is_cuda and x.is_cuda:\n"
    "+    y = t.is_cuda\n"
    "\x1ebbbb2222\x1f2026-11-02T11:00:00+08:00\x1fdev\x1f[Fix] [AMD] aiter: guard import (#47700)\n"
    "diff --git a/python/sglang/srt/x.py b/python/sglang/srt/x.py\n"
    "--- a/python/sglang/srt/x.py\n"
    "+++ b/python/sglang/srt/x.py\n"
    "@@ -1,0 +2,1 @@\n"
    "+if _is_cuda:\n"
    "\x1ecccc3333\x1f2026-11-02T12:00:00+08:00\x1fdev\x1f[Feat] [XPU] graph: Add full prefill graph (#30980)\n"
    "diff --git a/python/sglang/srt/g.py b/python/sglang/srt/g.py\n"
    "--- a/python/sglang/srt/g.py\n"
    "+++ b/python/sglang/srt/g.py\n"
    "@@ -1,0 +2,1 @@\n"
    "+from flashinfer import x\n"
    "\x1edddd4444\x1f2026-11-02T13:00:00+08:00\x1fdev\x1f[Feat] diffusion/model: support HiDream-O1-Image (#39682)\n"
    "diff --git a/python/sglang/multimodal_gen/runtime/models/dits/hidream.py b/python/sglang/multimodal_gen/runtime/models/dits/hidream.py\n"
    "--- /dev/null\n"
    "+++ b/python/sglang/multimodal_gen/runtime/models/dits/hidream.py\n"
    "@@ -0,0 +1,1 @@\n"
    "+class HiDream: pass\n"
)


class ScanUpstreamTest(unittest.TestCase):
    def test_parse_and_candidates(self):
        commits = scan_upstream.parse_log(GIT_LOG)
        self.assertEqual(len(commits), 4)
        first = commits[0]
        self.assertEqual(first["pr"], 47651)
        self.assertEqual([g["line"] for g in first["gates"]], [12])  # `t.is_cuda` (line 13) is not a gate
        self.assertIn("flashinfer", first["cuda_deps"])
        cands = {c["pr"]: c["kinds"] for c in scan_upstream.candidates(commits)}
        self.assertEqual(cands[47651], ["new_cuda_gate", "cuda_first_feature"])
        self.assertNotIn(47700, cands)   # AMD work
        self.assertNotIn(30980, cands)   # another platform
        self.assertEqual(cands[39682], ["new_model"])

    def test_untagged_subject(self):
        self.assertTrue(scan_upstream.parse_subject("srt: Support FooModel (#1)")["is_feature"])
        self.assertFalse(scan_upstream.parse_subject("[Fix] srt: Add a guard (#2)")["is_feature"])

    def test_a_scan_takes_what_main_got_in_the_last_days_whenever_it_was_made(self):
        """A scan looks at the upstream changes of the last 7 days: what main got in them. `git log --since` gives
        what was made in them, and no date in the history says when a commit reached a branch: one made earlier
        that main got in those days as it was, by a merge or by being moved forward to it, is one main got. GitHub
        records the branch's updates, each with the commit before it: the range starts where main was before the
        first update of those days. Where that cannot be established, nothing is guessed from the dates."""
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc)

        def ago(days):
            return (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def git(repo, *args, days=0):
            env = {**os.environ, "GIT_AUTHOR_DATE": ago(days), "GIT_COMMITTER_DATE": ago(days), "GIT_CONFIG_GLOBAL": os.devnull,
                   "GIT_CONFIG_SYSTEM": os.devnull}
            return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                                   *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

        def commit(repo, path, subject, days):
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text("x = 1\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", subject, days=days)
            return git(repo, "rev-parse", "HEAD")

        def scan(repo, updates, *args, want=0):
            """(the scan's output, what it said, what GitHub was asked): `updates` are the pages GitHub gives, or what
            asking it raises."""
            out, asked = repo.parent / "upstream.json", []

            def listing(path, params, max_pages):
                asked.append((path, params))
                if isinstance(updates, Exception):
                    raise updates
                yield from updates[:max_pages]

            out.unlink(missing_ok=True)
            with mock.patch.object(sys, "argv", ["scan_upstream.py", "--repo-dir", str(repo), "--out", str(out), *args]), \
                    mock.patch.object(scan_upstream.gh, "follow", side_effect=listing), redirect_stderr(io.StringIO()) as err:
                self.assertEqual(scan_upstream.main(), want, err.getvalue())
            return (json.loads(out.read_text()) if out.exists() else None), err.getvalue(), asked

        def update(days, before, after, kind="pr_merge"):
            return {"timestamp": ago(days), "activity_type": kind, "before": before, "after": after, "ref": "refs/heads/main"}

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            git(repo, "remote", "add", "origin", "https://github.com/o/fw.git")
            start = commit(repo, "python/a.py", "[Fix] a guard (#1)", 20)
            # two commits made on a branch 12 and 10 days ago; main was moved forward to them 3 days ago, as they were
            commit(repo, "python/sglang/srt/models/glm6.py", "[Feat] Support GLM-6 (#2)", 12)
            moved = commit(repo, "python/b.py", "[Fix] another guard (#3)", 10)
            head = commit(repo, "python/c.py", "[Fix] a third guard (#4)", 1)   # and a pull request merged yesterday
            week = [([update(1, moved, head), update(3, start, moved, "push"), update(9, "f" * 40, start)], False)]

            by_date, said, asked = scan(repo, week, "--since", ago(7))
            self.assertEqual((by_date["commits_scanned"], asked), (1, []), "by the day it was made, only yesterday's commit is of the last seven")
            got, said, asked = scan(repo, week, "--days", "7")
            self.assertEqual((got["commits_scanned"], [(c["pr"], c["kinds"]) for c in got["candidates"]]), (3, [(2, ["new_model"])]),
                             "what main got in the last seven days: the two commits it was moved forward to, and yesterday's")
            self.assertRegex(got["range"], r"^the last 7 days: what main of o/fw got after %s, where it was before its first update since "
                                           r"\d{4}-\d{2}-\d{2}T[\d:]+Z, up to %s, where it has been since %s$" % (start[:12], head[:12], ago(1)))
            # (a longer period than the days: GitHub counts back from when it answers, which is later than the days
            # were counted, and a week read for seven days would lack what main got in their first moments)
            self.assertEqual(asked, [("/repos/o/fw/activity", {"ref": "refs/heads/main", "time_period": "month", "per_page": 100})])
            # (an update before those days is not of them, whatever commit it names; and the days asked for are the days read)
            self.assertEqual(scan(repo, week, "--days", "2")[0]["commits_scanned"], 1, "after main as it was two days ago: yesterday's alone")
            for days, period in ((1, "week"), (6, "week"), (7, "month"), (29, "month"), (30, "quarter"), (89, "quarter"), (90, "year"),
                                 (364, "year")):
                self.assertEqual(scan(repo, [([], False)], "--days", str(days))[2][0][1]["time_period"], period, days)
            # What is listed is what the checkout has: it is a branch's changes only where the checkout is that
            # branch, at a commit the record has the branch at after one of those updates. Asked for a branch that
            # went another way (release, from where main was three days ago), the script lists nothing as its changes.
            other = git(repo, "commit-tree", "%s^{tree}" % moved, "-p", moved, "-m", "[Fix] a release fix (#5)")
            release = [([update(1, moved, other, "push")], False)]
            got, said, asked = scan(repo, release, "--days", "7", "--branch", "release", want=1)
            self.assertEqual((got, asked[0][1]["ref"]), (None, "refs/heads/release"))
            self.assertIn("the checkout is at %s, where release of o/fw was after none of its 1 update of the last 7 days: what it has is "
                          "not what release got in them" % head[:12], said)
            # (a branch that got nothing in those days got nothing, wherever the checkout is)
            self.assertEqual(scan(repo, [([update(9, moved, other)], False)], "--days", "7", "--branch", "release")[0]["commits_scanned"], 0)
            # Nor is a checkout from before those days main as it was in them: what main got would not be listed.
            git(repo, "checkout", "-q", "--detach", start)
            self.assertIn("the checkout is at %s, where main of o/fw was after none of its 2 updates of the last 7 days" % start[:12],
                          scan(repo, week, "--days", "7", want=1)[1])
            # One made within them is main as it was then: what it got up to that commit, and the updates since,
            # which are not in the checkout, are counted, not passed over.
            git(repo, "checkout", "-q", "--detach", moved)
            behind, said, asked = scan(repo, week, "--days", "7")
            self.assertEqual(behind["commits_scanned"], 2, "the two commits main was moved forward to, not yesterday's")
            self.assertTrue(behind["range"].endswith(", up to %s, where it has been since %s (1 later update of the branch is not in this "
                                                     "checkout, the first of %s)" % (moved[:12], ago(3), ago(1))), behind["range"])
            self.assertIn("1 later update of the branch is not in this checkout", said, "said where whoever runs it reads it, too")
            # A scan fetched main when it started, and collects for so many seconds at most (--fresh): a checkout that
            # lacks an update from longer ago is not main as the scan has to read it, and what it has is no answer.
            got, said, asked = scan(repo, week, "--days", "7", "--fresh", "5400", want=1)
            self.assertIsNone(got)
            self.assertIn("the checkout is at %s, where main of o/fw was until %s: it lacks 1 later update of the branch, the first from more "
                          "than 5400 seconds ago (--fresh). Fetch origin, and check out main as it is now" % (moved[:12], ago(1)), said)
            # (what main got since the scan fetched it, minutes ago, is a later scan's: it is counted, and the scan goes on)
            minutes = lambda n: (now - datetime.timedelta(minutes=n)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
            newer = git(repo, "commit-tree", "%s^{tree}" % head, "-p", head, "-m", "[Fix] merged a moment ago (#6)")
            just = [([{**update(0, head, newer), "timestamp": minutes(20)}] + week[0][0], False)]
            git(repo, "checkout", "-q", "main")
            got, said, asked = scan(repo, just, "--days", "7", "--fresh", "5400")
            self.assertEqual(got["commits_scanned"], 3)
            self.assertIn("(1 later update of the branch is not in this checkout, the first of %s)" % minutes(20), got["range"])
            self.assertIn("first from more than 600 seconds ago (--fresh)", scan(repo, just, "--days", "7", "--fresh", "600", want=1)[1])
            # (how far behind it is, is by the first update it lacks, not by the newest)
            newest = git(repo, "commit-tree", "%s^{tree}" % head, "-p", newer, "-m", "[Fix] merged just now (#7)")
            two = [([{**update(0, newer, newest), "timestamp": minutes(5)}, {**update(0, head, newer), "timestamp": minutes(200)}] + week[0][0], False)]
            self.assertIn("it lacks 2 later updates of the branch, the first from more than 5400 seconds ago (--fresh)",
                          scan(repo, two, "--days", "7", "--fresh", "5400", want=1)[1])
            self.assertIn("(2 later updates of the branch are not in this checkout, the first of %s)" % minutes(200),
                          scan(repo, two, "--days", "7", "--fresh", "14400")[0]["range"])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):  # (it goes with --days, and is a number of minutes)
                scan(repo, week, "--since", ago(7), "--fresh", "5400")
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                scan(repo, week, "--days", "7", "--fresh", "-1")
            # (0 bounds nothing, as a scan without a limit of its own gives it)
            self.assertIn("(2 later updates of the branch are not in this checkout", scan(repo, two, "--days", "7", "--fresh", "0")[0]["range"])
            # (and a checkout that is main as it is lacks nothing, however little it may)
            self.assertEqual(scan(repo, week, "--days", "7", "--fresh", "1")[0]["commits_scanned"], 3)
            # Nothing reached main in those days: nothing to list, which is an answer.
            quiet, said, asked = scan(repo, [([update(9, "f" * 40, start)], False)], "--days", "7")
            self.assertEqual(quiet["commits_scanned"], 0)
            self.assertRegex(quiet["range"], r"^the last 7 days: main of o/fw got nothing since \d{4}-\d{2}-\d{2}T[\d:]+Z$")
            self.assertEqual(scan(repo, [([], False)], "--days", "7")[0]["commits_scanned"], 0)
            # The branch itself is of those days: all it has.
            new = [([update(1, moved, head), update(3, "0" * 40, moved, "branch_creation")], False)]
            created, said, asked = scan(repo, new, "--days", "7")
            self.assertEqual((created["commits_scanned"], "was created in them" in created["range"]), (4, True))
            # The updates come a page at a time: the first one of those days may be pages on.
            paged = [([update(1, moved, head)], True), ([update(3, start, moved, "push")], True), ([update(9, "f" * 40, start)], True)]
            self.assertEqual(scan(repo, paged, "--days", "7")[0]["commits_scanned"], 3)
            # Where what main got cannot be established, nothing is guessed from the dates: the scan of this
            # repository fails, says why, and writes nothing that would pass for the changes of those days.
            down = scan_upstream.urllib.error.URLError("down")
            many = [([update(1, moved, head)], True)] * 5
            for updates, patch, why in (
                    (down, {}, "what the branch got in the last 7 days cannot be established: <urlopen error down>"),
                    ([({"message": "Not Found"}, False)], {}, "GitHub gave no list of the updates of main in o/fw"),
                    ([([{"timestamp": ago(1)}], False)], {}, "GitHub gave no list of the updates of main in o/fw"),
                    ([([{"timestamp": ago(1), "before": start}], False)], {}, "GitHub gave no list of the updates of main in o/fw"),
                    (many, {"UPDATE_PAGES": 2}, "main of o/fw has more updates in the last 7 days than the 200 that are read"),
                    ([([update(1, "a" * 40, head)], False)], {}, "this checkout lacks commit aaaaaaaaaaaa, which main of o/fw was at before "
                                                                 + ago(1) + ": fetch origin")):
                with mock.patch.multiple(scan_upstream, UPDATE_PAGES=patch.get("UPDATE_PAGES", scan_upstream.UPDATE_PAGES)):
                    got, said, asked = scan(repo, updates, "--days", "7", want=1)
                self.assertIsNone(got, why)
                self.assertIn(why, said)
            for days in ("365", "400"):  # (no period is longer than a year)
                got, said, asked = scan(repo, week, "--days", days, want=1)
                self.assertEqual((got, asked), (None, []))
                self.assertIn("--days %s is too many" % days, said)
            # A clone cut short has not every commit of a range, and nothing says which it lacks: also where it has
            # the commit the days start at, since a merge in between may be cut off behind it. It is not read at all.
            for depth, updates in (("1", week), ("3", [([update(1, moved, head)], False)])):
                short = Path(tmp) / ("short" + depth)
                subprocess.run(["git", "clone", "-q", "--depth", depth, "file://%s" % repo, str(short)], check=True, capture_output=True)
                git(short, "remote", "set-url", "origin", "git@github.com:o/fw.git")
                got, said, asked = scan(short, updates, "--days", "7", want=1)
                self.assertEqual((got, asked), (None, []), depth)
                self.assertIn("the checkout's history is cut short (a shallow clone): it has not every commit of a range", said)
            # (and an origin that is not on GitHub has no such record)
            git(repo, "remote", "set-url", "origin", "https://example.com/o/fw.git")
            got, said, asked = scan(repo, week, "--days", "7", want=1)
            self.assertEqual((got, asked), (None, []))
            self.assertIn("the checkout's origin is not a repository on GitHub", said)
            for bad in ("0", "-3"):
                with mock.patch.object(sys, "argv", ["scan_upstream.py", "--repo-dir", str(repo), "--out", "x", "--days", bad]), \
                        redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    scan_upstream.main()
        for url, full in (("https://github.com/sgl-project/sglang.git", "sgl-project/sglang"), ("git@github.com:vllm-project/vllm", "vllm-project/vllm"),
                          ("https://github.com/o/fw/", "o/fw"), ("https://gitlab.com/o/fw.git", ""), ("/local/clone", ""), ("", "")):
            with mock.patch.object(scan_upstream, "git", return_value=mock.Mock(stdout=url + "\n", returncode=0)):
                self.assertEqual(scan_upstream.github_repo(Path(".")), full, url)


class AuditPlatformGatesTest(unittest.TestCase):
    def test_python_rules(self):
        src = textwrap.dedent("""\
            if _is_cuda:
                pass
            ok = t.is_cuda
            if not _is_hip:
                pass
            raise ValueError("CUDA only")
            default = "trtllm" if major >= 10 else "fa3"
            if is_gfx95_supported():
                pass
            """)
        cats = {e["line"]: e for e in audit_platform_gates.scan_text("x.py", src, audit_platform_gates.PY_RULES)}
        self.assertEqual(cats[1]["category"], "cuda_gate")
        self.assertNotIn(3, cats)
        self.assertEqual(cats[4]["category"], "hip_excluded")
        self.assertEqual(cats[6]["category"], "unsupported_note")
        self.assertEqual(cats[7]["category"], "capability_check")
        self.assertIn("gfx1250", cats[7]["note"])
        self.assertEqual(cats[8]["category"], "arch_gate")

    def test_device_rules(self):
        src = "v += __shfl_xor_sync(0xffffffffu, v, 16);\nconstexpr int kWarpSize = 32;\nok();\n"
        hip = audit_platform_gates.scan_text("jit/csrc/norm_rope.cuh", src, audit_platform_gates.DEVICE_RULES)
        self.assertEqual([e["line"] for e in hip], [1, 2])
        self.assertTrue(hip[0]["note"].startswith("built for HIP"))
        nv = audit_platform_gates.scan_text("csrc/cutlass_ext/x.cuh", src, audit_platform_gates.DEVICE_RULES)
        self.assertEqual(nv[0]["note"], "NVIDIA-only file?")


class AuditHostSyncsTest(unittest.TestCase):
    SRC = textwrap.dedent("""\
        import torch

        class Backend:
            def __init__(self, x):
                self.n = int(x.max().item())

            def init_forward_metadata(self, batch):
                total = int(batch.seq_lens.sum().item())
                host = batch.seq_lens_cpu.max().item()
                idx = batch.page_indptr.to(self.device)
                fast = batch.page_indptr.to(self.device, non_blocking=True)
                t = torch.tensor([1, 2], device=self.device)
                return total, host, idx, fast, t

            def init_cuda_graph_state(self, x):
                return x.tolist()

            def forward_extend(self, q):
                torch.cuda.synchronize()
                return q
        """)

    def test_findings(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "backend.py"
            p.write_text(self.SRC)
            found = audit_host_syncs.scan([p])
        by_line = {f["line"]: f for f in found}
        self.assertEqual(by_line[5]["temperature"], "cold")                 # __init__
        self.assertEqual((by_line[8]["kind"], by_line[8]["temperature"]), ("sync", "warm"))
        self.assertEqual(by_line[9]["kind"], "host_side")                   # seq_lens_cpu
        self.assertEqual(by_line[10]["kind"], "copy")                       # blocking .to(device)
        self.assertNotIn(11, by_line)                                       # non_blocking=True
        self.assertEqual(by_line[12]["call"], "torch.tensor(..., device=)")
        self.assertEqual(by_line[16]["temperature"], "cold")                # init_cuda_graph_state
        self.assertEqual((by_line[19]["call"], by_line[19]["temperature"]), (".synchronize()", "warm"))



FAKE_TMUX = """#!/bin/sh
echo "$*" >> "$FAKE/log"
case "$1" in
  has-session) [ -n "$FAKE_HAS" ]; exit $? ;;
  capture-pane) n=$(cat "$FAKE/n" 2>/dev/null || echo 0)
                if [ -f "$FAKE/screen$n" ]; then cat "$FAKE/screen$n"; else cat "$FAKE/last"; fi
                echo $((n + 1)) > "$FAKE/n" ;;
  load-buffer) cat > "$FAKE/buffer" ;;
esac
exit 0
"""


class RunInTmuxTest(unittest.TestCase):
    """scripts/run_in_tmux.sh against a fake tmux whose pane shows the screens a test scripts."""

    READY = "❯ \n  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        (self.d / "bin").mkdir()
        tmux = self.d / "bin" / "tmux"
        tmux.write_text(FAKE_TMUX)
        tmux.chmod(0o755)
        self.task = self.d / "task.txt"
        self.task.write_text("use /workspace/inferpilot/inferpilot.js with mode=scan, inferpilot_dir=/workspace/inferpilot\n")

    def run_script(self, screens, has=""):
        (self.d / "n").unlink(missing_ok=True)
        for i, s in enumerate(screens):
            (self.d / ("screen%d" % i)).write_text(s)
        (self.d / "last").write_text(screens[-1])
        env = {"PATH": "%s:/usr/bin:/bin" % (self.d / "bin"), "FAKE": str(self.d), "FAKE_HAS": has,
               "POLL_S": "0", "TRIES": "8", "INFERPILOT_HOME": "/workspace/inferpilot"}
        r = subprocess.run(["bash", str(SCRIPTS / "run_in_tmux.sh"), str(self.task)], env=env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        log = (self.d / "log").read_text().splitlines()
        return r.returncode, log, r.stderr

    def test_starts_claude_code_and_hands_over_the_task_once(self):
        rc, log, err = self.run_script(["", self.READY])
        self.assertEqual(rc, 0, err)
        self.assertIn("new-session -d -s inferpilot -x 200 -y 50 bash -i", log)
        self.assertIn("send-keys -t inferpilot cd /workspace/inferpilot && IS_SANDBOX=1 claude --dangerously-skip-permissions Enter", log)
        self.assertEqual(log[-3:], ["load-buffer -b inferpilot-task -", "paste-buffer -p -d -b inferpilot-task -t inferpilot",
                                    "send-keys -t inferpilot Enter"])
        self.assertEqual((self.d / "buffer").read_text(),
                         "use /workspace/inferpilot/inferpilot.js with mode=scan, inferpilot_dir=/workspace/inferpilot")

    def test_an_existing_session_is_reused(self):
        rc, log, _ = self.run_script([self.READY], has="1")
        self.assertEqual(rc, 0)
        self.assertFalse([c for c in log if c.startswith("new-session")])

    def test_a_first_start_question_stops_it_unanswered(self):
        for screen in ("Quick safety check: Is this a project you trust?\n ❯ No, exit\n   Yes, I trust this folder\n",
                       "WARNING: Claude Code running in Bypass Permissions mode\n ❯ No, exit\n   Yes, I accept\n",
                       "Do you want to use this API key?\n"):
            (self.d / "log").unlink(missing_ok=True)
            rc, log, err = self.run_script([screen])
            self.assertEqual(rc, 3, screen)
            self.assertIn("claude-config", err)
            self.assertFalse([c for c in log if c.startswith(("send-keys -t inferpilot Down", "paste-buffer"))], screen)

    def test_a_login_prompt_means_no_key(self):
        for screen in ("Select a login method:\n", "Paste code here if prompted >"):
            rc, _, err = self.run_script([screen])
            self.assertEqual(rc, 4, screen)
            self.assertIn("no key", err)

    def test_gives_up_without_a_prompt(self):
        rc, log, _ = self.run_script(["loading"])
        self.assertEqual(rc, 5)
        self.assertFalse([c for c in log if c.startswith("paste-buffer")])


if __name__ == "__main__":
    unittest.main()
