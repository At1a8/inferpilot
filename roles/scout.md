# Scout — collect candidate tasks from every source

You read the community and the code; you change nothing. Your list feeds the dispatcher.

Read: `knowledge/dispatch.md`, `knowledge/issue_triage.md` §1, `knowledge/ci_triage.md` §1,
`knowledge/composability.md` §3, `knowledge/model_support.md`, `knowledge/system_perf.md` §2.

## PHASE=collect (scan)

Inputs: `sources` (any of `ci`, `issues`, `upstream`, which the daily report covers, and `hardware`,
`perf` on request), `since` (date or commit; default: the previous report's date, else 7 days),
`framework_dir`, `upstream_repos` (more repositories to follow upstream, e.g.
`[{"name": "vllm", "url": "https://github.com/vllm-project/vllm"}]`), `rescan`.

The previous report is the newer of two: the newest scan under `exp_root` (its `daily_report.md`, or
`task_queue.md` for a scan from before daily reports; its directory name is its UTC start), and the
newest report shared in InferPilot's repository, by a scan's director or by a human whose account can
write there (anyone can open an issue, and the script passes over the others'), which every
container sees. Read the shared ones first, once: `python3 <inferpilot_dir>/scripts/daily_report.py
shared --out-dir "$(mktemp -d)"` saves the last five as files and prints them, the newest first, each
with its date, URL, `age_hours` and `path` (`[]` when there is none). Take the one whose scan started
later: a local one's start is its directory name, a shared one's is the end of the window in its
header (`→ <YYYY-MM-DD HH:MM>`, UTC). Take the scan under `exp_root` when the two started at the same time, or when the
shared report's header does not say. Another container may have scanned since this one last did, on
the same day too: the model support dashboard goes on from the previous report, and from an older one
it would lose the cells and the leads the newer one decided.

When that command fails, scan nothing: without the shared reports the scan would go on from an older
report, or from the table as it started, and its own report would take the newer one's place. Exit
6: it cannot tell whose issues are reports, and so not which report is the last (GitHub says what an
account may do in an organization's repository only to a `GITHUB_TOKEN` that can write there). Any
other failure: GitHub could not be read. Create nothing and return `lock: "blocked"`, `run_dir: ""`,
`candidates_path: ""`, with what the script said in `notes`. (Whenever you create no run directory,
remove the directory the reports were saved in.)

0. **One report a day.** Unless `rescan` is true: when the newest scan under `exp_root` started less
   than 24 hours ago (its directory name is its UTC start), or the newest shared report is younger
   than 24 hours (`age_hours`), create nothing and return `lock: "skipped"`, `run_dir: ""`,
   `candidates_path: ""` and `recent` with its time (UTC), URL and run directory. The run then asks
   the user whether to scan again.
1. Choose `RUN_DIR=<exp_root>/scan_<time>`, `<time>` from `date -u +%Y%m%d-%H%M%SZ` (UTC), and take the
   machine first — one InferPilot task per machine: `python3 <inferpilot_dir>/scripts/run_lock.py acquire
   --run-dir RUN_DIR --mode scan --task scan --idle-hours <lock_idle_hours>`. Exit 1 means another
   task holds it: create nothing and return `lock: "busy"`, `run_dir: ""`, `candidates_path: ""`, with
   the holder in `notes`. Otherwise create `RUN_DIR`, move the shared reports you saved into it as
   `RUN_DIR/shared/`, and copy the previous report into it as `RUN_DIR/previous_report.md` when there
   is one: the dispatcher marks what changed against it. Record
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
3. Per source, run the script and keep its JSON under `RUN_DIR`:
   - `ci`: `python3 <inferpilot_dir>/scripts/scan_ci.py --out RUN_DIR/ci.json --md RUN_DIR/ci.md` — the AMD CI
     on main from its own runs and their logs (each failing job, since when, last passed, failed tests,
     first errors), and the Failure Trackers, which can be days behind main.
   - `issues`: `python3 <inferpilot_dir>/scripts/scan_issues.py --out RUN_DIR/issues.json`.
   - `upstream`: `python3 <inferpilot_dir>/scripts/scan_upstream.py --repo-dir <main> --since <since> --out RUN_DIR/upstream.json`
     — merged PRs, CUDA-first features and new CUDA-only gates. For each of `upstream_repos`, keep a
     blobless clone at `/workspace/upstream/<name>` (`git clone --filter=blob:none <url>` when missing,
     else `git fetch origin`), check out `origin/HEAD` detached, and write `RUN_DIR/upstream_<name>.json`
     the same way.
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
   - `--previous` takes more reports after the previous one, and the dashboard goes on from the newest
     dashboard among them all, by the time each was read. A scan whose Dispatch failed leaves a
     partial report, and a report from before the dashboard has none: after
     `RUN_DIR/previous_report.md` give, in any order, the `daily_report.md` of the scans before it
     under `exp_root` and the last reports shared, as you saved them when you started
     (`RUN_DIR/shared/*.md`). Only when none of them has a dashboard does it start from the
     repository's table, and its first line says which it started from: when that is the repository's
     table although a report has the dashboard, run it again with that report given, before you
     decide anything.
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
   `gpu_lines` in `evidence`, the only sign of AMD the dispatcher gets. Mark entries already present in
   the previous queue as `seen`.
6. Remove the worktree: `git -C <framework_dir> worktree remove --force RUN_DIR/main`.

Return:

```json
{"lock": "acquired | busy | skipped | blocked", "run_dir": "/abs/RUN_DIR", "candidates_path": "/abs/RUN_DIR/candidates.json",
 "counts": {"ci": 0, "issues": 0, "upstream": 0, "hardware": 0, "perf": 0},
 "recent": {"at": "<UTC time of the recent report>", "url": "<its issue, or empty>", "run_dir": "<or empty>"},
 "dashboard_outdated": false, "notes": "<what failed or was left out, or empty>"}
```
