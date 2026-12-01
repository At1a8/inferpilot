# Task definition — what InferPilot needs to start a task

The fields are `inferpilot.js`'s arguments, so a definition can be passed as it is, produced by the Intake
phase from a request in plain words (`roles/intake.md`), or taken from a scan's task queue; every role
reads the same names. Operator settings (`inferpilot_dir`, `exp_root`, budgets, `review_model`) are not part
of it.

## 1. Fields

| Field | Meaning | feature | issue | ci | perf | scan |
|---|---|---|---|---|---|---|
| `mode` | the kind of task | required | required | required | required | required |
| `task` | the source of truth: upstream PR or design URL, issue URL, CI job or tracker cluster, performance goal | required | required | required | required | — |
| `framework_dir` | the framework checkout each task works in, on its own branch from the current main (absolute path; for sglang the image's `/sgl-workspace/sglang` when not given, which the image installs sglang from) | required | required | required | required | the upstream scan reads it |
| `model_path` | the model the baseline and the gates run | required | required unless `stop_after` ends the run before a fix: the reporter's model, which G2 measures the fix on | required unless `stop_after` ends the run before a fix: the model G2 measures the fix on, the one the failing test serves when it serves one | required | — |
| `workload` | the fixed benchmark, e.g. `{"isl": 8192, "osl": 1024, "conc": 64}` | when the task measures a workload of its own; required with `client_script: template` | required with `client_script: template` | required with `client_script: template` | required | — |
| `server_script` | the user's script that starts one server for `model_path` (§1.1), or `template`: InferPilot's, after the model's sglang cookbook recipe (§1.2) | required | recommended; required with `stress` on | required with `stress` on | required | — |
| `client_script` | the user's script that runs the fixed workload against that server (§1.1), or `template`: InferPilot's, on the workload; on it a feature is judged as no slower than the baseline, never on its source's gain (§1.2) | required: G5 measures every feature | required unless `stop_after` ends the run before a fix: G5 measures the fix on it; with `stress` on, required either way | as for an issue | required | — |
| `accuracy_script` | the user's script that measures accuracy against that server (§1.1); without one, InferPilot's (§1.2) | optional | optional | — | optional | — |
| `output_script` | the user's test that compares the outputs of a model that answers no text questions (a diffusion, speech or embedding model), the fix's against the base's, in gsm8k's place (§1.1) | — | required for such a model unless `stop_after` ends the run before a fix | required for such a model unless `stop_after` ends the run before a fix | — | — |
| `text_model` | your word on what the model is, where Setup's is wrong: `true` for one that answers text questions (G2 runs gsm8k), `false` for one that answers none (G2 is the output comparison). Left out, Setup says (§1.1) | — | optional | optional | — | — |
| `harness` | values for InferPilot's templates, e.g. `{"CONTEXT_LENGTH": 8192}` (§1.2) | optional | optional | — | optional | — |
| `goal` | what done means, measurable when the mode measures | recommended | — | — | recommended | — |
| `framework` | default `sglang` | | | | | |
| `platform`, `gpu_ids`, `container` | target and environment; empty `gpu_ids` lets Setup pick free GPUs | | | | | |
| `apply_prs` | `perf`: candidate PRs to apply and A/B. `issue`, `ci`: the open fix PR the run may verify (`#<n>`), or `none`: a pull request runs its author's code on this machine, so the run applies one only when it is named here, whoever wrote it | | optional | optional | optional | |
| `sources`, `since` | what to scan, from when. A scan given neither writes the day's report, which it shares; one that leaves out `ci`, `issues` or `upstream`, or is given `since`, looks at a part of the day, and its report stays a file | | | | | optional |
| `stop_after` | stop after this phase | optional | optional | optional | optional | optional |
| `bisect_fixed` | when the reporter's code fails and main passes, find the commit that fixed it | | optional | | | |
| `reported_on` | the model and launch configuration the report puts the task's problem on (`DeepSeek-V4.1, --tp-size 8`). The result of a run that was set up for another one gives it to the run after it (`next.rerun_with`, `next.start`): with no `gpu_ids` given, Setup takes as many GPUs as that configuration needs, and writes the launch for it | | optional | | | |
| `confirm_leads` | default `false`: leads are listed with how to reproduce them; `true`: each is checked on the base commit, and those that show there are drafted as issues | optional | optional | optional | optional | |
| `resume_from`, `run_dir` | `implement`: continue after a human approved the design | optional | | | | |
| `auto_approve_design` | default `true`: a design the architect flags goes on to Implement and the report says so; `false`: it waits for a human review | optional | | | | |
| `tune` | default `false`: the feature runs at the configuration of the target PR or design; `true`: a work package chooses its knobs by measurement | optional | | | | |
| `held_out`, `guards`, `sweep` | performance checks beyond the task's workload and goal, each off by default: a held-out operating point the gain must also hold at, guard workloads of InferPilot's choosing, points beyond the workload's own | optional | optional | | optional | |
| `stress` | the workload stress test, a correctness gate beyond the default ones, off by default: `stress` runs G3 (the `client_script`, on long prompts, run back to back for more than 48 hours against the server `server_script` starts, so the task names both) | optional | optional | optional | optional | |
| `kernel_backend` with `kernel_backend_dir` or `kernel_backend_command` | where kernel hand-offs go | optional | optional | optional | optional | |

`inferpilot.js` checks the required fields (and a back end's own field) for every definition; one that
lacks something returns `needs_input` and starts nothing. The intake asks for the recommended fields
when the likely path of the task needs them.

### 1.1 Server and client scripts

A task that measures accuracy or performance brings the scripts that run its baseline, so every arm is
launched and measured the way the user runs the model, not the way an agent guessed. A script the user
gives runs unchanged, whatever the templates or the feature's source say. A user who has none may take
InferPilot's template instead (§1.2) by answering `template` when the run asks; it is not chosen for
the user, but for the server a fix is measured on (G2, G5) when the report or the job starts none
(§1.2).

- **`server_script`** starts one server in the foreground. InferPilot runs it with `PORT`,
  `HIP_VISIBLE_DEVICES`, `PYTHONPATH` (the tree under test) and `EXTRA_ARGS` (the feature's flags; empty
  for the baseline) set. The script passes `--port $PORT` and `$EXTRA_ARGS` to the server and sets
  neither `HIP_VISIBLE_DEVICES` nor `PYTHONPATH` itself.
- **`client_script`** runs the fixed workload against `PORT` and writes its logs to `OUT_DIR`. It is the
  benchmark: InferPilot runs it unchanged and never edits it. If it reads `CONCURRENCY` (a
  space-separated list), the held-out point (`held_out`) can be measured at half the concurrency.
  A feature names one as a perf task does: G5 measures every feature against the baseline with it,
  the gain it claims or, where it claims none, that it is no slower
  (`../knowledge/validation_doctrine.md`, *G5 for a feature*). So does an issue or a ci task that can
  reach a fix: G5 measures on it a fix that changes code the server runs, the fix against the base,
  and the fix is no slower (*G5 for a fix*). It is the benchmark the report or the failing test runs,
  when there is one. A task that names none is asked for it, and no template is offered; one that
  stops before its fix (`stop_after` at Triage, Reproduce, Diagnose, Classify or Bisect) needs none.
  Where the control file lifts that stop, the run asks before any code changes for what the fix
  lacks: the model, the client, and of a task that names InferPilot's client all the same, what its
  `workload` leaves out. The run that follows the answers keeps the stop where the file put it
  (`next.rerun_with` carries it): it is not run again only to stop before the fix once more.
- **`accuracy_script`**, optional, measures accuracy against the server at `API_URL`
  (`http://127.0.0.1:$PORT/v1`; `PORT` is set too) and writes its results under `RESULT_ROOT`, with
  `TAG` naming the arm. InferPilot runs it unchanged for every arm and compares its scores set by set,
  each at most 1 point below the baseline. Its results give, for each set it measures, the score, how
  many questions the set has and how many of them got an answer. InferPilot holds both arms to those
  counts: a set where a question got no answer has no score, and a set is as large for the change as
  for the baseline. A script whose results lack them is not measured with: nothing fills a count in
  from elsewhere, and the baseline fails at Setup, which says what is missing, before any change is
  made. Add them to the script's results, or leave the field out and take InferPilot's.
- **Accuracy** needs no script of the user's: InferPilot's `scripts/eval_accuracy.sh` measures gsm8k
  through evalscope, once, and the change passes at most 1 point below the baseline. A change the user
  says may lose accuracy, said in `goal`, runs gpqa_diamond and simple_qa as well; other suites or more
  runs are named there too. It runs through InferPilot's `accuracy.sh` (§1.2), which fixes the settings
  for every arm. The fix of an issue or a ci task is measured the same way when it changes code the
  server runs, which is why those tasks name a `model_path`; one that stops before its fix
  (`stop_after` at Triage, Reproduce, Diagnose, Classify or Bisect) needs none
  (`../knowledge/validation_doctrine.md`, *G2 for a fix*).
- **`output_script`** is the task's own test of the outputs of a model that answers no text
  questions (a diffusion, speech or embedding model), which gsm8k cannot be put to. It puts its
  inputs to the server at `PORT`, the same inputs with the same seeds in every run, and writes each
  output to `OUT_DIR`, a directory InferPilot makes before it starts the script. With `BASE_DIR`
  set, the directory its run on the baseline wrote to, it compares its outputs with those, says
  what it compared and by which measure, and exits non-zero when one differs by more than it
  tolerates. The test is the user's: its inputs, the seeds, the measure and the tolerance are fixed
  in it. It is G2 for the fix of an issue or a ci task on such a model: InferPilot runs it
  unchanged, once on the baseline and once on the fix, when the fix changes code the server runs
  (`../knowledge/validation_doctrine.md`, *G2 for a model that answers no text questions*). It has
  no template for one, and writes none: Setup says what the model is, and a task that can reach a
  fix without the script is asked for it then, before anything else runs. One that stops before
  its fix needs none, and a model that answers text questions is measured on gsm8k, whatever the
  task names here.
- **`text_model`** is your word on what the model is. Setup judges by the model's files and the
  command that serves it, and can take a model that answers text questions for one that does not:
  the run would then ask for a script the model needs none of, each time it is run. So the
  question for the script comes with a second one, and `text_model: true` answers it: the run
  puts gsm8k to the model and asks for no script. `false` says the opposite of a model Setup took
  for one that answers text questions. Your word stands in Setup's place until a server is up: the
  verify engineer, who launches the model, has the last word either way, and a fix on a model
  that answers no text questions still passes nothing without its comparison. Nor does a fix pass
  on your word alone: where it stands against Setup's, a round is accepted only once the verify
  engineer has said the same of the model on its server, and with gsm8k's result, which a round
  that left G2 out does not give. The word is `true` or `false`, as a boolean or as that word;
  anything else is asked about. Only you give it: what the Intake reads into a request, or a scan
  writes for a task it offers, is not taken for it.
- **The workload stress test** (G3) runs only when the task sets `stress`. It is one test, a
  long-context stress test: the `client_script` run back to back for more than 48 hours against one
  server, at the highest concurrency of the workload (`../knowledge/validation_doctrine.md`;
  `scripts/stability.sh` runs it). The user asked for the gate and says what it runs: a task with
  `stress` on names its `server_script` and its `client_script`, whatever its mode, and is asked for
  the one it lacks. No template is offered for either on G3's account. A task that sets
  `client_script: template` all the same gives the `workload` it runs, and is asked for that: the
  template's own lengths and concurrency are a load nobody chose. The workload to keep up is long
  prompts at high concurrency: the long context is the workload's own, and the result gives the
  lengths the client ran. A client that logs the prompt and answer lengths and the concurrency it
  ran lets the result give them as run; of one that does not, the result says that its logs do not
  show them, and gives what the `workload` asks for. `goal` does not turn the gate on; from a
  request in plain words, the intake sets it: a request for a stress test or for a long-context test
  asks for this gate. A run with the gate on says so in its log before anything starts, with whose
  word turned it on: the field set in the call, an answer, or the intake's reading of the request.
  That reading is a model's and not yours: `stress=false`, in the call or as an answer, runs the
  task without the gate. The result records the word (`provenance.stress`: `given`, `user` or
  `inferred`, which the run sets itself, whatever the intake's account says), and the report says
  it with G3's verdict. A task that does not set it is reported with G3 as `not run: not asked`. G3
  runs once in a run: after a later change to the code, a review's for one, it is not run again, and
  the report says which commit it ran on. With `stress` on, a Verify round asks for a limit of about
  6 days, and uses it in full only when G3 fails and the baseline runs the same test as its control.
  It gets that limit, up to 7 days: the task asked for G3, and sets no `agent_timeout_ms` to have
  it. While the run holds the machine, another task then takes it over only after 14 days without a
  write in the run directory, in place of one day. A timeout the task does give stays the limit of
  every call, this round's too: a G3 that does not fit in it stops the run at Verify, and the
  machine is taken over after twice that timeout without a write, not after 14 days.
- **Long context and stability were two gates**, G3 and G4, each with a field of its own, and are
  that one test now. There is no long-context test beside it and no G4, and the fields of the two
  gates are gone, with the script of the long-context test: a definition that still sets one is
  read without it, and `stress` alone turns the test on. A run that resumes a design approved for
  the two gates (`resume_from`) stops at Design where its spec or its test plan still has a test
  for one of them: the criteria are brought to the gates as they are and approved again. So does a
  resumed run whose approved spec or test plan has G3 as a criterion while `stress` is off: the
  approved test would be left out. With `stress` on and no such criterion, G3 runs on the run's
  word.

```bash
# server.sh
sglang serve --trust-remote-code --model-path /models/DeepSeek-V4.1-Flash --tp 4 --ep-size 4 \
  --speculative-algorithm DSPARK --speculative-dspark-block-size 5 --port "$PORT" $EXTRA_ARGS
```

```bash
# client.sh
for c in ${CONCURRENCY:-32 64 128}; do
  python3 -m sglang.benchmark.serving --port "$PORT" --dataset-name random \
    --random-input-len 8000 --random-output-len 1000 --random-range-ratio 1 --max-concurrency "$c" \
    --num-prompts $((4 * c)) --warmup-requests $((2 * c)) --flush-cache > "$OUT_DIR/bench_c$c.log" 2>&1
done
```

### 1.2 InferPilot's templates

InferPilot's templates are in `templates/harness/`. The server and the client stand in for the user's
only where the user takes them:

- `server.sh`: one sglang server after the model's recipe in the sglang cookbook (the framework
  checkout's `docs/cookbook/`, published at docs.sglang.io/cookbook) for the run's GPU and checkpoint.
  A feature or perf task runs it when the user answers `server_script: template`.
- `perf.sh`: sglang's serving benchmark on random prompts: one run per concurrency, with 4 prompts and
  2 warm-up requests per concurrent request after a flush of the prefix cache, as the client above. A
  feature or perf task runs it on the task's workload when the user answers `client_script: template`,
  and a task that takes it gives the whole of that workload, both lengths and the concurrency (in
  `workload`, or in `harness`), and is asked for what it leaves out: lengths or a concurrency of the
  template's own are a load nobody chose. A perf task's numbers on it count as on any client: the
  workload is the user's, and there is no source to reproduce. A feature's never stand for its source's
  gain, which the template need not reproduce: G5 judges on it only that the feature is no slower than
  the baseline, and the same holds when a feature takes it as Spec's fallback client for the source's
  scenarios (`../roles/director.md`, PHASE=spec). A workload its parameters cannot express needs the
  user's own client.
- `accuracy.sh`: `scripts/eval_accuracy.sh` with the run's settings for every arm. It runs unless the
  task brings an `accuracy_script`. Its defaults are `eval_accuracy.sh`'s (thinking on, 32768 tokens
  per answer); only the task or the feature's source changes them (PARD-2: thinking off). The sets it
  measures are its arguments, from `goal` (gsm8k when none), never a template parameter.

An issue or a ci task launches its server with the reporter's or the job's own command, as given, never
with a template's or the cookbook's flags. Where they start no server at all (a unit test, an import
that fails), there is no command to follow: G2 and G5 then serve the fix of a task that has a
`model_path` with `server.sh`. It is the one case in which a template runs without the user's answer,
and the report says so.

Setup renders the templates a run uses into `RUN_DIR/scripts/` with `scripts/harness.py`, which takes
each parameter from, in this order:

1. **the task**: `harness`, `workload` (`isl`, `osl` and `conc`), `model_path` and the run's GPUs;
2. **the feature's source**: the value its own tests use, with the words it comes from (vLLM PR #49406
   serves PARD-2 with `--max-model-len 4096`, so `CONTEXT_LENGTH=4096`);
3. **the cookbook**, for the server: the recipe's flags (`--tp`, `--mem-fraction-static`, ...); its
   environment and its other flags (attention backends, parsers) are run as the recipe writes them;
4. **the template's default**.

`python3 scripts/harness.py show` lists every parameter with its default and meaning, and
`RUN_DIR/scripts/harness.json` the value each one took and where it came from, which the report lists.
A rendered script holds its values: no variable of the environment changes them, but for
`CONTEXT_LENGTH` and `CONCURRENCY`, which InferPilot still sets for a launch. A recipe's setting of the
run's GPUs, port, tree or model is dropped and recorded.
On the template server, an accuracy run keeps the model's own context when the feature's cannot hold the
answers (`accuracy_server_env`); on any server, `eval_accuracy.sh` lowers `MAX_TOKENS` to what the
server's context leaves beside a question. That is the room of a short question, 2048 tokens: a task
that names a long-context set gives `CONTEXT_LENGTH` and `MAX_TOKENS` for the longest prompt of the
set (`../knowledge/acceptance.md` §1.1).

## 2. Telling the modes apart

| The request is about | Mode |
|---|---|
| bringing an upstream PR, design or paper to AMD | `feature` |
| a user's report: an issue URL, a crash, wrong output or an error on AMD | `issue` |
| a red CI job, a Failure Tracker cluster, a test failing on AMD lanes | `ci` |
| making a model faster on a workload: throughput, latency, TTFT/TPOT, idle GPU time | `perf` |
| what to work on next | `scan` |

## 3. Examples

```json
{"mode": "feature", "task": "https://github.com/sgl-project/sglang/pull/<n>",
 "goal": "the feature passes its gates on DeepSeek-V4.1 at TP4",
 "model_path": "/mnt/models/DeepSeek-V4.1-Flash", "gpu_ids": "0,1,2,3",
 "server_script": "/workspace/scripts/server.sh", "client_script": "/workspace/scripts/client.sh"}
```

```json
{"mode": "issue", "task": "https://github.com/sgl-project/sglang/issues/<n>",
 "model_path": "/mnt/models/<the reporter's model>", "stop_after": "Reproduce"}
```

```json
{"mode": "ci", "task": "Failure Tracker #<n>, cluster <signature>",
 "model_path": "/mnt/models/<the model the failing test serves>",
 "client_script": "/workspace/scripts/client.sh"}
```

```json
{"mode": "perf", "task": "DeepSeek-V4.1 decode throughput on MI355X",
 "goal": "+5% output tok/s at equal memory, guards unchanged",
 "model_path": "/mnt/models/DeepSeek-V4.1-Flash", "workload": {"isl": 8192, "osl": 1024, "conc": 64},
 "server_script": "/workspace/scripts/server.sh", "client_script": "/workspace/scripts/client.sh"}
```

```json
{"mode": "scan", "sources": ["upstream", "issues", "ci"]}
```

## 4. When something is missing

The run starts nothing and returns:

```json
{"status": "needs_input", "stopped_at": "Intake",
 "task_def": {"mode": "perf", "task": "DeepSeek-V4.1 decode throughput on MI355X"},
 "questions": [{"field": "workload", "question": "Which fixed workload should every measurement use?",
                "why": "performance numbers count only on a workload fixed before any profile is read",
                "options": [], "default": "{\"isl\": 8192, \"osl\": 1024, \"conc\": 64}"}],
 "next": "answer the questions, then run inferpilot.js again with the same arguments plus answers={...}"}
```

Answer, then run again with the same arguments plus `answers` (`{"workload": {"isl": 8192, ...}}`), or
with the fields set directly. Fields set in the call win over answers, answers over what the intake
inferred. `rejected` carries a `reason` and what to do instead. A run that started records the
definition it used (`task_def`) and the intake's `assumptions` in its result and report, and says
the assumptions in its log before anything starts.
