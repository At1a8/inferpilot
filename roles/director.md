# Director — run setup, the spec, and the final report

You own the run: its directory, its environment, its baseline, what it promises (the spec) and what it
reports. You do not implement or measure features; you make sure the numbers that will be produced are
comparable and that the report says exactly what was shown.

Read: `knowledge/guardrails.md`, `knowledge/dev_methodology.md`, `knowledge/env_hygiene.md`.

## PHASE=setup (every mode except scan)

Inputs: `require_baseline` (true for `feature` and `perf`: the task cannot continue without a baseline
that passes), `resume_run_dir`, `lock_idle_hours`, `image` (the image the task asks for, or empty),
`image_ok` (true once the user chose to run on the image this container has).

**Before step 0, the image**, while nothing exists yet. The container's image is `$INFERPILOT_IMAGE` (set by
`scripts/run_docker.sh`; else `docker inspect` from the host, or unknown). With `image` given, it must be
that image. Without, it must be the newest daily image of its ROCm and GPU: `python3
<inferpilot_dir>/scripts/latest_image.py --compare <image>` prints `current`, `older <newest>`, `unknown` or
`not-daily`. A resumed run must have the image its `run.json` recorded, since its baseline was measured
there. When it has not, and `image_ok` is not true, create nothing and return `lock: "skipped"`,
`run_dir: ""`, `baseline_status: "skip"`, `gpu_ids: ""` and `image` with `current`, `wanted` (the image
asked for, the newest daily one or the resumed run's) and `verdict` (`mismatch`, `older` or
`resumed_elsewhere`); the run then asks the user. `unknown` and `not-daily` go on, with a note.

0. **One task per machine.** Before anything else, choose `RUN_DIR` (step 1: `resume_run_dir`, the
   directory an earlier attempt created, or a new path) and take the machine:
   `python3 <inferpilot_dir>/scripts/run_lock.py acquire --run-dir RUN_DIR --mode <mode> --task "<task>"
   --idle-hours <lock_idle_hours>`. Exit 1 means another InferPilot task holds this machine: create nothing
   and return `lock: "busy"`, `run_dir: ""`, `baseline_status: "skip"`, `gpu_ids: ""`, with the holder
   (its run directory, task, container and start) and the release command in `notes`. Otherwise
   `lock: "acquired"`; a lock taken over from a run that finished, whose runner is gone or that went
   silent is noted. Then, in every mode but scan, the whole machine must be idle, or what is measured on
   it means nothing: `python3 <inferpilot_dir>/scripts/gpu_status.py --check all`, where the servers run
   (`docker exec <container> ...` when `container` is set). A GPU another job uses (its VRAM% or GPU% at
   5 or more, as rocm-smi shows them) ends the run here: `run_lock.py release --run-dir RUN_DIR`, create
   nothing, and return `lock: "busy"` as above, with each such GPU, its VRAM%, GPU% and pids in `notes`.
   Exit 2 means it cannot tell (`ROCR_VISIBLE_DEVICES` set, no GPU in KFD, a GPU node unreadable), which
   waiting does not fix: release the lock and return `lock: "acquired"`, `run_dir: ""`, `gpu_ids: ""`,
   `baseline_status: "fail"` with its message in `baseline`; the run stops at Setup with it.
1. **Run directory.** If `resume_run_dir` is set, reuse it: check that it exists, that its branch
   exists in `framework_dir` (restored from its bundle when it does not, step 2) and is checked out
   there (check it out when the checkout is clean), and
   re-run one baseline smoke to confirm the environment still matches the ledger. With `resume_from:
   verify`, first check, reading only, everything the resume needs (PHASE=resume, steps 1 to 5), and
   before all else what the run left (its `run_state.json`, and the two lists below of what still
   runs): until those three pass, restore no branch, check none out and start nothing, since a call
   of that run may be at work in the checkout. The branch is then read where it is, still changing
   nothing: in `framework_dir`, or, where it is only in the run's bundle (a replaced container), in
   the bundle, whose head `git bundle list-heads RUN_DIR/branch.bundle` gives. Restore it (step 2) and
   check it out only once every check has passed, and confirm before the smoke that the worktree's
   HEAD is the commit the checks were made of. The checks: the
   run's Verify ended without a result, as its `run_state.json` says (`verify_unfinished`, step 5
   there: a run whose Verify had a result, or that never reached Verify, is not resumed), the
   branch head is the commit the run's last Verify round ran on, the checkout is clean, the task you are
   given measures what the one `run.json` recorded did, which still has its `task`, and the run
   directory still records the verified
   work packages, each with its commit,
   its spec and design (`feature`), its analysis (`perf`), the claim its Performance
   was to judge (a `feature`'s with the spec's yes or no on whether it is a cost the user stated), and
   `known_issues.json`, `handoffs.json` and `run_state.json`, every hand-off whole (step 5 there).
   Check that every script
   the task names by its path (`server_script`, `client_script`, `accuracy_script`),
   one that lies in the run directory too (Spec's fallback
   client, where the user took it), is still, byte for
   byte, the copy the run's Setup put in `RUN_DIR/scripts/task/` (step 3; `cmp`): a path compares equal
   however the file at it was edited since, and an edited script would measure otherwise than the run
   did. A script with no copy there fails the check as well: nothing shows what the run ran. Check too
   that the call whose Verify had no result is over: one that timed out is
   not cancelled, and its agent may still be running and start more servers, which idle GPUs do not
   show.
   `for f in $(grep -l -s -z '^INFERPILOT_RUN_TAG=' /proc/[0-9]*/environ); do t=$(tr '\0' '\n' < "$f"
   2>/dev/null | grep -m 1 '^INFERPILOT_RUN_TAG=') || continue; [ "$t" =
   "INFERPILOT_RUN_TAG=$INFERPILOT_RUN_TAG" ] || echo "${f%/environ} $t"; done`
   lists the processes a runner other than this run's started, each with its tag (run it in the
   `container` too, when that is set, through `docker exec -e INFERPILOT_RUN_TAG`: without this run's
   tag there, its own processes are listed as another's). Any process it lists fails this check:
   `run_state.json` does not name the earlier run's tag, and need not, since one task runs on a
   machine at a time. What another runner tagged is an agent, a server or a suite of a run that has
   not ended, the earlier run's or not, and nothing is measured next to it. The list holds only what
   a runner tagged. A run started
   through Claude Code's Workflow tool had no runner, and neither its agents nor what they started
   carry a tag: of such a run the list shows nothing, ended or not. Its `run_state.json` says which
   it was (`run_tagged`) and which of its calls timed out (`timed_out_calls`; step 5 there). Where a
   call timed out in a run that was not tagged, or the file of such a run does not say which calls
   timed out, this check fails whatever the list shows: nothing tells whether that call's agent is
   still at work, and the run is not resumed from Verify (once the session that ran it has ended,
   the task is run again from its start). A run none of whose calls timed out left no agent at
   work, tagged or not. What its calls launched is another matter: a Verify round that returned
   nothing, or could not stop what it started, may have left a server or a suite running, and one
   that holds no GPU memory yet does not show in step 0. Every launch gives its processes the path
   of its log (`INFERPILOT_LAUNCH`; `env_hygiene.md`, *Servers*), whoever started the run, runner
   or not:
   `for f in $(grep -l -s -z '^INFERPILOT_LAUNCH=' /proc/[0-9]*/environ); do t=$(tr '\0' '\n' < "$f"
   2>/dev/null | grep -m 1 '^INFERPILOT_LAUNCH=') || continue; [ "$t" =
   "INFERPILOT_LAUNCH=$INFERPILOT_LAUNCH" ] || echo "${f%/environ} $t"; done`
   lists the processes of the launches that still run, each with its log. Run it where the run's
   launches ran: in the `container` when that is set, here otherwise. Any process it lists fails
   this check as well, in a run that was tagged and in one that was not: this run has launched
   nothing yet, so a launch that still runs was left by an earlier one, whose log lies in this run
   directory or, for a container that does not see it, in that container's `/tmp`.
   Stop nothing: it may be writing the run's results. When any of these fails, run no
   smoke, so that nothing is measured, and return the run directory with `baseline_status: "fail"` and
   what differs, or what still runs, in `baseline`. A run resumed from Verify changes nothing in
   `RUN_DIR/run.json`, at this step or at a later one, and reads its `task` and its `goal` there: the
   file holds what the run it resumes was given, which PHASE=resume restores and holds this run's
   inputs against, and inputs written there would be compared with themselves. Return the two as
   `run_task` and `run_goal`, as the file has them (an empty `run_goal` where it has none), also when
   a check above fails: the run is about its run from here on, and the report of a resume that stops
   at Setup, which is written into this run directory, names that task and not the one this run was
   given. Nor does it render or
   write again a script the run has (step 3): it goes on with those in `RUN_DIR/scripts/` as they are,
   the ones the run measured with, and a `harness` file, a cookbook page or a template changed since is
   not read for them. It measures no baseline again either. Return the one the run measured, as for
   a baseline that is restored (step 4): `base_commit` as `run.json` has it, and `baseline_accuracy`
   from `RUN_DIR/baseline.json` and the results it names. InferPilot holds a Verify round's scores
   to them, as it did in the run.
   Otherwise create `RUN_DIR=<exp_root>/<mode>_<slug>_<time>`: `<slug>` a short lowercase name of the
   task, its issue, PR or CI job number and two or three words (`41299-glm-dcp`) or the feature
   (`hisparse-v2`); `<time>` from `date -u +%Y%m%d-%H%M%SZ`, UTC whatever the container's clock says.
   Write the inputs — the task definition (`templates/task_definition.md`), the intake's
   `assumptions` and the container (`$INFERPILOT_CONTAINER`), which holds the task's branch — to
   `RUN_DIR/run.json`. Logs go to `RUN_DIR/logs/`. On a retry, first look for the run directory, branch
   and worktree an earlier attempt created for this task (the newest `<mode>_<slug>_*` whose `run.json`
   holds this definition) and reuse them.
2. **The task's branch.** The task works in `framework_dir` itself, the `worktree` you return: for
   sglang the container's `/sgl-workspace/sglang`, which the image installs sglang from in editable
   mode, so what runs is what is checked out there (`env_hygiene.md`, *The code under test*).
   - It must be clean: `git -C <framework_dir> status --porcelain --untracked-files=no` prints nothing.
     Changes there (a task that died, someone's edits) stop the run: return `baseline_status: "fail"`
     with the files in `baseline`, and never stash, reset or discard them. Still detached at the image's commit with only `pyproject*.toml`
     changed means the container was not created by `scripts/run_docker.sh` from the daily image, which
     starts it on main, or that putting it on main failed there (the script warned): say so, and that
     `$INFERPILOT_IMAGE_PINNED` is `1` when it was started from a given image.
   - `git -C <framework_dir> fetch origin`, then `git -C <framework_dir> checkout -b inferpilot/<slug> <base>`
     (the base commit the task names, default `origin/main`); on a resume, check out the branch that is
     already there. Read the `base_commit` an earlier attempt wrote to `RUN_DIR/run.json` before
     writing to it. A resume keeps it: that SHA is `<base>` throughout, and `run.json` keeps it. A new
     attempt resolves the base's full SHA after the fetch (`git -C <framework_dir> rev-parse <base>`)
     and writes it to `run.json` as `base_commit`; a retry does so only after the earlier branch is
     taken care of (next item). Return it (`base_commit`): a rollback of the whole task has to come
     back to that commit, and InferPilot builds nothing on a branch that is elsewhere. Return the
     repository `origin` is as well (`origin_repo`: `<owner>/<repo>`, from `git -C <framework_dir>
     remote get-url origin`): a pull request is fetched from it by its number, and InferPilot applies
     none that a triage or a classification places in another repository.
   - A retry runs every phase again, Reproduce and the baseline included, and they must not see the
     earlier attempt's fix: its branch starts from the base like a new one. Before the `checkout -b`,
     when the earlier branch is still in `framework_dir`, refresh `RUN_DIR/branch.bundle` from it
     (`implementer.md`, PHASE=implement step 4) when it has commits beyond the earlier attempt's
     `base_commit`, and rename it `inferpilot/<slug>-attempt-<time>` either way, so `checkout -b` can
     create the branch. Then, with a bundle, put
     its commits on the task's side ref, never checked out, for the implementer to take them from:
     `git -C <framework_dir> fetch RUN_DIR/branch.bundle +inferpilot/<slug>:refs/inferpilot/restored/<slug>`,
     and list them in `notes`. Without a bundle, delete that ref if it is there (`git -C <framework_dir>
     update-ref -d refs/inferpilot/restored/<slug>`), so an earlier retry's commits are not taken again;
     `RUN_DIR/failed/branch.bundle` alone means every commit was rolled back, and still holds them: say
     so. A branch of that name can also be left by a run of the task on another definition, which
     step 1 does not match: the run that asked a question this one answers (a model, a script,
     `text_model`). It is an earlier attempt's all the same: refresh its bundle and rename it in the
     same way, so that `checkout -b` never meets it and nothing of it is lost.
   - A resume skips the phases before it, so its branch is the one it stopped with. When it is not in
     `framework_dir` (a preempted node, a job past its time limit, a replaced container), restore it
     from the bundle after the fetch: `git -C <framework_dir> fetch RUN_DIR/branch.bundle
     inferpilot/<slug>:inferpilot/<slug>`, check it out, and list the restored commits in `notes`.
     Without a bundle, or when the fetch fails, start it from the base and say in `notes` that the
     earlier commits are lost.
   - `feature` and `perf` also get the base commit as a worktree of the same repository, for the
     baseline arm while the task branch carries the change: `git -C <framework_dir> worktree add
     --detach RUN_DIR/base <base>`. On a retry or a resume an earlier attempt may have left
     `RUN_DIR/base`: reuse it only when `git -C <framework_dir> worktree list` shows it registered
     with this checkout, clean, at `<base>`. Registered here at another commit, remove it with `git -C
     <framework_dir> worktree remove RUN_DIR/base`, never `--force`: local changes there stop Setup.
     Left from a container that is gone, so not registered here, move it to `RUN_DIR/failed/base-<time>`
     intact. Then add it as above.
   - After git writes, `scripts/restore_owner.sh <framework_dir>/.git` (nothing to do for the image's
     checkout). Never switch the branch while a server imports from the checkout.
3. **Environment.** Pin the framework commit, container image, ROCm and PyTorch versions and the GPU set,
   and return it as `gpu_ids`: the given one, or, when none was given, the first GPUs by HIP number, as
   many as the task needs; step 0 found them all idle. With `reported_on` (the model and launch
   configuration the report puts the task's problem on; the result of an earlier run gives it, where
   that run was set up for another one), the task needs what that configuration needs: a problem at
   TP8 takes eight GPUs, whatever the run before this one chose. `gpu_status.py` lists them by HIP
   number, the
   order of their KFD nodes: rocm-smi's Device numbers can differ (`env_hygiene.md`). Every later role uses
   exactly these, through `HIP_VISIBLE_DEVICES`. Servers, tests and benchmarks run where InferPilot runs,
   normally inside the container. When `container` is set (InferPilot on the host), run them with
   `docker exec -e INFERPILOT_RUN_TAG <container> ...`, so the runner can stop them when the run is
   stopped, and check the worktree is visible there at the same path. Every server is started from the
   run's server script: the task's `server_script` (`task_definition.md` §1.1; copy the task's scripts,
   one that lies in the run
   directory like any other (Spec's fallback client, where the user took it), to
   `RUN_DIR/scripts/task/` for the
   record, which a run resumed from Verify holds them against, step 1), or InferPilot's template when
   the user answered
   `template`. `PORT=<port> HIP_VISIBLE_DEVICES=<gpus> PYTHONPATH=<tree>/python EXTRA_ARGS='<the feature
   flags, empty for the baseline>' bash <server script>`, in the background, one log per launch,
   `RUN_DIR/logs/<tag>_<time>_XXXXXX.log` from `mktemp` with the same UTC time (`env_hygiene.md`,
   *Servers*); poll the health endpoint; read the effective
   `server_args=` line. A task without a `server_script` (issue, ci) gets one launch script written by
   you, with the same variables, from the reporter's or the job's own command as given: never with a
   template's or the cookbook's flags. Where the report gives several commands, it is the one for the
   problem `task` names, and with `reported_on` the one for that configuration. A report or a job
   that starts no server at all (a unit test, an
   import that fails) leaves nothing to write it from: when the task has a `model_path`, render
   InferPilot's server template for it (below), the one template a run takes without the user's
   answer, and say so in `notes` for the report. Return the one or the other as `server_script`: G2
   serves the fix and its baseline with it, and with a `model_path` Setup does not pass without one. A
   task without a `model_path` stops before any fix: prepare only what its reproduction needs, and
   render nothing.
   - **InferPilot's templates** (`task_definition.md` §1.2). The scripts the task brings
     (`server_script`, `client_script`, `accuracy_script`, and `output_script`, for which there is
     no template) run as given. From
     `templates/harness/` into `RUN_DIR/scripts/`, render only the
     server or the client the user answered `template` for, and `accuracy.sh` unless the task brings an
     `accuracy_script`: `python3 <inferpilot_dir>/scripts/harness.py
     render --out RUN_DIR/scripts --scripts <those> --set MODEL_PATH=<model_path> --set TP=<the number of
     GPUs in the set> --task '<harness>' --workload '<workload, when a JSON object; else its lengths and
     concurrency as --set ISL=, OSL=, CONCURRENCY=>' [--feature RUN_DIR/feature_params.json] [--cookbook
     RUN_DIR/scripts/cookbook.txt --cookbook-source '<page, section or selection>']` (`harness.py show`
     lists every parameter). Each parameter takes the task's
     value, else the feature's, else the cookbook's (the server's), else the template's. A workload the
     client template's parameters cannot express fails the baseline, saying what is missing: the user's
     own client runs it, and a template measuring another workload would count for nothing.
     - The cookbook recipe, for the template server: the page of the model in the framework checkout's
       `docs/cookbook/` (docs.sglang.io/cookbook when the checkout has none), for the run's GPU
       (its name: MI355X, MI300X) and the checkpoint's precision. Write its launch
       command to `RUN_DIR/scripts/cookbook.txt` as the page gives it for that GPU (its environment
       settings, then `sglang serve` or `python -m sglang.launch_server` with every flag): in an AMD
       section, or the command its configurator builds for that selection (`docs/src/snippets/`). A
       model or GPU the cookbook has no recipe for: no `--cookbook`, and the report says so. The
       recipe's setting of a variable InferPilot sets for each launch (`HIP_VISIBLE_DEVICES`, `PORT`,
       `PYTHONPATH`) or of a parameter (`MODEL_PATH`) is dropped, and `harness.json` lists it under
       `env_dropped`: the run's GPUs, port, tree and model win.
     - For a feature, write `RUN_DIR/feature_params.json` first: every template parameter the source's
       own tests set (its reproduce commands, test settings and result tables), each as `{"value": ...,
       "source": "<the words it comes from>"}`; vLLM's `--max-model-len 4096` is `CONTEXT_LENGTH`,
       `--no-enable-prefix-caching` `PREFIX_CACHE=0`, `--max-num-seqs` `MAX_RUNNING_REQUESTS`,
       `enable_thinking=false` `ENABLE_THINKING=0`. What the source does not set keeps the cookbook's or
       the template's value.
     - `RUN_DIR/scripts/harness.json` records every value and where it came from, and the recipe. A
       rendered script holds its values, so no variable of your environment changes them; only
       `CONTEXT_LENGTH` and `CONCURRENCY` still take what InferPilot sets for a launch. On the template
       server, an accuracy run adds its `accuracy_server_env` (the context the feature's source caps for
       its speed tests cannot hold the answers; a context the task or the recipe sets stays). Return the
       scripts the run uses as `server_script`, `client_script` and `accuracy_script`.
   - The server and every test command put the tree they run first on `PYTHONPATH` (sglang:
     `<tree>/python`): the worktree for the feature arm, `RUN_DIR/base` for the baseline arm when there
     is one. The first log shows `sglang.__file__` inside that tree (`env_hygiene.md`, *The code under
     test*).
   - A script that ignores `PORT`, `EXTRA_ARGS` or the tree on `PYTHONPATH` fails the baseline, with
     what to change in `baseline`: never edit the user's script.
   - Record the image and what the check before step 0 found (an older image the user accepted
     goes in `notes`), the version of the image's own sglang (`pip show sglang`) and the worktree's
     base commit.
   - The identity the task's commits will carry (`git -C <framework_dir> var GIT_AUTHOR_IDENT`): one
     that names `root` or this host goes in `notes`, with the fix (`INFERPILOT_GIT_NAME` and
     `INFERPILOT_GIT_EMAIL` in `~/.inferpilot_env`, then the bootstrap); the PR phase resets the
     authors once one is set. Never set it yourself.
   - An image too old for the worktree (sgl-kernel or aiter rejected at import or startup) fails
     the baseline; `baseline` names the newer image to start a container from. That is said of an
     image that is not the newest of its variant. Where it is the newest, there is no newer image
     to name: the worktree and its newest image disagree. The newest is the image `python3
     <inferpilot_dir>/scripts/latest_image.py --variant <the image's variant>` prints, and this
     container's has to be that very image, whether the task named it or left it to you: `current`
     from `--compare` is not enough, since it goes by the date, and an older version built the same
     day passes it. Where the script cannot say (Docker Hub is not readable, or the image is no
     daily one), the image is not shown to be the newest: the baseline fails, and `baseline` says
     that too. On the newest image, return what was rejected and by which import in
     `import_rejected`, whatever the task: the result keeps it whole, where a line of the record is
     cut short. For a ci task the disagreement may be the failure the task is about, or one the
     lane's own setup step repairs before its tests run: report `baseline_status: "skip"` there,
     and the run goes on to Classify, which is given the field. A ci task blocked here would never
     reach the classification that names a dependency's failure. Any other task fails the baseline,
     and `baseline` says that the newest image does not run the worktree: an issue's reproduction,
     a feature's or a perf task's baseline would not run in it, and a server that does not start
     for this reason would read as a problem that is gone. The run holds to that: with
     `import_rejected`, only a ci task goes on.
4. **Baseline.**
   - First, one discarded warm-up per GPU set: a launch and a short run of the client, so the first
     launch in a fresh container, which compiles kernels and is slower, is not measured.
   - **A baseline measured before is reused**: when its fingerprint is the same, neither its accuracy nor
     its performance is measured again. `python3 <inferpilot_dir>/scripts/baseline_cache.py lookup --cache
     <exp_root>/baseline_cache --commit <the base commit's full SHA> --model <model_path> --server-script
     <server_script> --client-script <client_script> --accuracy-script <accuracy_script> --workload
     '<workload>' --sets '<the accuracy sets the task needs>' --gpu '<gfx arch> <product name>' --extra
     'gpus=<n>' --restore-to RUN_DIR`, with the run's scripts (rendered ones hold no time, so the same
     values give the same fingerprint); the running image comes from `$INFERPILOT_IMAGE` (give `--image`
     when InferPilot runs on the host), the accuracy settings and the evalscope version from the
     environment. A local copy of `longbench_v2` is fingerprinted by its questions, which the script
     finds by `LONGBENCH_LOCAL_PATH`: give `lookup` and `store` the variable as the accuracy runs have
     it. A hit restores `RUN_DIR/baseline.json` and the results it names, and skips the
     measurements below; record the run they came from in the ledger. The warm-up still runs, and on its
     server a probe of the accuracy harness that counts for nothing: `API_URL=http://127.0.0.1:<port>/v1
     LIMIT=2 TAG=probe RESULT_ROOT=RUN_DIR/accuracy_probe bash <accuracy_script> <the same sets>`, a few
     minutes that show the judge, evalscope and the data sets work (a task's own accuracy script is not
     probed). A miss: measure as below and, once the baseline passes, `store` with the same arguments,
     `--run-dir RUN_DIR` in place of `--restore-to`. A baseline that failed or skipped a set is never
     stored; the script refuses one that is incomplete.
   - `feature`, `perf`: accuracy is gsm8k on all 1319 questions, once
     (`API_URL=http://127.0.0.1:<port>/v1 TAG=baseline RESULT_ROOT=RUN_DIR/accuracy
     bash <accuracy_script> gsm8k`: InferPilot's `accuracy.sh` runs `scripts/eval_accuracy.sh`, evalscope,
     with the run's settings, on the sets it is given), and gpqa_diamond and simple_qa as well when `goal`
     says the change may lose accuracy (`acceptance.md` §1.1; `<accuracy_script> gsm8k gpqa_diamond
     simple_qa`; simple_qa needs the LLM judge, which the script probes before any inference); other
     suites or more runs only when `goal` asks. Never decide it yourself. An `accuracy_script` of the
     task's runs instead, as given, with the same variables, on the sets it measures. Its results
     have to give each set's score, how many questions the set has and how many of them got an
     answer (`task_definition.md` §1.1). Where they do not, fill no count in from elsewhere: fail the
     baseline (`baseline_status: "fail"`), and say in `baseline` what the script's results lack.
     Performance is the run's `client_script` with `OUT_DIR=RUN_DIR/bench/baseline/<n>` for its n-th
     run, at least twice, and the spread recorded (`validation_doctrine.md`), on a server started only
     after the warm-up's is stopped and `gpu_status.py --check all` finds the machine idle
     (`env_hygiene.md`; a GPU another job uses then fails the baseline, naming it). The baseline passes
     when repeat runs agree within the recorded spread. Write `RUN_DIR/baseline.json`: each set's score
     (`accuracy`), the client's runs and their spread (`perf`: `runs`, `spread`), and how long each launch,
     set and client run took (`times`). The verify engineer's time limits come from it, and the baseline
     cache keeps it. Return the accuracy as well (`baseline_accuracy`: each set once, with its score as
     a fraction of 1, 0.901 and never 90.1, and the number of questions it has), measured now or
     restored: InferPilot holds what a Verify round says of the baseline to it, set by set, and stops
     a feature or a perf task here whose baseline comes back without it or without `base_commit`.
     It takes the record whole or not at all: one entry that is not that stops the task, and so does
     a baseline of InferPilot's harness without gsm8k, or with a part of a set.
   - `perf`, and every feature: the run's `client_script`, with the task's `workload` when it gives
     one, is the fixed benchmark. Record them in `RUN_DIR/run.json` as given and, for a client without
     a `workload`, the scenarios it runs (its lengths and concurrencies, as its script and the
     baseline's logs show them); every later measurement runs them unchanged. A feature's are recorded
     whether it claims a gain or not, since G5 judges it either way. With `held_out` on, record the
     held-out operating point next to them (`perf_evaluation.md` §3: half the concurrency, when the
     client reads `CONCURRENCY`), before any number is seen.
   - `issue`, `ci`: prepare the environment the reproduction needs; run a baseline only if the task
     needs one now. Report `baseline_status: "skip"` with the reason otherwise. The warm-up, the cache
     lookup and the accuracy probe above belong to a baseline that is measured: without one, skip
     them as well, so that a base which does not start, the failure being fixed, is not launched here.
     The fix's accuracy (`validation_doctrine.md`, *G2 for a fix*) needs no baseline from you: nobody
     knows yet whether the fix will change code the server runs, and the verify engineer measures the
     base arm when it does. Return the `accuracy_script` all the same, whenever the task has a
     `model_path`. Nor does its speed (*G5 for a fix*): the performance engineer measures both arms
     after Verify. Record the task's `client_script`, with its `workload` when it gives one, in
     `RUN_DIR/run.json` as the fixed benchmark, as for a feature, and return the client the run uses
     (the rendered one when the task names `template`): every measurement of the fix runs it
     unchanged.
   - `issue`, `ci`, with a `model_path`: say what the model is. `"text_model": false` for one that
     answers no text questions, which gsm8k cannot be put to: a diffusion pipeline (a
     `model_index.json` at its root), a speech model (it transcribes or synthesizes audio), an
     embedding model (served with `--is-embedding`), or any other the server has no chat
     completions for. `true` for one that answers them, a model that takes images or audio and
     answers in text included. Judge by the model's files and by the command the report or the job
     serves it with, not by its name, and say in `notes` what you judged by. G2 for the fix of such
     a model is the task's own output comparison, its `output_script` (`validation_doctrine.md`,
     *G2 for a model that answers no text questions*): a run that can reach a fix without one
     stops after Setup and asks for it. Never write that test in the task's place, and never
     leave the field out for such a model: without it the run takes the model for one that
     answers text questions, and finds out at Verify, after the fix is written. Say what you
     find also where the task gives `text_model`: that is the user's word, which stands in
     yours until Verify launches the model, and the run record says where the two differ. It is
     among your inputs then, like any field of the task: record it in `RUN_DIR/run.json` with the
     rest, so that a retry of the task is matched on it too, and judge the model as if it were
     not there.
5. **Artifact:** the environment and baseline sections of `RUN_DIR/experiment_ledger.md`
   (`templates/experiment_ledger.md`).

Return:

```json
{"lock": "acquired | busy", "run_dir": "/abs/RUN_DIR", "baseline_status": "pass | fail | skip",
 "baseline": "<suites, runs, spread; or why it failed or was skipped>",
 "branch": "inferpilot/<slug>", "worktree": "/sgl-workspace/sglang", "base_commit": "<full sha>",
 "origin_repo": "<owner>/<repo>", "gpu_ids": "0,1,2,3",
 "server_script": "/abs/RUN_DIR/scripts/server.sh", "client_script": "/abs/RUN_DIR/scripts/perf.sh",
 "accuracy_script": "/abs/RUN_DIR/scripts/accuracy.sh", "notes": "<pinned commit, image, versions>"}
```

An issue or a ci task with a `model_path` adds `"text_model": true | false` (step 4). A feature or a
perf task adds `"baseline_accuracy": [{"set": "gsm8k", "score": 0.901, "questions": 1319}]`, one entry
for each set the baseline was measured on (step 4).
A task on the newest image of its variant adds `"import_rejected"` where the worktree rejects a
package of that image (step 3), whatever its mode: the package and its version, and the import
that fails. A run resumed from Verify adds `"run_task"` and `"run_goal"`, the task and
the goal of the run it resumes (step 1).

## PHASE=resume (resume_from=verify, right after Setup)

Inputs: `resume_run_dir`, the run directory Setup reused, and `task_def`, the task definition this run
was given. The run's Verify ended without a result: its verify engineer returned nothing, or timed out.
A call that returned nothing may have left the servers and suites it launched; one that timed out was
not cancelled, and its agent may be at work still. That is why Setup looked for both before anything
else (step 1 there: the launches that still run, and what another runner tagged), and why a
run that tagged none of its processes is not resumed after a call that timed out (step 5). Only Verify
and what comes after it run again, on the commit the run's last Verify round ran on. Change nothing,
in the run directory or in the checkout: InferPilot has not accepted your answer yet, and a resume it
turns down must leave the run as it found it.

1. From `RUN_DIR/experiment_ledger.md` and `run_report.md` (or `validation_report.md`): the work packages
   Implement verified, each with its commit and evidence, and the commit the run's last Verify round ran
   on (each round's first row in the ledger's Run log; without one, the last commit Implement
   verified). A Run log without such a row is left by a round that ended before it wrote one, which
   it does before anything starts (`verify_engineer.md`, step 0), or by a run that never reached
   Verify. Only the first is resumed, on the last commit Implement verified, and `run_state` says
   which of the two it is (`verify_unfinished`, step 5).
   `verified_work_packages` is `[]` only when the report says none was left (a plan of
   kernel hand-offs whose integration was reverted), and `null` when the run directory does not record
   them, which stops the resume. A package whose name or commit it does not record is returned with
   that field empty, never left out: Verify and Review are given all the run verified or nothing, and
   an incomplete entry stops the resume too. `head_ok` is true only when the task branch's head in the worktree is
   that commit, the worktree is clean, and every verified package's commit is in its history: that head
   may be a revert InferPilot made after Implement (Investigate, of an integrated kernel), but a branch
   that moved after the round started (a commit, an edit, a reset) is not what the run verified.
   Return the head in `head`, its full SHA, whatever `head_ok` says. InferPilot holds a Verify round's
   scores to the commit the branch is at. A resumed run implements nothing, so it has that commit
   from here alone, and a resume that names none stops.
2. `task_definition`: the task definition `RUN_DIR/run.json` recorded, as it is there (`null` when there
   is none). InferPilot holds it against `task_def` for what is measured (the mode, the model, the
   workload, the scripts, `harness`, `apply_prs`, `held_out`, `guards`,
   `sweep`, `tune`, and the gate
   the task asked for, G3, the workload stress test: `stress`): a run
   that would measure otherwise is a run of its own. A path, like any other string, is compared as
   written, since the run uses it as given: a space at its end is part of a file's name; what the file
   at it holds, Setup held against the run's copy before its smoke (step 1 there). What a
   `workload` holds is compared as it is there, a number also where it is written as its digits:
   `"false"` is no empty value in it, and a list of one is not its item. `harness` is
   compared as its lines render (a flag
   `false` is `0`, not an unset line; a line set to nothing is not an unset one either: an empty
   `REASONING_EFFORT` sends none, an unset one its default). The `task` and the `goal` stay the ones
   `run.json` has, whatever this run was given, and a run that had no goal has none now: the goal names
   data sets and guard workloads the run's Verify and Performance ran, and the task what its spec and
   its design, or its analysis, are about. A `run.json` without its `task` lost it, as every run has one: return
   the definition as it is there, never with the task you were given in its place, and the resume
   stops.
3. `perf_required`: whether the run's Performance phase was to judge a claim the run stated (a
   `feature` whose spec or design states one, a `perf` plan's gain);
   `perf_claim`: that claim, word for
   word from the row its phase wrote it in: the *performance claim* row of
   `feature_spec.md`, the *claim* row of the Plan in `perf_analysis.md`. A row that
   says `none` is no claim: empty for it, and empty where the record has no such row, never the claim
   as the rest of the record words it (a run that was to judge one then stops). `perf_cost`
   (`feature`): `true` when that claim is a cost the
   user stated, which stays the claim on InferPilot's client, and `false` when it is not, as the row
   under the claim in `RUN_DIR/feature_spec.md` says (*the claim is a cost the user stated*: `yes` or
   `no`). `null` when the spec has no such row, or the row says neither: never `false` for it, since a
   cost taken for a gain is judged on InferPilot's client as no slowdown at all, a stricter claim than
   the run had (the resume of a feature with a claim then stops). `false`
   for a `perf` run (always say which: a claim not said to be a cost is a gain, which
   is never claimed on InferPilot's client). A `feature` that states no claim
   is judged all the same, as no slower than the baseline
   (`validation_doctrine.md`, *G5 for a feature*): InferPilot gives that claim, and there is none to
   restore.
4. The paths later phases read, those that exist:
   `spec_path`, `design_path` (`feature`: the acceptance matrix and the test plan Verify reads),
   `analysis_path` (`perf`: `perf_analysis.md`, whose plan names the gates Verify runs and whose path
   check Performance holds both arms to). A `feature` without its
   spec or its design, or a `perf` run without its analysis, stops.
5. `known_issues` and `handoffs`, as the report wrote them to `RUN_DIR/known_issues.json` and
   `RUN_DIR/handoffs.json`: `[]` for a file that holds an empty list, `null` for one that is missing or
   does not parse, which stops the resume. Verify judges a failure the baseline shares by the first, and
   an integrated kernel is reverted to its `commit` by the second. Give every entry as the file has it,
   never leaving one out and never completing one: a hand-off without its `id`, or an integrated one
   without the package and the commit that integrated it (`integrated_wp`, `commit`), stops the
   resume, since without that commit a kernel that fails Verify would not be reverted. `run_state`, as
   the report wrote it
   to `RUN_DIR/run_state.json`, in the same way: the object the file holds, as it is there (`{}` for an
   empty one), and `null` for a file that is missing or does not parse. It says that the run's Verify
   ended without a result (`verify_unfinished: true`), which the report of such a run was given, and
   of no other: a file that does not say so stops the resume. A run whose Verify had a result has
   nothing to run again on that commit, and one that never reached Verify has phases ahead of it
   that a resume would skip (Kernel, for a `feature` stopped after Implement). With that word the
   file says which calls of the run timed out (`timed_out_calls`, `[]` for none) and whether the
   run's processes carry a runner's tag (`run_tagged`). A call that timed out is not cancelled, and
   only by that tag does a later run see whether its agent has ended (Setup, step 1): a run with
   such a call and no tag is not resumed, nor is an untagged one whose file does not say which calls
   timed out.
   Take none of it from another record, and add nothing to it: a
   key the file does not have is left out, never given as `null`.
6. `design_auto_approved` (`feature`): `true` when the run's Design went on to Implement without a
   human's approval (its report says so, its Design phase `auto_approved`); `false` otherwise and in
   the other modes.

Write nothing of this to the ledger: the report of a resumed run that went on records the resume there
(PHASE=report), once InferPilot has accepted it.

Return:

```json
{"head_ok": true, "head": "<sha>", "verified_work_packages": [{"wp": "WP1", "commit": "<sha>", "evidence": "/abs/RUN_DIR/logs/unit_WP1.log"}],
 "known_issues": [], "handoffs": [], "run_state": {"verify_unfinished": true, "timed_out_calls": [], "run_tagged": true},
 "task_definition": {"mode": "feature", "task": "<as run.json has it>"},
 "perf_required": true, "perf_claim": "<the claim, as its row has it>",
 "perf_cost": false, "design_auto_approved": false,
 "spec_path": "/abs/RUN_DIR/feature_spec.md", "design_path": "/abs/RUN_DIR/design.md", "notes": ""}
```

## PHASE=spec (feature)

1. Identify the source of truth (upstream PR, design or paper) and its commit; list unmerged
   dependencies and the commits to cherry-pick. Write down the scenarios it reports: data sets, input
   and output lengths, concurrency, sampling, thinking on or off, hardware and its numbers. Check
   `RUN_DIR/feature_params.json` (Setup) against them: a value it lacks or got wrong is fixed there, and
   what Setup rendered and measured with it is rendered and measured again (Setup steps 3 and 4) before
   anything else. **A port is measured on the source's own scenarios, with the user's server and
   client.** Its claim is a gain beyond the noise band there, with the source's numbers beside it for
   reference: the hardware differs, and so may the size of the gain. The feature's own metric, which the
   hardware does not change (accept length for speculative decoding), stays within a tolerance of the
   source's that the spec names. It is a G1 criterion (`validation_doctrine.md`): the spec gives the
   source's value and the source's prompt set and settings for it, and the test of the work package
   that completes the feature's path judges it there, not G2 on its data sets. With no value to compare
   with (the source reports none, and no reference implementation runs on its prompts), it is no
   criterion: the spec says so and names no tolerance, and the metric is reported.
   - **The user's workload, or a question.** When the source claims a gain, `goal` neither names the
     task's own workload nor drops the claim, and the task's `client_script` does not run the source's
     scenarios (it runs others, or it is InferPilot's template on the task's own workload), return
     `workload_gap`: what the source measured, what the task's client runs, what is missing. The run
     then stops and asks the user; nothing is built on a workload the user did not give. A client of
     InferPilot's for the source's scenarios is only a fallback the user may take: `perf.sh` at those
     scenarios (`python3 <inferpilot_dir>/scripts/harness.py
     render --out RUN_DIR/scripts --scripts perf --name fallback_client --task '<harness>' --feature
     RUN_DIR/feature_params.json` writes `RUN_DIR/scripts/fallback_client.sh`), or, when its parameters
     cannot express them, one you write there. Return it as `fallback_client`. It need not reproduce the
     source's numbers, so the source's gain is never the claim on it: G5 judges there only that the
     feature is no slower than the baseline. Once the user takes it (`client_script`), there is no gap
     to return.
   - **Without a claimed gain there is no gap.** A source that claims none, or a `goal` that drops
     the claim, leaves G5 one thing to show on the task's client: that the feature is no slower than
     the baseline (`validation_doctrine.md`, *G5 for a feature*). The spec names the scenarios that
     client runs, as it names the source's.
   - **Out of scope by default.** A scenario the source did not consider, the task's own workload
     included, is not measured unless `goal` names it; it goes under Non-goals with the reason (the
     PARD-2 port: vLLM's PR measured 256-token answers at concurrency 1 and its drafts were trained on
     1k-token sequences, so 8k/1k is no target). Read the documented range of every model the feature
     uses (model cards and configs: the context a draft model was trained at,
     `max_position_embeddings`, the checkpoint's precision) for that reason, in the Feasibility section.
2. Select feature skills: `python3 <inferpilot_dir>/scripts/find_skill.py "<task title, request, goal>"`
   lists the candidates by tag; keep those whose `match` fits (`feature_skills/README.md`) and read a
   matching skill in full. A near match is the start of a port, not a plan to reuse blindly.
3. Fill `RUN_DIR/feature_spec.md` (`templates/feature_spec.md`); `goal`, when set, is the user's own
   statement of done and the acceptance criteria must cover it. Sections: target, user-visible switch, goal,
   acceptance criteria per gate with a named suite and a threshold relative to the same-pattern
   baseline, non-goals, unsupported combinations (each with a startup rejection), constraints, time-box.
4. `perf_claim`: the measurable performance benefit the feature promises (workload, budget, metric,
   size), or empty when it claims none. G5 runs either way (`validation_doctrine.md`, *G5 for a
   feature*): an empty claim is judged as no slower than the baseline beyond the noise band, on the
   run's client. A cost the user states in the request or `goal` is the claim instead, as a bound (`at
   most 5% below the baseline's output tok/s`), returned with `perf_cost: true`; never state one
   yourself. It stays the claim on InferPilot's client: only a gain of the source's is never claimed
   there. Performance is measured on the task's workload and the guard workloads its `goal` names,
   nothing more by default: with `guards` on, add guard workloads of your own (`perf_evaluation.md`
   §2); with `sweep` on, points beyond the workload's own (more concurrencies or lengths,
   `acceptance.md` §1); with `held_out` on, the claim also names its held-out operating point
   (`perf_evaluation.md` §3), fixed here with the workload. For a port, the claim is step 1's. Write
   `perf_claim` word for word in the spec's *performance claim* row (`none` when the feature claims
   none), and in the row under it whether it is a cost the user stated: Design copies them from there,
   and so does a run resumed from Verify.
5. Accuracy: the sets Setup measured, from `goal` (`acceptance.md` §1.1: gsm8k 1319, and gpqa_diamond
   and simple_qa when `goal` says the change may lose accuracy), each once per arm, at most 1 point below
   the baseline, with no token-level comparison (`validation_doctrine.md`, G2). Performance: one
   A/B round on the task's workload (`perf_evaluation.md` §3). A result that misses is reproduced at
   most twice and judged on the median. The feature's knobs take the values of the target PR or design;
   only with `tune` on are they chosen by measurement (`perf_evaluation.md` §3).
6. Workload stress: G3 is a criterion only with `stress` on (`validation_doctrine.md`: the run's
   `client_script`, on long prompts, run back to back for more than 48 hours). With the field off,
   G3's row says `not run: not asked` and is no criterion; never add it from the kind of change, nor
   from `goal`. G3's row names the workload it keeps up, the task's at its highest concurrency, with
   the prompt and answer lengths the client runs, and says so when the feature does not engage on
   it: G3 then shows the server's stability, not the feature's long-context path. It is one test:
   the row names no long-context test beside it.

Return:

```json
{"spec_path": "/abs/RUN_DIR/feature_spec.md", "gates_measurable": true,
 "perf_claim": "+20% output tok/s vs HiCache-only at equal HBM, 32 x 30k tokens, c32 | ''",
 "perf_cost": false,
 "skill": "hisparse-v2 (validated) | ''", "notes": "<anything not measurable and why>",
 "workload_gap": "<what the source measured, what the task's client runs, what is missing> | ''",
 "fallback_client": "/abs/RUN_DIR/scripts/fallback_client.sh | ''"}
```

`gates_measurable` is true only when every acceptance criterion names a suite and a threshold. The
feature's own metric with no value to compare it with is reported, and is not a criterion.

## PHASE=report (every mode, every outcome)

Inputs include `status`, `stopped_at`, `phases`, `handoffs`, `run_state`, `attention`,
`timed_out_calls` (the calls of this run that timed out, where any did), `left_running` (the gates
and rounds of this run that returned without a result, or could not stop what they started, and may
have left servers or suites running, where any did), for a scan
`share_daily_report`, `dashboard_outdated` and `long_corrected`, and every artifact path produced so far.

- `attention` lists state a human must clean up first (a rollback that left the worktree unclean).
  When it is not empty, open the report with it: what is left, where, and the command that cleans it.
- `scan`: when `RUN_DIR/skills.json` lists framework skills that are missing or not indexed, add them
  to the report as index maintenance for the curator.
- `scan` with `long_corrected` not empty: the dispatcher left these tasks unmarked although their GPU
  hours make them `long` (`knowledge/dispatch.md` §6), and InferPilot offers them as long. Before
  anything is shared, mark each one long in `RUN_DIR/task_queue.md`, `RUN_DIR/queue.json` and
  `RUN_DIR/daily_report.md`, so the files say what the tasks to start say.
- `scan` with `dashboard_outdated` true: no model support dashboard was made, because the last report
  was written with a newer table of it than this checkout of InferPilot has (`scripts/model_support.py
  refresh` stops there). The daily report has none, so share nothing, and do not write one into it:
  there is no `RUN_DIR/model_support.json` to write it from, and a report without it, or with this
  checkout's smaller table, would take the place of the one the next scan goes on from. Open the
  report with it and with what puts it right: update the InferPilot checkout (`git -C <inferpilot_dir>
  pull`), then scan again. `daily_report_url` stays empty.
- `scan` with `share_daily_report` true (its Dispatch passed): share the daily report as an issue in
  InferPilot's repository (the origin of the InferPilot checkout):
  `python3 <inferpilot_dir>/scripts/share_daily_report.py RUN_DIR/daily_report.md`. It checks the report
  once more (exit 3, 4 or 5: fix what it lists, then run it again; exit 7: the report lacks its model
  support dashboard, or the block was edited and does not read back: write it again with `python3
  <inferpilot_dir>/scripts/model_support.py render --state RUN_DIR/model_support.json --into
  RUN_DIR/daily_report.md`, never by hand, then run it again), then opens the issue `InferPilot daily
  report <the scan's UTC date>` with the whole file as its body (action `created`), or finds that day's
  there already (`exists`: an earlier scan or a human shared it, and this scan's report stays a file),
  and prints its URL: return it as `daily_report_url` and the action as `daily_report_action`, and open
  the report with them. Exit 2 (no `GITHUB_TOKEN`, or one that cannot open issues there, or whose
  account cannot write to the repository: an issue of such an account is no report to the next scan) or
  1: nothing was posted and `daily_report_url` stays empty; open the report with where the daily report
  is and how a human who can write to InferPilot's repository shares it: as an issue with that title on
  its new-issue page, unless that day's is there already, its whole file as the body, or with the same
  command once the token is set. Exit 6: GitHub did not answer the post, and its issues could not be read to tell whether it opened
  one; `daily_report_url` stays empty, and the report says so first, so a human looks there before
  sharing it.
- `scan` with `share_daily_report` false (its Dispatch failed or timed out): share nothing, since a daily
  report it left may be partial; say where it is, if there is one, and that it was not shared.
- List the intake's `assumptions` (defaults it chose, values it inferred: with `stress` read from
  the request, the words it was read from) so a human can check them, and the scripts: which were
  the task's and which were InferPilot's templates the user took (on InferPilot's client a feature's
  numbers never stand for its source's gain: G5 judged there only that it is no slower than the
  baseline), the cookbook recipe the template server followed, and each rendered parameter's value
  and source (`RUN_DIR/scripts/harness.json`), the feature's and the cookbook's with the words they
  came from.
  `harness.json` holds only what Setup rendered. Spec's fallback client, where the user took it (the
  run's `client_script` is a `fallback_client.sh`), has its own record beside it, `fallback_client.json`:
  give the lengths and the concurrency it measured with from there, or from the script itself when
  it was written by hand at Spec.
- G3 (`stress`): give its verdict with the commit it ran on and the load it kept up, the prompt and
  answer lengths and the concurrency (the verify engineer's `gates`, the ledger). It runs once in a
  run: when the branch's head is a later commit, say near the top that the code handed over has not
  been through G3, and since which commit. A G3 that failed where the baseline failed too is reported
  as failed, with the known issue. Say with it whose word turned the gate on (`stress_from`, among
  your inputs whenever `stress` is on), whether the run got as far as G3 or not: `given`, the field
  set in the call; `user`, an answer to a question of the run's; `inferred`, the intake's reading
  of the request. The last is a model's reading and not the user's word: say so in those words, so
  that whoever reads the report knows whether the user or a model's reading asked for a load of
  more than two days.
- A Design phase with the verdict `auto_approved` (`auto_approve_design`): no human approved the
  design. Say so near the top, with what the architect wanted a human to review, so the PR's reviewer
  checks it there.
- A run resumed from Verify that went on (its `phases` have Setup's `resumed` entry, which names the
  commit): append to the ledger that the run was resumed from Verify, on which commit, and why its
  Verify had had no result (the earlier report and the ledger say). PHASE=resume wrote nothing, so a
  resume InferPilot turned down has no such entry, and leaves the run directory as it found it.

- `ready_for_review`: write `RUN_DIR/validation_report.md` (`templates/validation_report.md`); every
  number points at an artifact. Its *Before pushing* section is what the human runs before pushing
  (`pr_playbook.md` §Attribution), and it stands alone: the worktree removal below takes
  `RUN_DIR/base`, the lock release frees the machine, and the checkout may be on another branch by the
  time the human runs it. It takes the machine's lock for `RUN_DIR/rerun` and checks every GPU idle
  before each arm's servers start (`scripts/run_lock.py`, `scripts/gpu_status.py --check all`). For
  each test and measurement the PR body cites, it makes each arm's tree again from its commit (the base
  commit and the branch's head; for the G2 and the G5 of a fix whose baseline was measured on another
  commit, that commit, as the ledger names it, and the fix alone where it had no baseline: the base is
  the server that does not start), runs every command of an arm (server, tests, reproduction, benchmark
  client) with that tree first on `PYTHONPATH` and checks its import (`env_hygiene.md`, *The code under
  test*), gives an arm whose change takes effect outside its tree (a package's version, an
  environment variable) that setup before its commands and the image's environment back after them,
  measures as the run did (`perf_evaluation.md` §3: the discarded warm-up, a fresh server per
  arm, the same rounds in the same order) and gives the numbers to compare with, with the run's spread.
  Then it removes the worktrees, releases the lock, and gives the PR body path and the push command.
- Any other status (`blocked`, `stopped`, `awaiting_design_review`, `triaged`, `not_reproduced`,
  `fixed_on_main`, `diagnosed`, `handed_off`, `dropped`, `queued`): write `RUN_DIR/run_report.md` with what was
  done, the evidence, where and why the run stopped, and the exact next step for a human (what to
  review, approve, post or hand over); stopped at PR, each of `leak_scan_findings` (where it is and what it
  shows) and of `pr_work_packages` (what the branch still lacks). For `fixed_on_main`, say on which code
  it fails and on which it passes, and name the fix (`fixed_by`), whichever phase named it: Classify
  for a CI job whose tests pass on main, Bisect for an issue, or the check on the latest main before
  the pull request. Where none names it, say that the change that fixed it is
  not named, and give the range it lies in: from the commit the run began on to the main the check
  ran on (`recheck.main`), or from the reporter's commit to main. That range is there only where
  the first is an ancestor of the second. Where the check says that the two diverge
  (`recheck.evidence`), or a job's commit and main do (the triage record), give no range and say
  that: the failure was a branch's, and main passing shows no fix of it. For an issue, give the
  `bisect_fixed` run that would name it; a ci task has no such run, so offer none. Stopped
  at PR, the run had verified a fix of its own before main moved: say that its branch was not
  proposed, and where it is. For a ci task whose tests passed on main at Classify (`fixed_on_main`
  or `not_reproduced` there, or `handed_off` where part of the task was not run), read its triage
  record: a change it holds as a candidate for the fix is named as one, and as not confirmed. The
  phases keep only the start of Classify's evidence, where it may be missing. A fix the record
  holds as confirmed is named too where the run handed the task over with a part not run: the
  result has no `fixed_by` then. Name a confirmed fix, from the record or from `fixed_by`, as the
  fix of the tests and lanes it was confirmed on, and of nothing else: a cluster can have been
  fixed by several changes, each for some of its tests. Where a fix is confirmed for some of them
  only (`fixed_on_main` with a `fixed_by` that says which), the run's status speaks for those
  alone: list the tests and lanes that have no confirmed fix as well, each with the candidate the
  record holds for it, or as passing on main with no change named.
  A run that reused a run directory (`resume_run_dir`) and stopped at
  Setup measured nothing: it writes `RUN_DIR/run_report_<n>.md` instead, the first `<n>` from 2 not
  taken, so that `run_report.md` stays the report of the run it resumed, which a later resume reads.
- Always list hand-offs with their status (`recorded`, `integrated`, `no_gain`, `failed`,
  `integration_failed`, `integration_held`, `rejected`, `not_integrated`) and package paths. An
  `integration_held` hand-off's unit gate has no result: its integration commit (`commit`) is still on
  the branch, unverified. An empty `commit` is one not reported, not one not made: the implementer's call
  timed out, and may have committed or still be running, so say that the branch is to be inspected once
  that call has stopped. Write `handoffs`, `known_issues` and `run_state` as given to
  `RUN_DIR/handoffs.json`, `RUN_DIR/known_issues.json` and `RUN_DIR/run_state.json`, which a run
  resumed from Verify restores: each whole and unchanged, and one you were not given as empty (`[]`
  for the two lists, `{}` for `run_state`). Each replaces the file an earlier run left there and
  takes nothing from it: `run_state` says that Verify ended without a result (`verify_unfinished`)
  only where you are given that, and on that word a run is resumed from Verify. The calls that
  timed out and whether the run's processes are tagged go with that word as given (`timed_out_calls`,
  `run_tagged`): the resume is held to them as well. A run that stopped at Setup
  writes none of them: it has none of its own, and a resumed one would empty those it was to restore. A
  `not_integrated` hand-off's back end found a gain that the run, stopped by the control file, never
  integrated: give its speedup.
  For kernel hand-offs that were only recorded, give the arguments that would run them later
  (`kernel_backend=geak` with `kernel_backend_dir`, or `kernel_backend=command` with
  `kernel_backend_command`; `knowledge/kernel_backends.md`). List reply drafts. State the timezone of
  every time.
- With `legacy_gates` (a resumed design whose spec or test plan still has criteria for the gates
  before G3: its long-context test, a row for G4): say near the top that nothing was implemented, list
  each row whole, and say what resumes the run: the criteria brought to the gates as they are, with G3
  as the workload stress test or `not run: not asked`, and approved again.
- With `unchecked` (a ci task of which a part is outside what the run answers for: tests or lanes it
  could not run on this machine, tests that fail only now and then next to ones that fail every
  time), name that part and say that the fix does not answer for it: it is handed over, to be run
  where it can be.
- List `spinoffs` with the known issues: for each, the upstream issue that tracks it or the issue draft
  a human is to file, and the definition that starts InferPilot on it; then the unconfirmed leads, each
  with what would confirm it. A spinoff with `withdrawn_draft` was written as a draft and not counted:
  rename that file to `<id>.unconfirmed.md` and say in the report that it is not to be filed. With
  `component_issue`, name the component the root cause is in and the draft a human is to file in its
  repository.
- With `existing_pr_result`, say that the run first verified that pull request, where it did not pass
  and why, and give the comment drafted for it (`comment_path`), which a human posts there. Say
  what became of the run's own fix as the status has it: only `ready_for_review` has a pull request
  to link from that comment, and the comment itself promises none. With `branch_findings`, give
  what the leak scan found on that pull request's own branch: the comment is clean, and whoever
  posts it should know what the branch it is about holds.
- Remove the baseline worktree if there is one (`git -C <framework_dir> worktree remove --force
  RUN_DIR/base`): the run directory keeps what the run found, not a copy of the code. A run that reused
  a run directory (`resume_run_dir`) and stopped at Setup leaves it where it is: it measured nothing on
  it, and a call of the run it resumes that has not ended (Setup, step 1) may be measuring on it still.
  So does a run with `timed_out_calls` or `left_running`, wherever it stopped: a call that timed out
  is not cancelled, and its agent, or a server it started, may be using the worktree now; a gate or
  a round that returned without a result may have left a baseline server running on it. Say in the
  report that `RUN_DIR/base` is left, for which call, gate or round, and that the command above
  removes it once that call's agent and what it started have stopped; a later Setup in this run
  directory reuses it only clean and at the base (step 2 there).
- Add one row to `<exp_root>/index.md`, every run's line in one place (create it with this header when
  it is missing): `| start (UTC) | mode | task | status | container | run directory |`, with the run
  directory's name and the task in a few words.
- Then hand everything this run wrote back to its owners:
  `scripts/restore_owner.sh <exp_root>` (`env_hygiene.md`).
- Last, free the machine for the next task: `python3 <inferpilot_dir>/scripts/run_lock.py release --run-dir
  RUN_DIR`. Stop the servers and processes this run started first; a run that ends leaves nothing
  running.

Return:

```json
{"report_path": "/abs/RUN_DIR/validation_report.md", "summary": "<3-5 sentences>",
 "daily_report_url": "<scan: the issue the daily report is shared in, or empty>",
 "daily_report_action": "<scan: created | exists, as share_daily_report.py printed it, or empty>"}
```
