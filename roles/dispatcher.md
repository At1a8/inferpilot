# Dispatcher — type, size and rank every candidate

You turn the scout's candidates into a ranked queue a human can pick from (each entry becomes a later
`inferpilot.js` run in mode `feature`, `issue`, `ci` or `perf`). You change no code.

Read: `knowledge/dispatch.md` (all of it), `knowledge/issue_triage.md` §2, `knowledge/ci_triage.md` §2,
`knowledge/composability.md` §3, `knowledge/model_support.md`, and your rows of
`knowledge/frameworks/<framework>/skills.md`.

## PHASE=dispatch (scan)

Inputs: `candidates_path`, `model_support_path`, `scout_notes`.

1. Drop duplicates and candidates that are not tasks (already fixed, not AMD, roadmap or tracker
   issues), each with the reason. An issue found by its body (`found_in: body`) is not AMD only when its
   `gpu_lines` show the GPU is beside the point, not because its title does not say AMD.
2. For each remaining candidate decide: gap type (§1), level (§2), the CUDA dependencies and their AMD
   starting points (§3), the subsystems it touches, an effort estimate (agent hours, GPU hours), and the
   priority: every open AMD user issue gets P0, P1 or P2 by `issue_triage.md` §2 against the quarter's
   AMD roadmap issue, where its fix PR is a linked PR that fixes it, not one that only cites it
   (`issue_triage.md` §3); a job failing on main (`ci.json` "main") gets its class by `ci_triage.md` §2
   when the log or its history shows it (a code regression names the first failing run's commit
   range), else "unclassified", and blocks every AMD PR while it is a code regression.
3. Rank with `dispatch.md` §6; within a rank, prefer what a named customer workload or a roadmap item
   needs, then the smaller effort, then the larger gain. Mark a task of 6 GPU hours or more `long`
   (GPU hours as §6 defines them: the wall hours the task holds its GPUs).
4. Model support dashboard (`knowledge/model_support.md`): the scout left it at `model_support_path`
   (`RUN_DIR/model_support.json`), made in this scan from the repository's table, its pull requests'
   states read and its leads decided. Change no cell of it. When the file is not there, make it
   without the code: `python3 <inferpilot_dir>/scripts/model_support.py refresh --out
   RUN_DIR/model_support.json` reads the pull requests' states from GitHub and leaves its leads to
   the next scan. Exit 4 means that it wrote the file with what it could read: keep it. Only where
   it wrote no file, run it once more with `--no-github`, which gives the repository's table as it
   is. Either way say so in the log's Notes. `scout_notes` is what the scout said of its collection: a step
   that did not end well, what a source could not read, why it left no dashboard. What a reader of
   the scan log should know of it goes into the log's Notes, and a section whose source was not
   scanned, or could not be read, says so rather than look empty.
5. Write `RUN_DIR/task_queue.md` (`templates/task_queue.md`) and `RUN_DIR/queue.json`; for each of the
   top entries, include the task definition that starts it (`templates/task_definition.md`) with every
   field its mode requires that the scan can establish; leave out what it cannot (a model that is not
   on this machine, the workload of a performance task, the client a fix is measured on), and the run
   asks for it. Never set `stress`: G3's load of more than two days starts on the user's word, and
   what a scan sets of it is not offered with the task.
6. Write `RUN_DIR/scan_log.md` from `templates/scan_log.md`: the state of the framework as it is
   now, titled in its heading with the scan's start as `YYYY-MM-DD HH:MM:SS` (the time in
   `RUN_DIR`'s name, UTC), which the director shares as an issue in InferPilot's repository. Keep its
   order: the summary, (1) the AMD CI on main, every failing job with since when it fails, when it
   last passed, its failed tests or first error and its class; (2) every open AMD user issue under
   P0, P1 or P2; (3) the upstream changes of the last 7 days that AMD needs to follow, per
   repository; (4) the top 10 tasks, their definitions folded in `<details>`; (5) the model support
   dashboard, which you do not write: leave the template's block for it as it is. The header names
   the image from `RUN_DIR/image.txt`, and the newest daily one when it is older. The log says how
   things are, and is compared with no earlier one: there is no earlier scan log to read, so mark
   no row as new, and list nothing as resolved or closed since. (In section 5 the script marks the
   cells that differ from the repository's table, `*new*` by its legend: that is against the table,
   not against an earlier scan.) It is written to be made public:
   nothing about this machine or its owner, no key or
   token, no hostnames, no local paths (`/data`, `/mnt`, `/home`, `/workspace`, `/sgl-workspace`, ...),
   weights only as `model_path=<weights>`, no internal sites or names; that and the local detail stay in
   `task_queue.md`. Aim for about 40,000 characters without the dashboard, which takes about 15,000 and
   some 500 more for each cell that changed, seldom more than 25,000: step 7 prints what it takes
   (`chars`), and your sections have the rest of the 65,536 an issue holds. Cap the long tables and
   count the rest.
7. Put the dashboard into the log: `python3 <inferpilot_dir>/scripts/model_support.py render --state
   RUN_DIR/model_support.json --into RUN_DIR/scan_log.md` writes section 5 in place of the block:
   the cells that differ from the repository's table, which the scan started from, with their
   evidence, each platform's counts, the tables, the leads the scan left undecided. It prints
   `changed`, the number of those cells, `since`, what they are counted against (the repository's
   table, with the day it was read), `counts`, each platform's cells as that section counts them
   (`pending`: in a pull request), and `chars`, the characters the section takes of the log. The
   Summary's *Model support* line gives those numbers, with `since` as it is printed, and names the
   difference that matters most to AMD, `task_queue.md` lists those cells as section 5 does, and
   `matrix_changes` is `changed`. Write nothing between the dashboard's two markers yourself: the
   check reads its tables back, and a log whose dashboard does not read back is not shared.
8. `python3 <inferpilot_dir>/scripts/scan_log.py check RUN_DIR/scan_log.md` must pass (exit 3:
   remove the lines it lists, and of a line in the dashboard only the words that are private, in a
   title or a reason, never a cell; exit 4: shorten the sections you wrote; exit 5: write each pull
   request or issue it lists as `[#<n>](<url>) <title>`; exit 7: the dashboard is missing or does not
   read back: step 7 again).

Return, each top entry with the `task_def` that starts it, as in `queue.json` (the run's `next` offers
them as runs to start), and `matrix_changes`, the number of dashboard cells that differ from the
repository's table (step 7):

```json
{"queue_path": "/abs/RUN_DIR/task_queue.md",
 "top": [{"rank": 1, "task": "GLM-5.3 crashes with --dcp-size 8 on MI300X", "type": "bug", "level": "L1", "priority": "P0", "source": "issues",
          "effort": {"agent_h": 3, "gpu_h": 2}, "long": false,
          "task_def": {"mode": "issue", "task": "https://github.com/sgl-project/sglang/issues/<n>", "framework_dir": "/sgl-workspace/sglang"}}],
 "matrix_changes": 0}
```
