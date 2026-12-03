"""Offline unit tests for the scan and audit scripts (no network, no GPU).

    python3 -m unittest discover -s tests -p 'test_*.py'
"""
import argparse
import copy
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
import leak_scan  # noqa: E402
import model_support  # noqa: E402
import find_skill  # noqa: E402
import gpu_status  # noqa: E402
import harness  # noqa: E402
import propose_knowledge  # noqa: E402
import run_lock  # noqa: E402
import scan_ci  # noqa: E402
import scan_issues  # noqa: E402
import scan_log  # noqa: E402
import scan_upstream  # noqa: E402
import weekly_report  # noqa: E402


def dashboard(store=None):
    """The model support dashboard as a scan's scan log carries it: the repository's, written with no network.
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


class ScanLogTest(unittest.TestCase):
    """A scan's log: checked before it is shared. The check reads no network."""

    def test_repo_from_url(self):
        for url in ("https://github.com/At1a8/inferpilot.git", "git@github.com:At1a8/inferpilot.git", "https://github.com/At1a8/inferpilot"):
            self.assertEqual(scan_log.repo_from_url(url), "At1a8/inferpilot")
        self.assertEqual(scan_log.repo_from_url("https://gitlab.com/a/b.git"), "")

    def test_a_private_detail_stops_the_report(self):
        body = "| 1 | fix X | see rocm.docs.amd.com |\nlocal models `/data/models/some-model`\nhost gpu-node-7\nsee confluence"
        self.assertEqual([l.split(":")[0] for l in scan_log.leaks(body, "gpu-node-7")], ["2", "3", "4"])
        self.assertEqual(scan_log.leaks("| 1 | GLM crashes with --dcp-size 8 | #41299 |", "gpu-node-7"), [])

    def test_a_sibling_machine_and_a_storage_root_stop_the_report(self):
        body = "ran on gpu-node-8\nweights in /models/x\nok"
        self.assertEqual([l.split(":")[0] for l in scan_log.leaks(body, "gpu-node-7")], ["1", "2"])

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
        self.assertEqual([l.split(":")[0] for l in scan_log.untitled(body)], ["1", "3", "4", "8", "9", "10", "11", "12"])

    def test_check_exit_codes(self):
        template = (Path(__file__).resolve().parent.parent / "templates" / "scan_log.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as d:
            leaky, untitled, long, bare, filled = (Path(d) / n for n in ("leaky.md", "untitled.md", "long.md", "bare.md", "filled.md"))
            leaky.write_text("weights in /data/models/x\n" + dashboard())
            untitled.write_text("| [#48414](https://github.com/sgl-project/sglang/pull/48414) | 2026-11-16 |\n"
                                + dashboard())
            long.write_text(dashboard() + "\n" + "x" * (scan_log.ISSUE_LIMIT + 1))
            bare.write_text(template)
            filled.write_text(model_support.BLOCK.sub(lambda m: dashboard(), template))
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                self.assertEqual(scan_log.main(["check", str(filled)]), 0,
                                 "the template is public-safe and titled, and with its dashboard written in it may be shared")
                self.assertEqual(scan_log.main(["check", str(leaky)]), 3)
                self.assertEqual(scan_log.main(["check", str(untitled)]), 5)
                self.assertEqual(scan_log.main(["check", str(bare)]), 7, "the template's block for the dashboard is not one")
                self.assertEqual(scan_log.main(["check", str(long)]), 4)
            self.assertIn("scripts/model_support.py render", err.getvalue(), "the report is told how to get its dashboard")

    def test_a_report_without_a_dashboard_that_reads_back_is_not_shared(self):
        whole = "# InferPilot scan log 2026-11-30 — sglang main `6d7573d3bf`\n\n" + dashboard() + "\n"
        self.assertEqual((scan_log.check(whole)["dashboard"], scan_log.verdict(scan_log.check(whole))), ("", 0))
        # (Whatever the repository's table holds, a row without a pull request too: its cells move with the pull
        # requests that scans' curators open.)
        row = next(line for line in whole.splitlines() if line.startswith("| ↳ AMD |"))
        in_words = re.sub(r"^(\| ↳ AMD \|)[^|]*\|", r"\1 yes, since October |", row)
        for what, body in (("no dashboard", model_support.BLOCK.sub("", whole)),
                           ("its closing marker gone", whole.replace(model_support.CLOSE, "")),
                           ("a row of a table gone", whole.replace(row + "\n", "", 1)),
                           ("a cell rewritten in words", whole.replace(row, in_words, 1)),
                           ("the time it was read gone", whole.replace("pulls=%s " % model_support.load_store().as_of["pulls"], ""))):
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(scan_log.verdict(scan_log.check(body)), 7, what)
            self.assertIn("model support dashboard", err.getvalue(), what)
        # what a reader may do to it: the words around the tables are not what the next scan reads
        reworded = whole.replace("Nothing is run for it.", "Nothing was run.")
        self.assertEqual(scan_log.verdict(scan_log.check(reworded)), 0)

    def test_a_root_this_machine_mounts_storage_on_is_local_whatever_its_name(self):
        with tempfile.TemporaryDirectory() as d:
            mounts = Path(d) / "mounts"
            mounts.write_text("overlay / overlay rw 0 0\nproc /proc proc rw 0 0\n/dev/sdb1 /lustre ext4 rw 0 0\n"
                              "/dev/sdb1 /etc/hosts ext4 rw 0 0\n/dev/sdc1 /var xfs rw 0 0\nnfs:/v /gpfs/x nfs rw 0 0\n"
                              "/dev/sdd1 /fast\\040disk ext4 rw 0 0\n")
            self.assertEqual(scan_log.mounted_roots(str(mounts)), ("fast disk", "gpfs", "lustre"),
                             "the kernel's \\040 read as the space it stands for; not the system's own: /etc, /proc, /var")
            self.assertEqual(scan_log.mounted_roots(str(Path(d) / "none")), ())
        local = scan_log.local_paths(("lustre", "fast disk"))
        for line in ("weights in /lustre/models/x", "weights in /" + "srv/models/x", "weights in /fast disk/x", "model_path=/lustre",
                     "model_path=/" + "data"):
            self.assertTrue(local.search(line), line)
        for line in ("logs in /var/log/x.log", "see /usr/lib/python3/x.py", "see /database/x", "huggingface.co/models", "a/b/data"):
            self.assertFalse(local.search(line), line)

    def test_a_secret_stops_the_report_and_is_listed_redacted(self):
        token = "ghp_" + "A1b2" * 9
        found = scan_log.leaks("ok\nCI said: export GITHUB_TOKEN=%s for the job\n" % token)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].startswith("2: ") and "<secret>" in found[0] and token not in found[0], found[0])
        self.assertEqual(scan_log.verdict(scan_log.check("a key %s here\n" % token)), 3)

    def test_it_never_writes(self):
        src = (Path(__file__).resolve().parent.parent / "scripts" / "scan_log.py").read_text()
        self.assertNotRegex(src, r"method=|\"POST\"|\"PATCH\"|\"PUT\"|\"DELETE\"")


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

    def test_the_repositorys_table_reads_and_is_kept_as_save_writes_it(self):
        """Its cells are not held here. They move with the pull request a scan's curator opens for the table (save
        --state), which changes knowledge/ alone and has to pass these tests as it is: what holds here is what no scan
        moves."""
        store = model_support.load_store()
        self.assertEqual((len(store.models), len(store.platforms), len(store.features), len(store.keys())), (7, 2, 21, 294))
        self.assertEqual({self.text(store, "%s_nvidia_amd-monokernel" % m["id"]) for m in store.models}, {"–"},
                         "the AMD monokernel does not apply to an NVIDIA row")
        self.assertRegex(store.as_of["pulls"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", "when its pull requests were read")
        self.assertEqual(sorted(store.as_of["commits"]), sorted(store.repos.values()), "the commit each repository was read up to")
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in store.as_of["commits"].values()))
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

    def test_glm53_quark_checkpoint_is_a_row_not_a_flash_alias(self):
        store = model_support.load_store()
        checkpoint = "amd/GLM-5.3-Quark-MXFP4-AttnFP8"
        model = store.named("model", checkpoint)
        quark, flash = model["id"], "glm-5.3-flash"
        self.assertNotEqual(quark, flash)
        self.assertEqual(model["checked_as"], checkpoint)
        for title, files, expected in (
                (f"[AMD] MTP for {checkpoint}", (), [quark]),
                ("[AMD] GLM-5.3 MXFP4 MI355X monokernel command", (), [quark]),
                ("[AMD] GLM-5.3 MI355X MXFP4 AgentX deployment", (), [quark]),
                ("[Doc] [AMD] cookbook: Run the GLM-5.3 MI355X AgentX TP4 command with write-back HiCache", (), [quark]),
                ("[Feat] [MI355X] glm53: Serve the MXFP4 checkpoint", (), [quark]),
                ("[Fix] glm53: Define check_layer.py's --mxfp4 once", (), [quark]),
                ("[AMD] Add HiCache coverage", ("test/amd/test_glm53_mxfp4.py",), [quark]),
                ("[AMD] GLM-5.3-Flash-Quark-MXFP4: TP4", (), [flash]),
                ("[AMD] GLM-5.3-Flash: serve the MXFP4 checkpoint", (), [flash]),
                (f"[AMD] TP4 for GLM-5.3-Flash and {checkpoint}", (), [flash, quark]),
                ("[AMD] GLM-5.3-Flash and glm53: Serve the MXFP4 checkpoint", (), [flash, quark]),
                ("[AMD] GLM-5.3 and GLM-5.3-Flash: serve the MXFP4 checkpoint", (), [flash]),
                ("[AMD] GLM-5.2 MXFP4: TP4", (), [])):
            with self.subTest(title=title):
                self.assertCountEqual(model_support.names(store, title, files).get("models", []), expected)
        # mono#123 uses the same component prefix as mono#126 but explicitly serves the 5.2 checkpoint.
        self.assertNotIn(quark, model_support.names(store, "[MI355X] glm53: Serve GLM-5.2's Quark MXFP4 checkpoint",
                                                    repo_key="mono").get("models", []))
        dash, state = model_support.start(store)
        block = model_support.render(state, dash)
        self.assertEqual(block.count(f"| **{checkpoint}** |"), len(store.groups))
        seen = model_support.read_report(block, store)["seen"]
        self.assertEqual({(p, f) for m, p, f in seen if m == quark},
                         {(p["id"], f["id"]) for p in store.platforms for f in store.features})

    def test_a_checkpoint_publisher_is_not_a_platform_tag(self):
        dash = model_support.load_store()
        name = "amd/GLM-5.3-Quark-MXFP4-AttnFP8"
        model = dash.named("model", name)["id"]
        for title, files, platforms in (
                (f"[CUDA] Support FP4 for {name}", (), ["nvidia"]),
                (f"Support FP4 for https://huggingface.co/{name}", (), ["nvidia"]),
                (f"[AMD] Support FP4 for {name}", (), ["amd"]),
                (f"MTP for {name} on MI355X", (), ["amd"]),
                (f"Support FP4 for {name}", ["test/registered/amd/test_quark.py"], ["nvidia", "amd"])):
            with self.subTest(title=title, files=files):
                self.assertEqual(model_support.names(dash, title, files)["platforms"], platforms)
        # Even with an already supported AMD cell, the CUDA PR must survive the supported-cell filter.
        for platform, cell in (("amd", "#11"), ("nvidia", "✗")):
            dash.put((model, platform, "fp4-weights"), model_support.parse_cell(cell))
        hit = model_support.names(dash, f"[CUDA] Support FP4 for {name}")
        cells = model_support.open_cells(dash, hit, {"kind": "open", "repo": "", "number": 12})
        self.assertIn((model, "nvidia", "fp4-weights"), [(c["model"], c["platform"], c["feature"]) for c in cells])

    def test_a_quark_runner_change_rechecks_refused_fp4_cells_without_naming_a_model(self):
        dash = model_support.load_store()
        model = dash.named("model", "amd/GLM-5.3-Quark-MXFP4-AttnFP8")["id"]
        dash.put((model, "nvidia", "fp4-weights"), model_support.parse_cell("✗"))
        path = "python/sglang/srt/layers/quantization/quark/schemes/quark_w4a4_mxfp4_moe.py"
        commit = {"subject": "Add CUDA MXFP4 MoE runner", "sha": "a" * 40, "date": "2026-11-28", "files": [path]}
        leads = {l["ref"]: l for l in model_support.commit_leads(dash, [commit])}
        check = leads["check:fp4-weights"]
        self.assertIn((model, "nvidia"), [(c["model"], c["platform"]) for c in check["cells"]])
        self.assertEqual(check["commits"][0]["files"], [path])
        for unrelated in (dict(commit, files=["unrelated.py"]), dict(commit, subject="Tidy imports")):
            self.assertNotIn("check:fp4-weights", [l["ref"] for l in model_support.commit_leads(dash, [unrelated])])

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
        report = "# InferPilot scan log 2026-11-29\n\n" + model_support.render(s, earlier)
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
        dash, state = model_support.start(self.tiny())
        self.assertTrue(model_support.refresh_pulls(dash, state, self.github({20: self.pull(20), 21: self.pull(21), 14: self.pull(14, base="miles")})))
        self.assertEqual((self.text(dash, "kimi_amd_pd"), self.text(dash, "glm_nvidia_sp")), ("open #20", "✗; closed #13"))
        self.assertIn("`o/fw#13` is not on GitHub any more", state["notes"][0], "a pull request that is gone does not stop the others")
        # The time the dashboard was read moves on only when everything was read.
        listing = lambda url, retries=0: []  # noqa: E731
        with mock.patch.object(model_support, "get_pull", self.github({})), mock.patch.object(model_support.gh, "request", listing), \
                mock.patch.object(model_support, "now", lambda: "2026-11-30T07:00:00Z"):
            dash, state = model_support.refresh(self.tiny())
            self.assertEqual(dash.as_of["pulls"], "2026-11-30T07:00:00Z")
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
        leads, read = model_support.opened_leads(dash, state, listing, self.github({
            62: self.pull(62, "draft", base="miles", title="t62"), 63: self.pull(63, "merged", base="miles", title="t63")}))
        self.assertTrue(read)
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
        alone = {"pulls": {}, "notes": []}
        self.assertEqual([l["as"] for l in model_support.opened_leads(dash, alone, listing, self.github({}))[0]],
                         ["draft #62", "#63", "open mono#9"])
        self.assertEqual({k: v.get("partial") for k, v in alone["pulls"].items()}, {"o/fw#62": True, "o/fw#63": True, "o/mono#9": True})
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
            # A shallow checkout that lacks the commit the dashboard was read up to is read since the time, and has
            # not every commit since: the dashboard says what was not looked at, where a full checkout says nothing.
            with tempfile.TemporaryDirectory() as shallow:
                subprocess.run(["git", "clone", "-q", "--depth", "1", "file://" + d, shallow], check=True, capture_output=True)
                # (a full checkout that lacks the commit has every commit since the time: main was rewritten)
                for checkout, upto, said in ((shallow, first, True), (d, first, False), (d, "0" * 40, False)):
                    store = self.tiny()
                    store.as_of["commits"]["o/fw"] = upto
                    dash, state = model_support.refresh(store, repo_dir=checkout, github=False)
                    lacks = [n for n in state["notes"] if "is shallow and lacks the commit the dashboard was read up to (%s)" % upto[:10] in n]
                    # It stays as of the commit it was read up to, and of its time: a scan with the history reads them all.
                    self.assertEqual((len(lacks), dash.as_of["commits"]["o/fw"], dash.as_of["commits_at"] == store.as_of["pulls"]),
                                     (int(said), upto if said else head, said), (checkout, upto))
                    self.assertEqual([l["ref"] for l in state["leads"]], ["#8"] if said else ["#8", "check:sp"],
                                     "what the checkout has is looked at all the same")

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
        # The reason goes into the scan log as it is, and an issue has a length: a cell is not set without one,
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
        model_support.find_leads(again, s2, github=True, listing=lambda url, retries=0: [], pull_of=self.github({
            70: self.pull(70, "open", title="t70"), 71: self.pull(71, "closed"), 72: self.pull(72), 73: model_support.urllib.error.URLError("down")}))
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
        self.assertEqual(s2["dropped"], 1, "and the scan's state says how many: nobody decided them")
        with tempfile.TemporaryDirectory() as d:
            model_support.write_state(str(Path(d, "scan.json")), again, s2)
            self.assertEqual(model_support.read_state(str(Path(d, "scan.json")))[1]["dropped"], 1,
                             "through the commands that read the scan's dashboard and write it again (set, skip)")
        s2["carried"] = {"open #70": [("glm", "amd", "sp")]}
        model_support.find_leads(again, s2, github=False)
        self.assertNotIn("dropped", s2, "listed again with none beyond those it keeps, it says so no longer")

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
                                     pull_of=self.github({82: self.pull(82, "open")}))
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
                                     pull_of=self.github({82: self.pull(82, "open")}))
        self.assertEqual(asked[-1], ("a" * 40, "2026-11-25T00:00:00Z"))
        self.assertEqual(([(l["as"], [c["feature"] for c in l["cells"]]) for l in s2["leads"]], "grown" in s2, s2["notes"]),
                         ([("open #82", ["pd"]), ("#84", ["sp"])], False, []), "read whole this time: nothing of it goes on")
        self.assertNotIn("grown:", model_support.render(s2, again))
        # Through the files, as a scan does it: refresh writes the scan's dashboard, set and render read it again.
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("store.json", json.dumps(self.TINY)), ("previous.md", report),
                               ("scan_log.md", "# InferPilot scan log\n\n## 5. Model support dashboard\n\n## Notes\n")):
                Path(d, name).write_text(text, encoding="utf-8")
            scan = str(Path(d, "model_support.json"))
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                self.assertEqual(model_support.main(["refresh", "--store", str(Path(d, "store.json")), "--no-github", "--out", scan,
                                                     "--previous", str(Path(d, "previous.md"))]), 0, err.getvalue())
                self.assertEqual(model_support.main(["set", "--state", scan, "--model", "glm", "--platform", "amd", "--feature", "pd", "--cell", "",
                                                     "--why", "nothing found", "--no-github"]), 0, err.getvalue())
                self.assertEqual(model_support.main(["render", "--state", scan, "--into", str(Path(d, "scan_log.md"))]), 0, err.getvalue())
            written = Path(d, "scan_log.md").read_text(encoding="utf-8")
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
            model_support.find_leads(gone, s5, repo_dir=d, github=False)
            self.assertEqual((gone.as_of["commits"]["o/mono"], [n for n in s5["notes"] if "could not be read" in n]),
                             ("c" * 40, ["Where main pins o/mono could not be read (python/pyproject_other.toml, as `pins` in the table has it): "
                                         "the cells of the features kept there are as of cccccccccc, and whether main still pins that commit "
                                         "is to check."]))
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
        self.assertEqual(state["unread"], {"glm/amd/pd": ["#999"]}, "and the scan's state says that nobody read it")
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
        self.assertEqual(state["unread"], {"glm/amd/pd": ["#62"]}, "the scan's state says which pull requests no one read: it gives no table")
        got = model_support.set_cell(dash, state, "glm", "amd", "pd", "draft #62", "ready since",
                                     fetch=self.github({62: self.pull(62, "open", base="miles")}))
        self.assertEqual((got["cell"], state["pulls"]["o/fw#62"].get("partial")), ("open #62 into miles", None))
        self.assertNotIn("unread", state, "set again with GitHub read, the cell holds nothing as written")
        # What a reader wrote as on main while GitHub was not read is no word that main has it. Set again with
        # GitHub read, the pull request takes the base GitHub gives it, unlike one the table has on main.
        got = model_support.set_cell(dash, state, "glm", "amd", "sp", "#63", "merged, by the reader's word", fetch=self.github({63: down}))
        self.assertEqual((got["cell"], state["unread"]), ("#63", {"glm/amd/sp": ["#63"]}))
        got = model_support.set_cell(dash, state, "glm", "amd", "sp", "#63", "merged, as GitHub has it",
                                     fetch=self.github({63: self.pull(63, "merged", base="miles")}))
        self.assertEqual((got["cell"], "unread" in state), ("merged #63 into miles", False))
        # One the table the scan started from has on main keeps that through the same: a scan found it there once,
        # whatever branch GitHub says the pull request itself merged into.
        got = model_support.set_cell(dash, state, "kimi", "nvidia", "pd", "#10; open #64", "a follow-up", fetch=self.github({10: down, 64: down}))
        self.assertEqual((got["cell"], state["unread"]), ("#10; open #64", {"kimi/nvidia/pd": ["#10", "#64"]}))
        got = model_support.set_cell(dash, state, "kimi", "nvidia", "pd", "#10; open #64", "a follow-up", fetch=self.github({
            10: self.pull(10, "merged", base="miles"), 64: self.pull(64)}))
        self.assertEqual((got["cell"], "unread" in state), ("#10; open #64", False))
        # What was read is not asked for again; and with github false, each pull request is kept as written,
        # whatever was read of it before.
        state["pulls"]["o/fw#20"] = self.pull(20, "draft")
        got = model_support.set_cell(dash, state, "kimi", "amd", "pd", "#20", "w", fetch=self.github({}))
        self.assertEqual((got["cell"], got["notes"]), ("draft #20", ["#20 is draft on GitHub: written as `draft #20`"]))
        got = model_support.set_cell(dash, state, "kimi", "amd", "pd", "#20", "the reader's word, GitHub not asked", github=False)
        self.assertEqual((got["cell"], got["notes"]), ("#20", []))
        # One that left its cell is not in it: written as closed and not read, beside one GitHub gives as open again.
        got = model_support.set_cell(dash, state, "glm", "amd", "sp", "✗; closed #30; closed #31", "two attempts",
                                     fetch=self.github({30: down, 31: self.pull(31, "open")}))
        self.assertEqual((got["cell"], state["unread"]), ("✗; open #31", {"kimi/amd/pd": ["#20"]}))
        with tempfile.TemporaryDirectory() as d:
            model_support.write_state(str(Path(d, "scan.json")), dash, state)
            self.assertEqual(model_support.read_state(str(Path(d, "scan.json")))[1]["unread"], state["unread"], "kept with the scan's dashboard")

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
        good = "# InferPilot scan log 2026-11-28\n\n" + model_support.render(s, earlier)
        partial = (Path(__file__).resolve().parent.parent / "templates" / "scan_log.md").read_text(encoding="utf-8")
        before = "# a report from before the dashboard\n"
        older_d, s_older = model_support.start(self.tiny(kimi_amd_pd="closed #20"))
        older_d.as_of = {"pulls": "2026-11-26T06:00:00Z", "commits": {"o/fw": "c" * 40}}
        older = "# InferPilot scan log 2026-11-26\n\n" + model_support.render(s_older, older_d)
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

    def test_the_commands(self):
        template = (Path(__file__).resolve().parent.parent / "templates" / "scan_log.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as d:
            store, state, report = (str(Path(d, n)) for n in ("store.json", "model_support.json", "scan_log.md"))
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
            # its table moves with the curator's pull request, made on main (propose_knowledge.py --table), so save
            # takes no scan's dashboard.
            self.assertEqual(run("save", "--store", store)[0], 0)
            self.assertEqual(Path(store).read_text(encoding="utf-8"), model_support.store_text(model_support.Dashboard(self.TINY)))
            with self.assertRaises(SystemExit, msg="a scan's dashboard is not written to the repository's file"):
                run("save", "--state", state, "--store", store)
            self.assertEqual(Path(store).read_text(encoding="utf-8"), model_support.store_text(model_support.Dashboard(self.TINY)))
            self.assertEqual(run("render", "--state", str(Path(d, "nothing.json")))[0], 1)

    def test_a_scan_that_read_everything_gives_the_table_that_the_curator_proposes(self):
        """table_from: the scan's cells and the time it read at, for the pull request that moves the table
        (scripts/propose_knowledge.py --table). The table says up to when everything was read, so only a scan that read
        everything gives one: any other gives none, and says why."""
        store = self.tiny()
        dash, state = model_support.start(store)
        github = self.github({20: self.pull(20, "open"), 21: self.pull(21, "merged", at="2026-11-28"), 14: self.pull(14, base="miles"),
                              13: self.pull(13, "closed")})
        self.assertTrue(model_support.refresh_pulls(dash, state, github))
        at = "2026-12-01T13:39:27Z"
        read = {"pulls": at, "commits": {"o/fw": "c" * 40, "o/mono": "b" * 40}, "commits_at": at, "at": at}
        dash.as_of = dict(read)
        cells = lambda d: {k: model_support.cell_text(v) for k, v in d.cells.items()}  # noqa: E731
        # A merge that took a ✗ off its cell on GitHub's word alone: until a reader confirms it on main, no table.
        self.assertEqual(model_support.table_from(store, dash, state), (
            None, ["no reader confirmed on main what the merge of a pull request was taken to mean for SP · Kimi-K3.1 · AMD"], []))
        # Confirmed: the table is the scan's dashboard, as of the time and the commits the scan read at.
        model_support.set_cell(dash, state, "kimi", "amd", "sp", "#21", "test/amd/test_kimi_sp.py runs it on MI355X", fetch=github)
        table, why, kept = model_support.table_from(store, dash, state)
        self.assertEqual((why, kept, cells(table)), ([], [], cells(dash)))
        self.assertEqual((self.text(table, "kimi_amd_pd"), self.text(table, "kimi_amd_sp")), ("open #20", "#21"))
        self.assertEqual(table.as_of, {"pulls": at, "commits": read["commits"]}, "when the scan made its dashboard is not the table's to say")
        self.assertEqual(self.text(store, "kimi_amd_pd"), "draft #20", "the table it was given is not changed")
        self.assertEqual(cells(model_support.Dashboard(json.loads(model_support.store_text(table)))), cells(table), "kept as a file, it reads back")
        # What a scan did not read, each alone: a lead nobody decided, leads beyond those a dashboard keeps (no reader
        # was shown them), GitHub or the checkout not read whole, no checkout at all, a pull request that a reader
        # wrote into a cell while GitHub was not read for it.
        lead = {"id": "L1", "kind": "opened", "ref": "#62", "as": "open #62", "title": "t", "date": "", "url": "", "cells": []}
        for change, said in (
                (lambda d, s: s.update(leads=[dict(lead)]), "1 lead is undecided: L1"),
                (lambda d, s: s.update(dropped=3), "3 leads are undecided (3 of them beyond those a dashboard keeps)"),
                (lambda d, s: s.update(leads=[dict(lead)], dropped=2), "3 leads are undecided: L1 (2 of them beyond those a dashboard keeps)"),
                (lambda d, s: d.as_of.update(pulls="2026-11-25T00:00:00Z"), "GitHub was not read for all the dashboard needs"),
                (lambda d, s: d.as_of.update(commits_at="2026-11-25T00:00:00Z"), "the framework's checkout was not read for all the dashboard needs"),
                (lambda d, s: d.as_of.pop("commits_at"), "the framework's checkout was not read for all the dashboard needs"),
                (lambda d, s: model_support.set_cell(d, s, "glm", "amd", "pd", "open #50; open #51", "two attempts", github=False),
                 "GitHub was not read for #50, #51 of PD · GLM-5.3-Flash · AMD: a reader wrote them, and they are as written")):
            d2, s2 = copy.deepcopy(dash), copy.deepcopy(state)
            change(d2, s2)
            self.assertEqual(model_support.table_from(store, d2, s2), (None, [said], []), said)
        decided = {**copy.deepcopy(state), "leads": [{**lead, "decided": "skipped: about another model"}]}
        self.assertEqual(model_support.table_from(store, dash, decided)[1], [], "a lead that is decided keeps no table back")
        # Nor does a scan that changed no cell: the table would move for its time alone.
        same, s0 = model_support.start(store)
        same.as_of = dict(read)
        self.assertEqual(model_support.table_from(store, same, s0), (None, ["no cell differs from the table"], []))
        # One thing a scan that read everything may not have read. A cell that counted as supported when the leads
        # were listed took none: by a merge the scan took for support, which a reader then finds reachable only; or in
        # the table already, which a reader then empties for a revert. The cells go in, and the table keeps the time
        # it was read at: the next scan lists the leads of those cells.
        d3, s3 = copy.deepcopy(dash), copy.deepcopy(state)
        model_support.set_cell(d3, s3, "kimi", "amd", "sp", "(#21)", "merged, and no test or recipe runs it", fetch=github)
        table, why, kept = model_support.table_from(store, d3, s3)
        self.assertEqual((why, kept, self.text(table, "kimi_amd_sp"), self.text(table, "kimi_amd_pd"), table.as_of),
                         ([], ["SP · Kimi-K3.1 · AMD"], "(#21)", "open #20", {**store.as_of, "at": at}))
        d4, s4 = copy.deepcopy(dash), copy.deepcopy(state)
        model_support.set_cell(d4, s4, "kimi", "nvidia", "pd", "", "a commit of main reverts the pull request it cited", fetch=github)
        table, why, kept = model_support.table_from(store, d4, s4)
        self.assertEqual((why, kept, self.text(table, "kimi_nvidia_pd"), table.as_of),
                         ([], ["PD · Kimi-K3.1 · NVIDIA"], "", {**store.as_of, "at": at}))
        # Such a table says when its scan made it, so that its line of times is another one, as in every table a
        # scan gives: of two that started from the same table, the second does not merge into the first without a
        # human, whatever cells each changed. A scan that starts from it lists what happened since the time it
        # keeps, and gives a table read as of its own.
        lines = lambda d: model_support.store_text(d).splitlines()  # noqa: E731
        self.assertEqual([n for n, (a, b) in enumerate(zip(lines(store), lines(table))) if a != b][:1], [3], "the line with its times")
        kept_table = model_support.Dashboard(json.loads(model_support.store_text(table)))
        d5, s5 = model_support.start(kept_table)
        self.assertEqual(s5["base_as_of"]["pulls"], store.as_of["pulls"])
        model_support.set_cell(d5, s5, "glm", "amd", "pd", "open #50", "its title names it", fetch=self.github({50: self.pull(50)}))
        later = "2026-12-02T08:00:00Z"
        d5.as_of = {**read, "pulls": later, "commits_at": later, "at": later}
        table, why, kept = model_support.table_from(kept_table, d5, s5)
        self.assertEqual((why, kept, table.as_of), ([], [], {"pulls": later, "commits": read["commits"]}))
        # By the scan's own word of where it started (scan_base), it gives the same as by the table itself.
        mine = model_support.scan_base(dash, state)
        self.assertEqual((cells(mine), model_support.checkpoint(mine.as_of)), (cells(store), model_support.checkpoint(store.as_of)))
        self.assertEqual([cells(x) if x else x for x in model_support.table_from(mine, dash, state)[:2]], [cells(dash), []])
        # A scan that did not start from the table as it is now gives none: another cell, another row, another time
        # or commit it was read at, when its commits were read. Nor one that started from a report.
        tiny = json.loads(json.dumps(self.TINY))
        as_of = tiny["as_of"]
        for moved in (self.tiny(kimi_amd_pd="open #20"), model_support.Dashboard({**tiny, "retired": ["a row that was taken out"]}),
                      model_support.Dashboard({**tiny, "as_of": {**as_of, "pulls": "2026-11-26T00:00:00Z"}}),
                      model_support.Dashboard({**tiny, "as_of": {**as_of, "commits": {**as_of["commits"], "o/fw": "d" * 40}}}),
                      model_support.Dashboard({**tiny, "as_of": {**as_of, "commits_at": "2026-11-24T00:00:00Z"}}, "the table on main")):
            table, why, kept = model_support.table_from(moved, dash, state)
            self.assertEqual((table, kept, len(why)), (None, [], 1))
            self.assertRegex(why[0], r"^%s is not the table this scan started from \(it started from the repository's table, read "
                                     r"2026-11-25 00:00 UTC\)" % moved.where)
        written_out = model_support.Dashboard({**tiny, "as_of": {**as_of, "commits_at": as_of["pulls"]}})
        self.assertEqual(model_support.table_from(written_out, dash, state)[1], [], "the commits' time written out is the same table")
        self.assertIn("it started from the previous report", model_support.table_from(store, dash, {**state, "base_from": "the previous report"})[1][0])
        # As the pull request that proposes it describes it: the cells that changed with the pull requests that moved,
        # each a link through the redirect and no bare #n, and no words from outside (a title, a reader's reason: the
        # scan's log has those); what the table keeps; and no longer than there is room for.
        link = lambda n: "[#%d](%s%d)" % (n, self.LINK, n)  # noqa: E731
        words = model_support.table_words(dash, state, [])
        self.assertEqual(words, (
            "### `knowledge/model_support.json`: the model support dashboard's table\n\nThe table as the scan gives it: 2 cells changed "
            "since the table was read (2026-11-25 00:00 UTC), and it is now as read 2026-12-01 13:39 UTC. What shows each change is in "
            "section 5 of that scan's log.\n\n"
            "| Feature | Model | Platform | Was | Now | Evidence |\n|---|---|---|---|---|---|\n"
            "| PD | Kimi-K3.1 | AMD | draft %s | open %s | %s: ready for review |\n"
            "| SP | Kimi-K3.1 | AMD | ✗; open %s | %s | %s: merged 2026-11-28 |\n" % ((link(20),) * 3 + (link(21),) * 3)))
        self.assertNotRegex(words, r"(?<![\w`/\[])#\d", "no bare #n: in a pull request of InferPilot's repository it would be that repository's")
        named_only = model_support.table_words(dash, state, [], room=len(words) - 1)
        self.assertTrue(named_only.endswith("that scan's log.\n\nChanged: PD · Kimi-K3.1 · AMD; SP · Kimi-K3.1 · AMD.\n"), named_only)
        counted = model_support.table_words(dash, state, [], room=len(named_only) - 1)
        self.assertTrue(counted.endswith("2 cells changed since the table was read (2026-11-25 00:00 UTC), and it is now as read 2026-12-01 "
                                         "13:39 UTC. What shows each change is in section 5 of that scan's log.\n"), counted)
        self.assertEqual(model_support.table_words(dash, state, [], room=len(counted) - 1), "", "where not even their number fits")
        # A branch may be named like a reference of the repository the description is posted in: it is marked, in the
        # cell and in what became of its pull request.
        d6, s6 = model_support.start(store)
        self.assertTrue(model_support.refresh_pulls(d6, s6, self.github({20: self.pull(20, "draft", base="GH-123"), 21: self.pull(21),
                                                                         14: self.pull(14, base="miles"), 13: self.pull(13, "closed")})))
        d6.as_of = dict(read)
        named_so = model_support.table_words(d6, s6, [])
        self.assertIn("| draft %s | draft %s into GH-\u200b123 | %s: now into GH-\u200b123 |\n" % ((link(20),) * 3), named_so)
        self.assertNotRegex(named_so, r"(?i)(?<![A-Za-z0-9])GH-\d")
        keeps = model_support.table_words(d3, s3, ["SP · Kimi-K3.1 · AMD"])
        self.assertIn("2 cells changed since the table was read (2026-11-25 00:00 UTC). What shows each", keeps)
        self.assertTrue(keeps.endswith("\n\nThe table keeps the time and the commits it was read at. SP · Kimi-K3.1 · AMD counted as supported "
                                       "when the scan listed its leads, so no lead was listed for it, and a reader then set it otherwise: "
                                       "the next scan lists the leads since that time, those of this scan among them.\n"), keeps)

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
        self.assertEqual((scan_log.leaks(block), scan_log.untitled(block)), ([], []))
        self.assertLess(len(block), 17000, "the template and the dispatcher give the dashboard about 15,000 characters of the issue")
        self.assertNotIn("https://github.com/", block,
                         "a plain link adds a mention to each pull request it names, upstream, in every report: the dashboard's go "
                         "through GitHub's redirect")
        cited = sum(e["kind"] not in ("refused", "na") for cell in model_support.load_store().cells.values() for e in cell)
        self.assertEqual(block.count("](https://redirect.github.com/sgl-project/"), cited,
                         "every pull request and commit the table cites, each where its cell is")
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

    def propose(self, token="t", api=None, extra=(), inferpilot=None, body=True):
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
        if token:
            env["GITHUB_TOKEN"] = token
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err, mock.patch.object(propose_knowledge, "api", side_effect=api):
            rc = propose_knowledge.main(["--run-dir", str(self.run), *(["--body", str(self.body)] if body else []),
                                         "--repo", "At1a8/inferpilot", "--inferpilot-dir", str(inferpilot or self.inferpilot),
                                         "--push-url", str(self.origin), *extra])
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

    TABLE = "knowledge/model_support.json"
    READ = "2026-12-01T13:39:27Z"  # when the scans of these tests read everything

    def table_on_main(self):
        """The model support dashboard's table on main and in the checkout: the small one of ModelSupportTest."""
        (self.inferpilot / self.TABLE).write_text(model_support.store_text(model_support.Dashboard(ModelSupportTest.TINY)), encoding="utf-8")
        git("add", "-A", cwd=self.inferpilot)
        git("commit", "-q", "-m", "the table", cwd=self.inferpilot)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=self.inferpilot)

    def scan(self, name="model_support.json", lead=False, base=""):
        """A scan's dashboard in the run directory. It started from the small table, read everything, and a reader set
        one cell with a pull request GitHub gave: PD of Kimi-K3.1 on AMD, a draft that is ready (`base`: for a branch
        of that name). `lead`: with a lead nobody decided."""
        dash, state = model_support.start(model_support.Dashboard(json.loads(json.dumps(ModelSupportTest.TINY))))
        model_support.set_cell(dash, state, "kimi", "amd", "pd", "open #20", "ready for review, with its test", fetch=lambda repo, number: {
            "number": number, "title": "[Feat] [AMD] kimi-k3: PD on MI355X", "state": "open", "base": base, "at": "2026-11-29"})
        dash.as_of = {"pulls": self.READ, "commits": {"o/fw": "c" * 40, "o/mono": "b" * 40}, "commits_at": self.READ, "at": self.READ}
        if lead:
            state["leads"] = [{"id": "L1", "kind": "opened", "ref": "#62", "as": "open #62", "title": "t", "date": "", "url": "", "cells": []}]
        model_support.write_state(str(self.run / name), dash, state)
        return str(self.run / name)

    def given(self, **cells):
        """The table that scan gives, as the file is kept: the small table with its cell, as read when the scan read."""
        want = json.loads(json.dumps(ModelSupportTest.TINY))
        want["cells"]["kimi"]["amd"]["pd"] = ["open #20"]
        want["as_of"] = {"pulls": self.READ, "commits": {"o/fw": "c" * 40, "o/mono": "b" * 40}}
        for key, cell in cells.items():
            m, p, f = key.split("_")
            want["cells"][m][p][f] = cell
        return model_support.store_text(model_support.Dashboard(want))

    def status(self):
        return subprocess.run(["git", "-C", str(self.inferpilot), "status", "--porcelain"], capture_output=True, text=True).stdout

    def test_a_scans_table_is_made_on_main_and_proposed_and_the_checkout_is_not_written(self):
        """--table, after a scan: the model support dashboard's table as the scan gives it goes into the curator's pull
        request. It is made in the throwaway worktree, on main's table: the checkout's file, which the next scan
        there starts from, is never written with a table that no human merged."""
        self.table_on_main()
        state, branch = self.scan(), "inferpilot/knowledge/%s:%s" % (self.run.name, self.TABLE)
        before = (self.inferpilot / self.TABLE).read_text(encoding="utf-8")
        # The table alone: the curator changed nothing, and wrote no description.
        calls = []
        rc, out, err = self.propose(api=self.github(calls), extra=["--table", state], body=False)
        self.assertEqual(rc, 0, err)
        got = json.loads(out)
        self.assertEqual((got["action"], got["files"], got["table"]), ("created", [self.TABLE], {
            "proposed": True, "cells": ["PD · Kimi-K3.1 · AMD"], "read": self.READ, "time_kept_for": []}))
        self.assertEqual(self.show(branch), self.given(), "the scan's cell, and the time and the commits it read at")
        self.assertEqual(((self.inferpilot / self.TABLE).read_text(encoding="utf-8"), self.status()), (before, ""), "the checkout is as it was")
        self.assertFalse((self.run / "knowledge.patch").exists(), "no patch: nothing changed under knowledge/ here")
        link = "[#20](%s20)" % ModelSupportTest.LINK
        section = ("### `knowledge/model_support.json`: the model support dashboard's table\n\nThe table as the scan gives it: 1 cell "
                   "changed since the table was read (2026-11-25 00:00 UTC), and it is now as read 2026-12-01 13:39 UTC. What shows each "
                   "change is in section 5 of that scan's log.\n\n| Feature | Model | Platform | Was | Now | Evidence |\n"
                   "|---|---|---|---|---|---|\n| PD | Kimi-K3.1 | AMD | draft %s | open %s | %s |\n" % (link, link, link))
        self.assertEqual(calls[-1][2]["body"], section + "\n%s\n" % propose_knowledge.MARKER,
                         "the cell with its pull request, and no words from outside: neither its title nor the reader's reason")
        # With a change of the curator's own: one pull request, its description then the table's section.
        (self.inferpilot / "knowledge" / "dispatch.md").write_text("dcp 8: a row\n")
        calls = []
        rc, out, err = self.propose(api=self.github(calls), extra=["--table", state])
        self.assertEqual((rc, json.loads(out)["files"] if rc == 0 else err), (0, ["knowledge/dispatch.md", self.TABLE]))
        self.assertEqual(calls[-1][2]["body"], "KI-001: GLM-5.3 with --dcp-size 8 on MI300X, from issue #41299.\n\n%s\n%s\n" % (
            section, propose_knowledge.MARKER))
        self.assertEqual((self.show(branch), self.show(branch.replace(self.TABLE, "knowledge/dispatch.md"))), (self.given(), "dcp 8: a row\n"))
        self.assertEqual(((self.inferpilot / self.TABLE).read_text(encoding="utf-8"), self.status()), (before, ""),
                         "the curator's own change is on the branch, as ever; the table was never in the checkout")
        # A description has a length: the section gives the cells by name where the rows have no room, and where the
        # curator's words leave it none, no table is proposed.
        calls = []
        with mock.patch.object(model_support, "BLOCK_MAX", 400):
            rc, out, err = self.propose(api=self.github(calls), extra=["--table", state], body=False)
        self.assertEqual(rc, 0, err)
        self.assertTrue(calls[-1][2]["body"].endswith("that scan's log.\n\nChanged: PD · Kimi-K3.1 · AMD.\n\n%s\n" % propose_knowledge.MARKER))
        (self.inferpilot / "knowledge" / "dispatch.md").write_text("dcp 8: a row\n")
        self.body.write_text("KI-001, at length. " * 3437)  # 65,303 characters: with the mark, under 200 are left
        rc, out, err = self.propose(api=self.github([]), extra=["--table", state])
        got = json.loads(out)
        self.assertEqual((rc, got["files"], got["table"]), (0, ["knowledge/dispatch.md"], {
            "proposed": False, "why": ["the description leaves no room for the table's section"]}), err)
        # A description is needed for changes under knowledge/, as ever; not for the table alone.
        (self.inferpilot / "knowledge" / "dispatch.md").write_text("dcp 8: a row\n")
        rc, out, err = self.propose(api=self.github([]), extra=["--table", state], body=False)
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("--body is needed: the description of the changes under knowledge/ (knowledge/dispatch.md)", err)

    def test_a_scan_gives_no_table_where_it_did_not_read_everything_or_main_has_another_table(self):
        self.table_on_main()
        state, branch = self.scan(), "inferpilot/knowledge/%s:%s" % (self.run.name, self.TABLE)
        # A lead nobody decided: no table, and with nothing else to propose, no pull request and no request at all.
        calls = []
        rc, out, err = self.propose(api=self.github(calls), extra=["--table", self.scan("undecided.json", lead=True)], body=False)
        self.assertEqual((rc, json.loads(out), [c[0] for c in calls], self.show(branch)), (0, {
            "action": "none", "reason": "no changes under knowledge/", "table": {"proposed": False, "why": ["1 lead is undecided: L1"]}},
            ["GET"], ""), err)  # (the one request: whether this run has a pull request open, which it has not)
        # A cell that names something internal, here the branch a pull request goes into: the table's new lines and
        # its section are held to what a change under knowledge/ is held to, and no table is proposed.
        rc, out, err = self.propose(api=self.github(calls), extra=["--table", self.scan("internal.json", base="build." + "internal")], body=False)
        got = json.loads(out)
        self.assertEqual((rc, got["action"], got["table"]["proposed"], {c[0] for c in calls}, self.show(branch)), (0, "none", False, {"GET"}, ""), err)
        self.assertRegex(got["table"]["why"][0], r"^the table, or its section of the description, names something local or internal: ")
        with mock.patch.object(model_support, "BLOCK_MAX", 400):  # the section names the cells alone: the table's new line has the branch
            rc, out, err = self.propose(api=self.github(calls), extra=["--table", str(self.run / "internal.json")], body=False)
        self.assertEqual((rc, json.loads(out)["table"]["proposed"], {c[0] for c in calls}, self.show(branch)), (0, False, {"GET"}, ""), err)
        # A dashboard that is not there: the same, and the curator's own change is proposed all the same.
        (self.inferpilot / "knowledge" / "dispatch.md").write_text("dcp 8: a row\n")
        rc, out, err = self.propose(api=self.github([]), extra=["--table", str(self.run / "nothing.json")])
        got = json.loads(out)
        self.assertEqual((rc, got["files"], got["table"]["proposed"]), (0, ["knowledge/dispatch.md"], False), err)
        self.assertIn("nothing.json cannot be read", got["table"]["why"][0])
        # The checkout's own edit of the table, by hand: it is proposed as it is, like any change under knowledge/,
        # and the scan gives no table over it.
        by_hand = self.given(kimi_nvidia_pd=["#10", "#15"])
        (self.inferpilot / self.TABLE).write_text(by_hand, encoding="utf-8")
        calls = []
        rc, out, err = self.propose(api=self.github(calls), extra=["--table", state])
        got = json.loads(out)
        self.assertEqual((rc, got["files"], got["table"]), (0, [self.TABLE], {
            "proposed": False, "why": ["the change under knowledge/ edits the table itself, and is proposed as it is"]}), err)
        self.assertEqual(self.show(branch), by_hand)
        self.assertNotIn("the model support dashboard's table", calls[-1][2]["body"])
        # Whether the scan started from the table main has is asked of main, not of this checkout: one that has
        # another table in its own commit (an older checkout, say) proposes the scan's table all the same.
        (self.inferpilot / self.TABLE).write_text(self.given(kimi_nvidia_sp=["#11", "#16"]), encoding="utf-8")
        git("commit", "-q", "-am", "this checkout's table, which main does not have", cwd=self.inferpilot)
        rc, out, err = self.propose(api=self.github([]), extra=["--table", state], body=False)
        self.assertEqual((rc, json.loads(out)["table"]["proposed"] if rc == 0 else err, self.show(branch), self.status()), (0, True, self.given(), ""))
        # Main's table moves meanwhile: another scan's table is merged. This scan started from the one before:
        # main's table takes nothing of it, whatever lines the two changed.
        other = self.origin.parent / "other"
        git("clone", "-q", "-b", "main", str(self.origin), str(other))
        moved = self.given(kimi_amd_pd=["draft #20"], glm_amd_sp=["✗", "open #33"])
        (other / self.TABLE).write_text(moved, encoding="utf-8")
        git("commit", "-q", "-am", "the table, as another scan gave it", cwd=other)
        git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=other)
        calls = []
        rc, out, err = self.propose(api=self.github(calls), extra=["--table", state], body=False)
        got = json.loads(out)
        self.assertEqual((rc, got["action"], got["table"]["proposed"], {c[0] for c in calls}, self.status()), (0, "none", False, {"GET"}, ""), err)
        self.assertRegex(got["table"]["why"][0], r"^the table on main is not the table this scan started from \(it started from the "
                                                 r"repository's table, read 2026-11-25 00:00 UTC\)")
        self.assertEqual(self.show(branch), self.given(), "nothing was pushed: the branch is as the proposal before left it")
        # With a change of the curator's own, that is proposed, on main's table as it is.
        (self.inferpilot / "knowledge" / "dispatch.md").write_text("dcp 8: a row\n")
        calls = []
        rc, out, err = self.propose(api=self.github(calls), extra=["--table", state])
        got = json.loads(out)
        self.assertEqual((rc, got["files"], got["table"]["proposed"], self.show(branch)), (0, ["knowledge/dispatch.md"], False, moved), err)
        self.assertNotIn("the model support dashboard's table", calls[-1][2]["body"])

    def test_a_table_is_proposed_by_the_run_that_scanned_and_a_retry_leaves_its_pull_request(self):
        self.table_on_main()
        state, branch = self.scan(), "inferpilot/knowledge/%s:" % self.run.name
        # Without a token nothing is proposed and nothing is written for the table: the next scan gives its own.
        rc, out, err = self.propose(token="", extra=["--table", state], body=False)
        self.assertEqual((rc, json.loads(out), err), (0, {"action": "none", "reason": "no changes under knowledge/", "table": {
            "proposed": False, "why": ["GITHUB_TOKEN is not set: no pull request can be opened, and the next scan gives its table again"]}}, ""))
        self.assertEqual((self.status(), sorted(f.name for f in self.run.iterdir())), ("", ["knowledge_pr.md", "model_support.json"]))
        # The curator's own change is kept for later as ever, by the command that proposes its patch.
        (self.inferpilot / "knowledge" / "dispatch.md").write_text("dcp 8: a row\n")
        rc, out, err = self.propose(token="", extra=["--table", state])
        saved = self.run / "knowledge.patch"
        self.assertEqual(rc, 2)
        self.assertTrue(err.endswith("--run-dir %s --body %s --patch %s\n" % (self.run, self.body, saved)), err)
        self.assertNotIn("model_support.json", saved.read_text(), "the patch is of the checkout's change: the table is not in it")
        # A dry run says what the scan gives, token or not.
        rc, out, err = self.propose(token="", extra=["--table", state, "--dry-run"])
        self.assertEqual((rc, json.loads(out)["table"], json.loads(out)["files"]), (0, {
            "proposed": True, "cells": ["PD · Kimi-K3.1 · AMD"], "read": self.READ, "time_kept_for": []}, ["knowledge/dispatch.md"]), err)
        # With a token: one pull request, the change and the table. The change is then put back in the checkout.
        calls = []
        rc, out, err = self.propose(api=self.github(calls), extra=["--table", state])
        self.assertEqual((rc, json.loads(out)["files"] if rc == 0 else err, self.status()), (0, ["knowledge/dispatch.md", self.TABLE], ""))
        # An attempt of the same run after that one (the curator's call is tried again when its answer fails) finds
        # nothing changed under knowledge/, and the run's pull request open: it leaves that as it is and answers for
        # it, with what it has. A table pushed alone over its branch would take the curator's change out of it, and
        # an answer of `none` would lose the pull request for the run's result.
        def opened(*files):
            def api(method, path, token="", data=None):
                calls.append(method)
                if "/pulls/12/files" in path:  # a hundred at a time, as GitHub gives them
                    page = int(re.search(r"[?&]page=(\d+)", path).group(1))
                    return [{"filename": f} for f in files[(page - 1) * 100:page * 100]]
                return [{"number": 12, "html_url": "https://github.com/At1a8/inferpilot/pull/12"}] if method == "GET" else {}
            return api

        calls = []
        rc, out, err = self.propose(api=opened("knowledge/dispatch.md", self.TABLE), extra=["--table", state], body=False)
        self.assertEqual((rc, json.loads(out), calls), (0, {
            "action": "kept", "url": "https://github.com/At1a8/inferpilot/pull/12", "number": 12, "branch": branch[:-1],
            "files": ["knowledge/dispatch.md", self.TABLE], "table": {"proposed": True}}, ["GET", "GET"]), err)
        self.assertEqual((self.show(branch + "knowledge/dispatch.md"), self.show(branch + self.TABLE)), ("dcp 8: a row\n", self.given()),
                         "the branch still has both")
        # (Of the table it says that the pull request has it, and not what the scan gives: the table there was not
        # read again, and may be an edit by hand. And it reads every page of the files: the table may be the 101st.)
        many = ["knowledge/kernels/k%03d.md" % n for n in range(100)] + [self.TABLE]
        rc, out, err = self.propose(api=opened(*many), extra=["--table", state], body=False)
        self.assertEqual((rc, len(json.loads(out)["files"]), json.loads(out)["table"]), (0, 101, {"proposed": True}), err)
        # One that was opened without the table says so: for a scan that gives none, with why; for one that gives
        # one (main had another table then), that the pull request is left without it.
        rc, out, err = self.propose(api=opened("knowledge/dispatch.md"), extra=["--table", self.scan("undecided.json", lead=True)], body=False)
        self.assertEqual((rc, json.loads(out)["action"], json.loads(out)["files"], json.loads(out)["table"]),
                         (0, "kept", ["knowledge/dispatch.md"], {"proposed": False, "why": ["1 lead is undecided: L1"]}), err)
        rc, out, err = self.propose(api=opened("knowledge/dispatch.md"), extra=["--table", state], body=False)
        self.assertEqual(json.loads(out)["table"], {"proposed": False, "why": [
            "this run's pull request is open without the table, and is left as it is"]}, err)

    def test_the_tables_section_has_room_whatever_known_issues_are_renumbered(self):
        """The description is posted after the branch is pushed, and GitHub takes 65,536 characters: the room the
        table's section is given counts the most a note on renumbered known issues can come to."""
        new = ["KI-%03d" % n for n in range(1, 41)]
        diff = "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n@@ -1,0 +1,%d @@\n%s\n" % (
            (propose_knowledge.KNOWN,) * 4 + (len(new), "\n".join("+## %s — an issue" % ki for ki in new)))
        body = "It adds %s.\n" % ", ".join(new * 30)  # each named often: its number in these words is renumbered too
        mapping = {ki: "KI-%d" % (1000 + n) for n, ki in enumerate(new)}  # each to a number that is longer, as far as numbers go
        grown = len(propose_knowledge.with_renumbering(body, mapping)) - len(body)
        self.assertTrue(2000 < grown <= propose_knowledge.note_room(diff, body), (grown, propose_knowledge.note_room(diff, body)))
        self.assertGreater(grown, propose_knowledge.note_room(diff, ""), "the numbers in the description's own words count")
        self.assertEqual(propose_knowledge.note_room("", body), 0, "no new known issue, no note")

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
                mock.patch.object(scan_log, "LOCAL", scan_log.local_paths(("fastvault",))):
            self.assertEqual(self.propose(token="")[0], 3, "the description names a path of the machine")
        self.assertIn('\nmounts ["fastvault"]\n', "\n" + saved.read_text(), "the clean change is kept, with what is local there")
        # the machine it is proposed from does not
        self.assertEqual(scan_log.leaks(self.body.read_text()), [], "the test meant a path that is not local here")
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
            return {"id": hash(name) % 1000, "name": name, "conclusion": conclusion, "html_url": "https://github.com/j",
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
