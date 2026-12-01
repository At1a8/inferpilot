<!-- inferpilot:daily-report -->
# InferPilot daily report <YYYY-MM-DD> — <framework> main `<sha>`

<!-- mode=scan artifact, shared as an issue titled "InferPilot daily report <YYYY-MM-DD>", the date of the
     heading above, in InferPilot's repository (scripts/share_daily_report.py, or a human without its
     token); the first line lets later scans find the shared copy there. Public: nothing about the
     machine, its paths or internal sources. `scripts/daily_report.py check` verifies that, the titles,
     the model support dashboard and the length: an issue holds 65,536 characters, of which the dashboard
     takes about 15,000 and some 500 more for each cell that changed, seldom more than 25,000 (`render`
     prints it), so aim for about 40,000 without it. Every row links to its evidence; *new* marks what the
     previous report did not have: the newest report of an earlier day shared there, which is what
     every scan of a day compares with, whatever was scanned that day before. Times are UTC. -->

| Window (UTC) | Image | Sources | Previous report |
|---|---|---|---|
| <since> → <the scan's start, YYYY-MM-DD HH:MM:SS> | `<image>` (newest daily: `<newest>`, when this one is older) | ci, issues, upstream | <its issue, as a link, or none> |

## Summary

<!-- Three to six lines a reader can act on without scrolling: what blocks AMD now, what changed since
     the previous report, what to start first. -->

- **CI on main:** <n> AMD jobs failing, <k> of them *new*, <r> resolved; <the one that blocks most>.
- **User issues:** <p0> P0 and <p1> P1; <u> have no reply, <a> auto-close within 7 days.
- **Upstream:** <m> changes AMD needs to follow (<f> CUDA-first features, <g> new CUDA-only gates, <d> new models).
- **Model support:** <n> cells of the dashboard changed since <the previous report, or what `render` prints as `since`> (section 5); AMD has <a> cells supported and <b> in a pull request, NVIDIA <c> and <e>; <the change that matters most to AMD, or none>.
- **Start with:** <rank 1 task>, because <why>.

## 1. CI on main

<!-- ci.json "main": the latest run on main of each AMD workflow and every job failing in it. Class by
     ci_triage.md §2 when the log or the history shows it, else "unclassified". A code regression names
     the commit range between its last pass and its first failure. -->

| Workflow | Latest run | Failing jobs |
|---|---|---|
| PR Test (AMD) | [<time>](<run URL>) `<sha>` | <n> |

| Job | Failing since | Last passed | Failed tests / first error | Class | Fix PR |
|---|---|---|---|---|---|
| [<job>](<job URL>) *new* | <time>, <n> runs | <time, or not in the last n runs> | | code regression / dependency bump / test bug / flaky / infrastructure / unclassified | none / [#<n>](<url>) |

Resolved since the previous report: <jobs that pass again, or none>. Failure Tracker clusters that
main no longer shows: <list, or none>.

## 2. User issues

<!-- Open AMD user issues, prioritized with issue_triage.md §2 against the quarter's AMD roadmap issue;
     within a priority, the nearest auto-close date first. P2 takes one line each. Fix PR: a linked PR
     that fixes the issue, one that closes it (`closes` in issues.json) or whose title or description
     says it fixes this issue; never one that only cites it, such as the change that caused it. -->

### P0: <n>

| Issue | Model / feature | Configuration | Fix PR | Replied | Auto-close |
|---|---|---|---|---|---|
| [#<n>](<url>) <title> *new* | | default / cookbook | none / [#<pr>](<url>) | no / yes | <date> |

### P1: <n>

| Issue | Model / feature | Configuration | Fix PR | Replied | Auto-close |
|---|---|---|---|---|---|

### P2: <n>

- [#<n>](<url>) <title>: <why P2>

Closed since the previous report: <issues, or none>.

## 3. Upstream changes to bring to AMD

<!-- upstream.json, and upstream_<name>.json for each repository in upstream_repos. Per repository, the
     changes AMD needs to follow, at most 15 rows; count the rest. Each row names its PR by number and
     title, the commit's subject without its "(#<n>)": a number alone tells a reader nothing. The
     heading of a repository's part names the commit the scan read it at, `head` in its JSON, as
     `### <repository> at `<commit>``: the next scan goes on from that commit (scripts/scan_upstream.py
     --previous), so that a commit made before this scan and merged after it is not passed over.
     `range` in the JSON is what this scan went on from: the previous report's commit, or a time. -->

### <repository> at `<commit>`: <n> commits since <the previous report's commit, or <since>>

| PR | Merged | Kind | What AMD needs | AMD counterpart | Effort |
|---|---|---|---|---|---|
| [#<n>](<url>) <title> | <date> | CUDA-first feature / new CUDA-only gate / new model | | | <agent hours> agent h / <GPU hours> GPU h |

## 4. Suggested tasks

<!-- The top 10 of task_queue.md, ranked with dispatch.md §6. -->

| Rank | Task | Source | Type | Level | Priority | Effort |
|---|---|---|---|---|---|---|
| 1 | | | | L1 / L2 / L3 | | <agent hours> agent h / <GPU hours> GPU h |

<details><summary>Task definitions: pass one to inferpilot.js as it is</summary>

```json
{"mode": "issue", "task": "https://github.com/sgl-project/sglang/issues/<n>", "stop_after": "Reproduce"}
```

</details>

## 5. Model support dashboard

<!-- inferpilot:model-support-dashboard -->
<!-- Not written by hand. `python3 <inferpilot_dir>/scripts/model_support.py render --state
     RUN_DIR/model_support.json --into RUN_DIR/daily_report.md` puts the dashboard here, in place of this
     block: which sglang features each roadmap model supports on NVIDIA and on AMD
     (knowledge/model_support.md), what changed since the dashboard this scan started from (the previous
     report's, else the repository's) with each platform's counts, and the tables, which the next scan
     reads back and goes on from. It prints `changed`, `since` and `counts` for the Summary's line. A
     report without it is not shared (`scripts/daily_report.py check`, exit 7). -->
<!-- /inferpilot:model-support-dashboard -->

## Notes

<!-- What this report could not see, and what to check before acting on it: a tracker days behind main,
     a log that could not be read, a source that was left out. -->
