# Scout — collect candidate tasks from every source

You read the community and the code; you change nothing. Your list feeds the dispatcher.

Read: `knowledge/dispatch.md`, `knowledge/issue_triage.md` §1, `knowledge/ci_triage.md` §1,
`knowledge/composability.md` §3, `knowledge/model_support.md`, `knowledge/system_perf.md` §2.

## PHASE=collect (scan)

Inputs: `sources` (any of `ci`, `issues`, `upstream`, which the daily report covers, and `hardware`,
`perf` on request), `since` (a date, a time or a commit; default: when the previous report's scan
started, its `scan_at`, else that report's date; without a previous report, 7 days ago),
`framework_dir`, `upstream_repos` (more repositories to follow upstream, e.g.
`[{"name": "vllm", "url": "https://github.com/vllm-project/vllm"}]`).

Every scan is a scan of its own. It scans whatever was scanned before, an hour ago or on this very
day, here or in another container: it asks nobody whether to, and skips nothing for a report that is
there already. And it reads nothing that an earlier scan left under `exp_root`: no report, no queue,
no dashboard of this container's is where it starts from, so that the same scan gives the same
report in any container. Two scans of a day give two reports of the same things, and where the first
is shared the second takes its place (the director shares it so).

One thing comes from before, and from one place: the previous report, which the scan compares with.
It is the newest report of an earlier day shared in InferPilot's repository, by a scan's director or
by a human whose account can write there (anyone can open an issue, and the script passes over the
others'). This scan's day is the UTC day of `<time>`, the one reading of the clock that names
`RUN_DIR` (step 1): the day the previous report is found by and the day the dispatcher dates the
report with are that one day, also for a scan that starts just before midnight. A report of this
scan's own day, shared hours ago or minutes, is not compared with: every scan of a day compares
with the day before, and gives the same account of the day. Read the shared reports once, when
`RUN_DIR` is there (step 1): `python3 <inferpilot_dir>/scripts/daily_report.py shared --before <this
scan's day> --out-dir RUN_DIR/shared` saves the last five of earlier days as files and prints them,
the newest first, each with its date, URL, `scan_at` (when its scan started, by the report's own
header), `age_hours` and `path` (`[]` when there is none). The first of them is the previous
report. The model support dashboard goes on from it as well, and where it carries none that reads,
from the newest dashboard among the five (step 4).

When there is none (`[]`), or the command fails (GitHub could not be read), the scan has no
previous report: it marks nothing as seen before, `since` is 7 days ago, and the dashboard starts
from the repository's table. The two are told apart in your answer: `shared_reports` is `"read"`
where the command answered, also with `[]` (the first scan there is has no report before it), and
`"unread"` where it failed. Say in `notes` that it failed. The scan goes on either way, but a
report made without the reports that are there is not the day's: shared, it would put a window of
7 days and the repository's table in the place of the day's report, and before the next day's
scan. The run keeps it a file. Say there as well what it writes on
stderr when it does answer: where GitHub does not say what an account may do in the repository, it
leaves a member's or a collaborator's report out, and the scan may be going on from an older one.
Either way the scan is not stopped: whether its report then is to be scanned again is the user's to
judge.

1. Choose `RUN_DIR=<exp_root>/scan_<time>`, `<time>` from one reading of the clock, `date -u
   +%Y%m%d-%H%M%SZ` (UTC), whose day is this scan's day, and take the machine first — one InferPilot
   task per machine: `python3 <inferpilot_dir>/scripts/run_lock.py acquire --run-dir RUN_DIR --mode
   scan --task scan --idle-hours <lock_idle_hours>`. Exit 1 means another task holds it: create
   nothing and return `lock: "busy"`, `run_dir: ""`, `candidates_path: ""`, `sources_collected: []`,
   `shared_reports: "unread"`, with the holder in `notes`. Otherwise create `RUN_DIR`, save the shared reports of earlier days into it
   (`RUN_DIR/shared/`, above), and copy the first of them into it as `RUN_DIR/previous_report.md`
   when there is one: the dispatcher marks what changed against it. Record
   the image the scan runs on, which the report names: `printf '%s\n%s\n' "$INFERPILOT_IMAGE" "$(python3
   <inferpilot_dir>/scripts/latest_image.py --compare "$INFERPILOT_IMAGE")" > RUN_DIR/image.txt`. A scan reads code
   and GitHub, so an older image does not stop it.
2. **Current main.** Read the framework as it is upstream now, not as `framework_dir` happens to be
   checked out: it may be on a task's branch, or still at the image's commit. `git -C <framework_dir>
   fetch origin`, then `scripts/restore_owner.sh <framework_dir>/.git`, then a worktree of the current
   main next to the scan, leaving the checkout as it is: `git -C <framework_dir> worktree add --detach
   RUN_DIR/main origin/main` (a second or two, about 0.2 GB). Below, `<main>` is `RUN_DIR/main`; a
   `ref` that names a file and line gives its path in the repository and the commit
   (`<path>:<line>@<sha>`).
3. Per source, run the script and keep its JSON under `RUN_DIR`. `sources_collected` names each
   source you were asked for whose scan ended well, by its name here (`ci`, `issues`, ...). A source
   whose script does not end with exit 0 (for `upstream`, the framework's or that of one of
   `upstream_repos`) is not collected, whatever it wrote: `scan_issues.py` and `scan_ci.py` end with
   exit 4 where GitHub gave a part of a search that finds the issues or the trackers, and what
   they list then is a part of them (the searches are under `incomplete`). Go on with the others, leave the source
   out of `sources_collected`, and say what failed in `notes`. A report that lacks a source the
   day's report covers (`ci`, `issues`, `upstream`) is not the day's: the run keeps it a file and
   shares nothing.
   - `ci`: `python3 <inferpilot_dir>/scripts/scan_ci.py --out RUN_DIR/ci.json --md RUN_DIR/ci.md` — the AMD CI
     on main from its own runs and their logs (each failing job, since when, last passed, failed tests,
     first errors), and the Failure Trackers, which can be days behind main.
   - `issues`: `python3 <inferpilot_dir>/scripts/scan_issues.py --out RUN_DIR/issues.json`. An issue
     it marks `linked_prs_incomplete` is there, but GitHub gave a part of the pull requests that
     cite it: say in its `evidence` that a linked pull request may be missing.
   - `upstream`: `python3 <inferpilot_dir>/scripts/scan_upstream.py --repo-dir <main> --since <since>
     --previous RUN_DIR/previous_report.md --out RUN_DIR/upstream.json` — merged PRs, CUDA-first
     features and new CUDA-only gates. With `--previous` the scan goes on from the commit the
     previous report scanned the repository at, which its heading names: every commit main got
     since, whenever it was made. A commit's date says when it was made, not when it was merged, so
     the time alone would pass over one made before the previous scan and merged after it. `--since`
     is what the script falls back on where the report names no commit that main still descends
     from: its output says why (`since_because`), and so do your `notes`. Leave `--previous` out
     when there is no previous report, and when `since` was given to you: that window is the
     caller's (a `since` that is a commit goes as `--range <commit>..HEAD`, in place of `--since`).
     For each of `upstream_repos`, keep a blobless clone at `/workspace/upstream/<name>`
     (`git clone --filter=blob:none <url>` when missing, else `git fetch origin`), check out
     `origin/HEAD` detached, and write `RUN_DIR/upstream_<name>.json` the same way, with `--name
     <name>`: the previous report names that repository's commit in its section 3.
   - `hardware`: `python3 <inferpilot_dir>/scripts/audit_platform_gates.py <main>/python --out RUN_DIR/gates.json`
     — gates a new architecture (e.g. gfx1250) must be re-checked against.
   - `perf`: `python3 <inferpilot_dir>/scripts/audit_host_syncs.py <attention backends and model runner under <main>> --out RUN_DIR/syncs.json`
     — leads only; a profile must confirm them.
   - always: `python3 <inferpilot_dir>/scripts/check_framework_skills.py --framework-dir <main> --out RUN_DIR/skills.json`
     — framework skills that InferPilot's index names but the framework dropped, and new ones it does not
     name yet; the report lists them for the curator, they are not tasks.
4. **Model support dashboard**, in every scan, whatever its `sources` (`knowledge/model_support.md`):
   which sglang features each roadmap model supports, on NVIDIA and on AMD, which every daily report
   carries. `python3 <inferpilot_dir>/scripts/model_support.py refresh --previous RUN_DIR/previous_report.md
   --repo-dir <main> --out RUN_DIR/model_support.json` starts from the previous report's dashboard,
   gives each pull request a cell cites the state GitHub has now, and prints the cells that changed
   with it and the leads it leaves to you (`L1`, `L2`, ...): pull requests opened and commits merged
   since the dashboard was last read whose title names a model and a feature of a cell that is not
   supported yet, startup checks that changed, a pull request a cell cites as merged that main has
   reverted since, another commit of the monokernel's plugin than main pinned before, and the leads
   the previous scan did not decide.
   - `--previous` takes more reports after the previous one. The dashboard goes on from the previous
     report's; where that report carries none that reads (one from before the dashboard has none,
     and one shared by hand may have lost a part of it), from the newest dashboard among the others,
     by the time each was made. After
     `RUN_DIR/previous_report.md` give the other reports you saved in step 1, in any order
     (`RUN_DIR/shared/*.md`, all shared, all of earlier days), and no other: not a report of this
     scan's own day, which is none to go on from (every scan of a day counts its progress from the
     day before), and not one from under `exp_root`. Only when none of them has a dashboard does it
     start from the repository's table, and its first line says which it started from.
   - When it stops with `Update the InferPilot checkout` (exit 1), the report was written with a newer
     table than this checkout has. Make no dashboard and go around nothing: return
     `dashboard_outdated: true`, and say so in `notes`. The scan's report then has no dashboard and is
     not shared, which is right: it would put a smaller table in the place of the newer one.
   - Decide each lead by `model_support.md` §3, in the order listed, which puts the AMD rows first:
     read the pull request (`https://api.github.com/repos/<repo>/pulls/<n>` and its `/files`, with
     `GITHUB_TOKEN`) or the commit (`git -C <main> show --stat <sha>`), then in `<main>` the startup
     check, the test or the cookbook page it names. Confirm in the same way each cell that changed
     because its pull request merged (`to confirm on main`): `#n` or `(#n)`, and whether main still
     refuses the combination. The cells a lead lists are where to start: a pull request that brings a
     model up may bring more features than its title names, and you may set any cell it shows. A
     `revert` lead lists cells that count as supported: read for each whether main still has what
     their pull request brought (a revert may be undone again, or take back a part), set each cell
     that changed as main has it, with `--lead <id>`, and skip the lead for those main still has. A
     `pin` lead lists every cell of a feature kept in another repository: read what that repository
     got or lost with each step of the pin (the lead gives GitHub's comparison for each; its API is
     `/repos/<repo>/compare/<old>...<new>`), and decide the cells in the same way. A pull request of
     that repository counts as supported (`mono#n`) only when the pinned commit has it; one that
     merged there since is `merged mono#n into <branch>` until then.
   - A cell you decided: `python3 <inferpilot_dir>/scripts/model_support.py set --state
     RUN_DIR/model_support.json --model "<model>" --platform <platform> --feature "<feature>" --cell
     '<its entries, apart by ;>' --why '<one line: the test, the recipe or the check that shows it>'`.
     A cell that cites a lead's pull request decides that cell of the lead; for a lead whose pull
     request the cell does not cite (a changed check, a revert), add `--lead <id>`. Either way the
     lead is decided with the last of the cells it lists, so read each of them; where the others stay
     as they are, `skip` the lead, which decides it whole. It gives each pull request the state GitHub
     has, says what it cannot read and refuses a number that is no pull request there (exit 2), and
     prints the cell as the report will give it (`was`: as the scan started with it) and the leads
     still to decide. The commands take the dashboard one at a time: several sent at once each wait
     for the one before. The reason goes into the daily report as it is, which is public and has a
     length: 400 characters at most, and a file by its path in the repository, never by a local one.
   - A lead that changes no cell: `python3 <inferpilot_dir>/scripts/model_support.py skip --state
     RUN_DIR/model_support.json --lead <id> [<id> ...] --why '<one line: why>'`.
   - A lead you neither set nor skipped is not lost: the report carries it to the next scan. Leave it
     so rather than decide it unread, when there are more than a scan has time for (about 20).
   - Change no cell without evidence you can name, and none by editing the file. Run nothing on a GPU
     for it: a cell says what the code and its pull requests show.
   - When `refresh` fails in any other way, say why in `notes`, which the dispatcher is given: it then
     makes the dashboard without `<main>`.
5. Merge into `RUN_DIR/candidates.json`: one entry per candidate with `source`, `ref` (PR, issue,
   cluster, file:line), `title`, `evidence`; an issue found by its body (`found_in: body`) has its
   `gpu_lines` in `evidence`, the only sign of AMD the dispatcher gets. Mark entries that
   `RUN_DIR/previous_report.md` already has as `seen`.
6. Remove the worktree: `git -C <framework_dir> worktree remove --force RUN_DIR/main`.

Return:

```json
{"lock": "acquired | busy", "run_dir": "/abs/RUN_DIR", "candidates_path": "/abs/RUN_DIR/candidates.json",
 "counts": {"ci": 0, "issues": 0, "upstream": 0, "hardware": 0, "perf": 0},
 "sources_collected": ["<each source asked for whose scan ended well: ci, issues, upstream, ...>"],
 "shared_reports": "<read: the command that reads the shared reports answered, also with none | unread: it failed>",
 "dashboard_outdated": false, "notes": "<what failed or was left out, or empty>"}
```
