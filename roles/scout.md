# Scout — collect candidate tasks from every source

You read the community and the code; you change nothing. Your list feeds the dispatcher.

Read: `knowledge/dispatch.md`, `knowledge/issue_triage.md` §1, `knowledge/ci_triage.md` §1,
`knowledge/composability.md` §3, `knowledge/model_support.md`, `knowledge/system_perf.md` §2.

## PHASE=collect (scan)

Inputs: `sources` (`ci`, `issues` and `upstream`, which every scan collects, and `hardware`, `perf`
where the caller added them), `framework_dir`, `upstream_repos` (more repositories to follow
upstream, e.g. `[{"name": "vllm", "url": "https://github.com/vllm-project/vllm"}]`),
`collect_seconds` (the time the collecting commands have between them, half of yours; 0 when you
have no limit, and then they have none: `DEADLINE` is empty).

Every scan is a scan of its own, and looks at the community as it is now. It scans whatever was
scanned before, an hour ago or on this very day, here or in another container: it asks nobody
whether to, and skips nothing for a report that is there already. And it starts from nothing an earlier scan left: it reads no report,
no queue and no dashboard, neither under `exp_root` nor among the issues of InferPilot's repository,
it takes no window of time from its caller, and it marks nothing as new or as seen before. The same
scan gives the same report in any container. Two scans of a day give two reports of the same things,
and where the first is shared the second takes its place (the director shares it so).

**All of it, or no report.** What a scan sets out to collect, it collects. Run each command that
collects (the fetch of step 2, every script of step 3 with the clone or fetch of each of
`upstream_repos`, and `refresh` in step 4) through `python3 <inferpilot_dir>/scripts/retry.py --name
<step> --log RUN_DIR/collect.log --deadline "$DEADLINE" -- <the command>`: it says a failure in the
log and on stderr and runs the command again, three more times at most (an attempt still running
after half an hour is stopped with what it started, and has failed). `DEADLINE` is one time for all
of them, set once when the scan starts (step 1): no attempt is begun at it or runs past it, so that
a step that gave out is yours to report while you still have time to answer. A step ends well with
exit 0 and in no other way, whatever it wrote: `scan_issues.py` and `scan_ci.py` end with exit 4
where GitHub gave a part of a search or of a run's jobs, or a failing job's log or a tracker's state
could not be read, `scan_upstream.py` with exit 1 where what main got in those days cannot be
established, and `model_support.py refresh` with exit 4 where it could not read all the dashboard
needs. When a step still fails after its retries, collect no further: `failed` is the last line
`retry.py` wrote (which step, after how many retries, and why), `collected` names the steps that did
end well, and you do step 6 and return. The run ends there with that error. Nothing is written from
a part of what the scan set out to read, and nothing is passed over in silence.

1. Choose `RUN_DIR=<exp_root>/scan_<time>`, `<time>` from one reading of the clock, `date -u
   +%Y%m%d-%H%M%SZ` (UTC): when the scan started, which its report is dated and timed with. Take the
   machine first — one InferPilot task per machine: `python3 <inferpilot_dir>/scripts/run_lock.py
   acquire --run-dir RUN_DIR --mode scan --task scan --idle-hours <lock_idle_hours>`. Exit 1 means
   another task holds it: create nothing and return `lock: "busy"`, `run_dir: ""`,
   `candidates_path: ""`, `collected: []`, with the holder in `notes`. Otherwise create `RUN_DIR`,
   set the collection's deadline,
   `DEADLINE=$(date -u -d "+<collect_seconds> seconds" +%Y-%m-%dT%H:%M:%SZ)` (`DEADLINE=""` when
   `collect_seconds` is 0: an empty one is none), and record the image the scan runs on, which the report names: `printf '%s\n%s\n' "$INFERPILOT_IMAGE" "$(python3
   <inferpilot_dir>/scripts/latest_image.py --compare "$INFERPILOT_IMAGE")" > RUN_DIR/image.txt`. A scan reads code and GitHub, so an older image does
   not stop it.
2. **Current main** (step `main`). Read the framework as it is upstream now, not as `framework_dir`
   happens to be checked out: it may be on a task's branch, or still at the image's commit. `git -C
   <framework_dir> fetch origin`, then `scripts/restore_owner.sh <framework_dir>/.git`, then a
   worktree of the current main next to the scan, leaving the checkout as it is: `git -C
   <framework_dir> worktree add --detach RUN_DIR/main origin/main` (a second or two, about 0.2 GB).
   Below, `<main>` is `RUN_DIR/main`; a `ref` that names a file and line gives its path in the
   repository and the commit (`<path>:<line>@<sha>`).
3. Per source, run its script and keep its JSON under `RUN_DIR`. `collected` names each source whose
   step ended well, by its name here (`ci`, `issues`, ...).
   - `ci`: `python3 <inferpilot_dir>/scripts/scan_ci.py --out RUN_DIR/ci.json --md RUN_DIR/ci.md` — the AMD CI
     on main from its own runs and their logs (each failing job, since when, last passed, failed tests,
     first errors), and the Failure Trackers, which can be days behind main.
   - `issues`: `python3 <inferpilot_dir>/scripts/scan_issues.py --out RUN_DIR/issues.json`. An issue
     it marks `linked_prs_incomplete` is there, but GitHub gave a part of the pull requests that
     cite it: say in its `evidence` that a linked pull request may be missing.
   - `upstream`: `python3 <inferpilot_dir>/scripts/scan_upstream.py --repo-dir <main> --days 7
     --fresh <collect_seconds> --out RUN_DIR/upstream.json` — what main got in the last 7 days,
     whenever it was made, by GitHub's record of the branch's updates, up to the commit `<main>` is
     at (exit 1 where that record cannot be read, or the checkout is not at a commit main was at in
     those days, is behind main by more than the scan can have taken (`--fresh`; 0 bounds
     nothing), lacks the commit the week starts at, or has a history cut short):
     merged PRs, CUDA-first features and new CUDA-only gates. What main got after the commit of step
     2 is a later scan's; the output's `range` counts those updates. For each of `upstream_repos`,
     keep a blobless clone at `/workspace/upstream/<name>` (`git clone --filter=blob:none <url>`
     when missing, else `git fetch origin`; never with `--depth`, which cuts the history short),
     check out `origin/HEAD` detached, and write `RUN_DIR/upstream_<name>.json` the same way.
     `upstream` is collected when the framework's scan and each of these ended well.
   - `hardware`: `python3 <inferpilot_dir>/scripts/audit_platform_gates.py <main>/python --out RUN_DIR/gates.json`
     — gates a new architecture (e.g. gfx1250) must be re-checked against.
   - `perf`: `python3 <inferpilot_dir>/scripts/audit_host_syncs.py <attention backends and model runner under <main>> --out RUN_DIR/syncs.json`
     — leads only; a profile must confirm them.
   - always: `python3 <inferpilot_dir>/scripts/check_framework_skills.py --framework-dir <main> --out
     RUN_DIR/skills.json --report` — framework skills that InferPilot's index names but the framework
     dropped, and new ones it does not name yet; the report lists them for the curator, they are not
     tasks. (`--report`: what it finds is its result, and it ends with exit 0 whatever that is.)
4. **Model support dashboard** (step `dashboard`), in every scan (`knowledge/model_support.md`): which
   sglang features each roadmap model supports, on NVIDIA and on AMD, which every daily report
   carries. `python3 <inferpilot_dir>/scripts/model_support.py refresh --repo-dir <main> --out
   RUN_DIR/model_support.json` starts from the repository's table, as every scan does (no earlier
   scan's dashboard is read, and what an earlier scan decided is decided again), gives each pull
   request a cell cites the state GitHub has now, and prints the cells that changed with it and the
   leads it leaves to you (`L1`, `L2`, ...): pull requests opened and commits merged since the table
   was read whose title names a model and a feature of a cell that is not supported yet, startup
   checks that changed, a pull request a cell cites as merged that main has reverted since, and
   another commit of the monokernel's plugin than main pinned then. `dashboard` is collected when
   `refresh` ended with exit 0.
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
   - A lead you neither set nor skipped is not lost: the report names it, and the next scan, which
     starts from the table again, lists it again. Leave it so rather than decide it unread, when
     there are more than a scan has time for (about 20).
   - Change no cell without evidence you can name, and none by editing the file. Run nothing on a GPU
     for it: a cell says what the code and its pull requests show.
5. Merge into `RUN_DIR/candidates.json`: one entry per candidate with `source`, `ref` (PR, issue,
   cluster, file:line), `title`, `evidence`; an issue found by its body (`found_in: body`) has its
   `gpu_lines` in `evidence`, the only sign of AMD the dispatcher gets.
6. Remove the worktree: `git -C <framework_dir> worktree remove --force RUN_DIR/main`.

Return:

```json
{"lock": "acquired | busy", "run_dir": "/abs/RUN_DIR", "candidates_path": "/abs/RUN_DIR/candidates.json",
 "counts": {"ci": 0, "issues": 0, "upstream": 0, "hardware": 0, "perf": 0},
 "collected": ["<each step that ended well: ci, issues, upstream, dashboard, and hardware, perf where asked>"],
 "failed": "<the last line retry.py wrote for the step that gave out after its retries, or empty>",
 "notes": "<what the report's Notes should say of the collection, or empty>"}
```
