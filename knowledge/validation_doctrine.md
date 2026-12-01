# Validation doctrine — what "correct" means for a framework feature

A feature passes when every gate below that its task runs holds **relative to baseline in the same
pattern**. Absolute pass rates mean little on a low-precision serving stack: the baseline itself has a
non-zero failure rate on long-context tests, so the question is always "does the feature change the
failure rate or the failure kind beyond the measured noise?".

Which of these gates a task needs, how its acceptance criteria are written and who confirms them:
[`acceptance.md`](acceptance.md).

## Gates

| Gate | What it shows | Typical suite |
|---|---|---|
| G0 feature off | the change is inert when disabled | baseline suites on the feature branch with the switch off |
| G1 unit / oracle | each new kernel or data structure does what it claims, and a port's own metric agrees with its source's | standalone tests vs a reference implementation, each able to fail: on the parent commit when the change alters behaviour, on a copy of the change broken in one way when it keeps behaviour (`reward_hacks.md` T1); for a port with a value to compare with, the feature's own metric (accept length for speculative decoding) against the source's, on the source's prompts and settings |
| G2 accuracy | quality stays within its budget | every set at most 1 point below the baseline, once per arm (`scripts/eval_accuracy.sh`, evalscope): gsm8k (1319) by default; gpqa_diamond (198) and simple_qa (4326, LLM judge) as well when the user's request or goal says the change may lose accuracy; a set that misses its budget is reproduced at most twice and judged on the median; for the fix of a model that answers no text questions, the task's own output comparison in their place (`output_script`) |
| G3 workload stress | no crash, hang or out-of-memory under sustained load on long prompts; throughput and memory hold | when the task asks (`stress`): the task's performance test at high concurrency on long prompts, run back to back for more than 48 hours (`scripts/stability.sh`) |
| G5 performance | the claimed benefit exists on the task's workload, and a change that claims none is no slower there; the guards the task names hold | see `perf_evaluation.md`; a held-out point, more guards and sweeps only when the task asks (`held_out`, `guards`, `sweep`) |

Notes per gate:

- **G1 for a port: the feature's own metric against the source's.** A feature may have a metric of its
  own that the hardware does not change (accept length for speculative decoding): for the same models,
  prompts, sampling and draft length, a correct port gives the source's value, near-tie flips aside.
  The test of the work package that completes the feature's path measures it on the source's own prompt
  set and settings, and passes within the tolerance the spec names, above or below. A pass holds for
  the commit it was measured on: a later package, an integrated kernel or a repair can change the path
  without its own test or G2 showing it, so every Verify round measures the metric again on the commit
  it verifies (`roles/verify_engineer.md`). Where the source reports no value, the reference
  implementation run on the same prompts gives it; with neither, the spec says so and the metric is
  reported, not judged. It belongs to G1 because nothing else shows that this unit is right: with exact
  verification the target verifies every token, so a broken draft path leaves the outputs correct, G2
  passes, and only the accept length falls (PARD-2 with its draft input shifted by one position: about
  2 tokens a step instead of about 7.5). On vLLM's case of four sets the port accepts 7.52 / 8.42 /
  8.56 / 3.97 tokens a step where vLLM reports 7.72 / 8.09 / 8.72 / 4.02, on other hardware and at
  another speed-up (`feature_skills/pard2`). G2's data sets are no place for the comparison: other
  prompts give another number (6.65 on PARD-2's gsm8k test, 5-shot), which G2 records as its engagement
  number and does not judge.
- **Batch the accuracy client to what the server admits.** With `--max-running-requests 1` (or any
  small limit), the harness's default gsm8k batch queues hundreds of requests on the server; sglang
  answers a request only once it runs, and evalscope's OpenAI client gives up after 600 s, so the queue's
  tail goes unanswered and there is no score. Run both arms with `BATCH` at the server's limit
  (`templates/harness/accuracy.sh` reads it): the score is the same, the timeouts are gone (sglang
  #53652: 1319/1319 answered on each arm at batch 1).
- **gsm8k first.** gsm8k (1319) runs before every other gate, and a blocking failure ends the round: two
  days of load on a build that already fails accuracy are wasted. Other data sets run last,
  one after another, only when the goal or the matrix asks. No gate has a fixed time cap: every limit
  comes from this run's measurements of healthy runs, never from the arm that fails (an issue's or a
  failing test's baseline), and a hang is judged on progress (`roles/verify_engineer.md`). A report-only
  item that misses is reported, never investigated, and stops nothing.
- **G2 does not prove a long-context feature works.** Short prompts may never engage it (HiSparse V2
  only admits requests longer than its 5120-token reservation; GSM8K prompts are ~1k tokens). G2 is a
  regression check for the non-feature path. G3 keeps the feature path under load, where the task's
  prompts are long enough to engage it, and shows that the server holds: it judges no outputs. What
  judges the outputs of that path is an accuracy set whose prompts reach it, which the user's request
  or `goal` names (`longbench_v2`; `acceptance.md` §1.1), or G1's oracle test. Where a task has
  neither, nothing has checked those outputs, whatever G2 and G3 show.
- **G2 compares scores, not tokens.** Outputs need not match the baseline token for token: batch
  composition, kernel choice and speculative verification all flip near-ties, and chasing those flips
  costs runs without finding a defect. A token comparison is a diagnosis aid (the failure taxonomy
  below) or the subject of a determinism task, never the accuracy gate.
- **G2 is accepted on its numbers.** A sentence such as `pass 0.893 vs 0.895 (1319 q)` can stand
  over a set that was cut short, over another commit's scores, or over a percentage. So the verify
  engineer returns G2's numbers apart from its words (`g2`): for each set the score on the change
  and on the baseline as fractions, how many questions the set has and how many of them each arm
  answered, and the commits that were measured. The run holds a round it would accept to them,
  wherever gsm8k is put to the change. The commit is the one the task branch is at, which the run
  follows through every package and rollback, and not the baseline's. The baseline of a feature or
  a performance change is the one Setup measured: on the task's base, every set Setup measured,
  each with the score Setup returned, which is the one the change is judged against. A Setup that
  returns neither, or a record with an entry that is wrong, stops such a task before the work. With
  InferPilot's harness gsm8k is among the sets, and every set has all its questions: a part of a
  set is a smoke test. Every question is answered on both arms. And no set is further below its
  baseline than its budget, unless the round lists that set's gate among its failures that do not
  block: G2, or an accuracy item of the acceptance matrix (`ACC-<n>`), never another gate of the
  run or item of the matrix, whose failure says nothing of accuracy. A report-only item listed so
  is the round's own report, whatever became of its run, and stops nothing; gsm8k is never one. The
  budget is a point, or the one the user named for the set, which the round gives and the run
  record repeats. A round that gives no numbers has shown nothing, and the run stops there for a
  human. A blocking failure stands whatever the round says of the whole: it is investigated, and
  the round is not accepted. Only a fix can be without a baseline (the base does not start on this
  configuration, and no commit is known that served it): the answer says why, and the score is
  reported and not judged.
- **G2 for a fix.** The fix of an issue or of a CI failure is measured as a feature is, whatever the
  report was about, when it changes anything but tests, documentation and CI files: gsm8k (1319) on
  the fix and on the base, each once, with the run's launch script and model, the fix at most 1 point
  below the base. Every task that ends in a pull request brings its accuracy with it: the framework's
  PR template asks it of a change to outputs, and a fix on the serving path can be one without
  meaning to. A fix to tests, documentation or CI files alone changes nothing the server runs and has
  no G2: `not run: no code the server runs changed`. Of any other file nobody judges whether the
  server runs it: that judgement can be wrong, and measuring is the safe side (*What a fix changes
  decides its gates*). The fix for a model that answers no text questions (a diffusion, speech or
  embedding model), which gsm8k cannot be put to, is measured by an output comparison in its place
  (*G2 for a model that answers no text questions*). The
  reproduction or the failing test runs first, before gsm8k and before any server G2 needs, the one
  exception to *gsm8k first*: a fix that does not fix has no accuracy worth measuring. Where the base
  cannot serve the configuration because that is the failure being fixed (a crash, a server that does
  not start), it is never launched for G2, and the baseline is the last commit that served the
  configuration, measured the same way: the culprit's parent for a CI fix (`ci_triage.md` §3), the
  commit or release the report says worked for an issue. The gate and the pull request name that
  commit, and whoever measures again before the push measures against it. Where the run knows no such
  commit there is nothing to judge the fix's score against: it is reported, in the gate and in the
  pull request, and both say that it has no baseline. An issue that reports an accuracy loss is
  judged by its reproduction (`issue_repro`: the reported score comes back); G2 runs all the same, and
  its base arm shows the loss.
- **G2 for a model that answers no text questions.** gsm8k cannot be put to a diffusion, speech or
  embedding model, and a fix on its serving path can change its outputs as any other can. Its G2 is
  an output comparison: the task's own test, its `output_script`, puts the same inputs with the same
  seeds to the base and to the fix, each once, and compares what comes back, by the measure and
  within the tolerance the script fixes (the PSNR of two images, the word error rate of a
  transcript, the cosine of two embeddings). The test is the user's: InferPilot has no
  template for one, and no role writes one in its place. Setup says what the model is, and a task
  that can reach a fix on such a model without the script is asked for it then, before anything
  else runs. Setup judges by the model's files and the command that serves it, and can be wrong:
  the question comes with a second one, whether the model answers text questions after all, and
  the user's word (`text_model`) stands in Setup's place, either way. The verify engineer, who
  launches the model, has the last word, and has to say it: a round on the user's word that the
  model answers text questions is accepted only once a round has said the same of the server, and
  with gsm8k's result on it. Left out, the fix would have neither gsm8k nor a comparison behind
  it. The comparison runs on the condition gsm8k runs on for any
  other fix, by the fix's files and after the reproduction or the failing test, and against the same
  baseline: the base, or the last commit that served the configuration where the base cannot. Where
  the failure being fixed is in these very outputs (the base's images are the black ones), the base
  is no reference either, and that last commit is; where the run knows none, the fix's outputs are
  kept and reported, not judged. An output that differs by more than the script tolerates is a
  blocking failure, and so is a run that compared nothing. A round is accepted only on the
  comparison's result, a pass or outputs kept where there is no baseline: never on a G2 that did not
  run, with the script named or without. No known issue excuses a difference the comparison reports:
  where the base differs from itself as much, the script cannot tell the fix from noise, and that is
  a human's to settle, with the script. Each run of the fix writes to a directory of its own, named
  for its commit, so that no round's outputs are read as another's. This is the one G2 that compares
  outputs (*G2 compares scores, not tokens*): InferPilot measures no score set on such a model, the
  inputs and the seeds are fixed, and what two runs of one commit still differ by is what the
  script's tolerance is for.
- **G2 for an accuracy problem in CI.** A CI failure on a score its test measures (a GSM8K threshold,
  an MMMU score), not on an error, is an accuracy problem, as a failure on a speed number is a
  performance problem (*G5 for a fix*). It is fixed when the score comes back, so the score is the
  claim. Classify records it (`accuracy_claim`: the set, the model and the value, from the last green
  run or from the threshold the test had when it last passed), and G2 measures it where it showed, with
  the failing test's own measurement, whatever the fix changes. That measurement is the base's: the
  set, the number of questions, the model and the sampling settings as the test has them before the
  fix, since a fix can change what is measured as easily as the threshold. G2 reads the score, not the
  assertion: a score below the claim is a blocking failure although the test passes, so a threshold
  moved in a test restores nothing, nor do fewer questions or another sampling. It is reported under
  its own name (`accuracy_claim`), apart from gsm8k against the base, which runs by the fix's files as
  for any fix and cannot stand in for it. No known issue excuses it: the base scores low as well, and
  that is the failure being fixed. Where the threshold or the measurement itself was wrong (a baseline
  no commit ever met, a set the test should not have used), that is a human's to say: the run stops
  with the scores of the fix, of the base and of the last green run, by the base's measurement and by
  the fix's. Both are measured whenever the fix changes the measurement, whether or not it says that
  the old one was wrong: a change that meets the claim is still a human's to accept, and is accepted
  on both scores. A fix with which the test still fails is measured all the same, both ways where it
  changes the measurement: that failure ends the round, and whoever decides next, the investigator or
  a human, decides on the scores. The pull request shows the score that fell and the score restored,
  whatever the fix changes (`pr_playbook.md` §Description).
- **gsm8k by default; three sets when the user says the change may lose accuracy.** GSM8K alone
  may not show a loss: relaxed speculative verification (FLy) left gsm8k within ±0.4pp at every
  setting while simple_qa lost up to 3pp (`feature_skills/fly-dspark`). Whether a change may lose
  accuracy is the user's to say, in the request or `goal`, before anything runs (relaxed draft
  verification, quantization, sparse attention and KV compression are the usual cases): then gsm8k,
  gpqa_diamond and simple_qa run, and without it gsm8k alone; no role infers it. Each set runs once per arm,
  at most 1 point below the baseline, with the feature's engagement number per set (accept length). A
  set that misses is reproduced at most twice, three results in all, and judged on their median, every
  run reported: one simple_qa run is good to about ±0.5pp, and a 0.6pp loss took 5 runs against 8
  baselines to separate from the noise (two runs had called it noise).
- **Harness:** evalscope for every set, through `scripts/eval_accuracy.sh`, which samples every run
  afresh (never evalscope's cache), flushes the prefix cache before each set and reads the accept length
  after it; both arms use the same settings.
- **G3 runs only when the task asks.** It is part of no task by default: its two days are spent
  only when the task sets `stress`, a field of the task definition that is off by default
  (`templates/task_definition.md`). The user sets it, or the intake does when the user's request asks
  for the gate, in whatever words: a stress test, a long-context test, a stability or soak run are
  this one test. No role infers it from the kind of change, and `goal` does not turn a gate on. A
  gate the task did not ask for is reported `not run: not asked`. A task that asked is not accepted
  without it: a round that passes gives G3's result, a pass or a failure the baseline shares, and
  the run takes no round that left the gate out.
- **G3 is one test, where there were two gates.** Long context and stability were G3 and G4, each
  with a field of its own: the task's own long-context test, repeated at several concurrencies, and
  its performance test kept up for more than 48 hours. Both ran only on request, and both put the
  task's workload to the server under stress. They are one test now, the workload stress test: long
  prompts kept up for more than 48 hours, which one field turns on, `stress`. There is no
  long-context test beside it, and no G4: the number is given to no other gate, so that a ledger, a
  report or a feature skill written before reads as it was written. The fields of the two gates are
  gone with them, and so is the script of the long-context test: a definition that still sets one
  is read without it, and `stress` alone turns the test on. A design a human approved before may
  still have criteria for those two gates: a run that resumes it (`resume_from`) and finds them in
  its spec or its test plan stops at Design, before it implements against criteria it would not
  verify, for a human to bring them to the gates as they are and approve them again.
- **A resumed run verifies what was approved, G3 too.** A run that resumes an approved design
  (`resume_from`) takes `stress` from its own arguments, and the approved spec and test plan have
  their rows for G3 from the run that wrote them. Where either has G3 as a criterion and `stress` is
  off, Verify would leave out a test a human approved, and report it as not asked: the run stops at
  Design, for a human to run it again with `stress` on, or to approve the two without the test. With
  `stress` on and no criterion in either, G3 runs on the run's word, judged as these notes have it,
  and the Design phase says so.
- **G3 is the task's performance test, run back to back for more than 48 hours.** One server, not
  restarted, under the run's performance client (the task's `client_script`, or InferPilot's `perf.sh` on
  the task's workload), one pass after another, at the highest concurrency of the task's workload:
  `scripts/stability.sh` runs it and writes one line per pass, with the client's result and the memory
  in use. It is one run, not repeated and not taken to other concurrencies, after everything else in
  its round. `perf.sh` keeps its concurrency full within a pass; the server is idle only while one pass
  ends and the next starts, and the lines show how much of the run was under load. The server, the
  client and the workload are the task's to bring: the user asked for G3, so a task with `stress` on
  that lacks its `server_script` or its `client_script` is asked for it, in any mode, and no template is
  taken for it. InferPilot's client is G3's load only where the task names it and gives the workload
  it runs, never on lengths and a concurrency of its own. The load is long prompts at high
  concurrency, on which the feature engages: concurrency 1 often passes where concurrency 8–32
  fails, since the batch-level interactions are where bugs live. The long context is the workload's
  own, and no test beside it: the result gives the prompt and answer lengths the client ran, or says
  that the client's logs do not show them. Where the feature does not engage on them, the report
  says that G3 showed the server's stability, not the feature's long-context path.
- **G3 passes on what its run shows.** The server neither crashes, hangs nor runs out of memory, no
  request fails, and nothing drifts: not the client's throughput, nor the memory in use on the run's
  GPUs or on the host. Each hour of the run has one value of throughput and one of memory: the median of
  the passes that ended in it, the first pass left out as warm-up. The median of the last 6 hours'
  values is no lower in throughput, and no higher in memory, than the median of the first 6 hours' by
  more than the range of those first 6 values. The spread of the whole run is no measure of a drift: the
  drift is inside it. Throughput against the baseline is G5's.
- **A failed G3 gets its baseline control in the same round, and stays failed.** The verify engineer
  runs the same test on the baseline, for its full length unless the baseline fails sooner, and the
  round asks for the time of both runs before it starts: no later call has two days
  (`roles/verify_engineer.md`). The control says whose the failure is, never that there was none: a
  server that did not hold the load is not reported as stable. The failure is the baseline's too only
  when the control shows the same failure at a comparable time: the same signature for a crash, a hang
  or a failed request, a drift at least as large for a drift, and not much later than the feature arm
  showed it. Hour 31 against the baseline's hour 27 is comparable; hour 1 against hour 47 is a change in
  rate, which is the change's. A control that ended another way first, or was interrupted, says nothing
  about this failure. The investigator makes the call: with `baseline_bug` it records a known issue, and
  G3 is reported as failed with that issue, without blocking the change; a failure that is the change's
  is investigated; where the two runs do not allow the call, the verdict is `inconclusive`, and the run
  stops for a human.
- **G3 runs once in a run, and its result names its commit.** A later Verify round does not run it
  again, on that commit or on a later one: after a review's change it would cost two more days, which
  the task did not ask for. The round reports the result with the commit it was measured on, and when
  the commit under test is another, says that this commit has not been through G3. Only a G3 whose
  failure was the change's is run again, on the fix.
- **G3 must be sized so the feature engages.** For a memory-tier feature that means total context
  well above the device pool (force eviction/demotion), and concurrency high enough that several engaged
  requests decode in the same batch. Log the engagement (e.g. demotion counters) and attach it. The
  sizing is the task's, in the workload its client runs: the spec says whether the feature engages on
  it, no role changes the client's prompts to make it so, and a run on which it did not engage is
  reported as the server's stability alone.
- **G0 needs a switch.** It runs where the change can be turned off: a feature, and a fix or a
  performance change behind a feature's switch. Such a fix has a baseline that runs, the base commit
  with the switch off, since its failure needs the switch on. A change without a switch, which nothing
  turns off (most issue and CI fixes, a performance change that is always on), has no G0. Where it
  takes effect the base commit fails or is slower, which `issue_repro`, `failing_test` and G5 judge.
  What it must leave alone is shown another way (next note): by the existing tests of the modules it
  touches, per work package (`roles/test_engineer.md`) and on the final commit
  (`roles/pr_engineer.md`), and by the review, which finds that it takes effect only in the case it is
  for (`roles/reviewer.md`).
- **Without a switch, a change is judged against the tree without it, never as an absolute pass.**
  That tree is a work package's parent, and the branch's base for the final commit. An existing test
  of a module the change touches that fails with the change is run again without it, with the same
  command and environment, and is unchanged only when it fails there the same way: the same test, the
  same error. One that passes there is the change's, and so is one that fails there another way (an
  assertion without the change, a crash with it). One the tree without the change cannot run at all
  because of the failure being fixed (a module that did not import) has no result there: it is run on
  the last commit that could run it, the culprit's parent for a CI fix (`ci_triage.md` §3), and
  compared with that; where the run knows no such commit, it is the change's. A server smoke is
  compared only with a baseline of a case the change is meant to keep: any baseline for a change that
  keeps behaviour (a performance change), one on a configuration outside its case for a fix. On the
  case a fix is for, the baseline is the failure, and the server is meant to behave differently with
  the fix: the package's own test, which fails without the change (G1), and the mode's gate judge
  that difference. An investigator's "feature off on the branch" control is, for such a change, the
  failing gate with the change's commits reverted (`debugging_playbook.md` §1).
- **A change to config construction: compare the built config, not only a server smoke**, in G0 when
  it has a switch and in the review when it has none. Diff `get_config(...).to_dict()` from the change
  and the parent tree for every config shape the changed code branches on (with and without the field
  it touches), not only the task's checkpoint. For a YaRN config fix on sglang #41299 the task's
  checkpoint built the same config with and without the fix, while a text config without
  `rope_parameters`, built by the same code, had `{'rope_theta': 10000.0, ...}` filled in on the parent
  and `{}` with the fix, so its effective rope_theta went from a wrongly filled-in 10000 to the text
  config's own 5e6: a correction, but a behaviour change outside the task's case, which this comparison
  would have reported and only the review's reading found. A short greedy smoke is a weak check here:
  one of three default-rope runs with identical built configs gave a different 16-token text.
- **G5 for a feature.** Every feature is measured against the baseline, whether it claims a gain or
  not. Whoever reviews a new feature asks what it does to accuracy and to speed, so its pull request
  shows both on the feature's scenarios: G2 and G5. A feature that claims a gain shows it there, beyond
  the noise band (`perf_evaluation.md`). One that claims none is no slower than the baseline beyond the
  noise band, on the run's client, by the median of its rounds. So is one measured with InferPilot's
  client (its template, or Spec's fallback for the source's scenarios), on which the source's gain is
  never the claim. A cost the user states in the request or `goal` (determinism, memory bought with
  speed) is the claim instead, on the user's client and on InferPilot's alike, and the feature loses no
  more than it; no role states one for the user.
  A feature that is slower stops the task at Performance for a human, and nothing is rolled back. So
  a feature task names its client as it names its server, and one that names none is asked for it
  (`templates/task_definition.md` §1.1).
- **G5 for a fix.** The fix of an issue or of a CI failure is measured for speed as it is for
  accuracy (*G2 for a fix*), and on the same condition: when it changes anything but tests,
  documentation and CI files. Whoever merges a fix on the serving path asks what it costs, so its
  pull request shows the fix next to the base on the task's client, with the run's launch script and
  model: no slower than the base beyond the noise band, by the median of its rounds. One diff decides
  both gates, by one line (*What a fix changes decides its gates*): a fix to tests, documentation or
  CI files alone has no G5 either, `not run: no code the server runs changed`. Where
  the base cannot serve the configuration because that is the failure being fixed, the fix is compared
  with the last commit that served it: the one G2 measured against, or, where G2 did not run, the one
  the triage record names. Only where the run knows no such
  commit are its numbers reported and not judged, and the pull request says that they have no
  baseline. So an issue or a ci task that can reach a fix names its client as it names its model, and
  one that names none is asked for it (`templates/task_definition.md` §1.1); no template is offered
  for it.
  A performance problem is measured whatever its fix changes: an issue triaged `performance`, or a
  CI failure on a number its test measures (a throughput, a latency, a speed threshold). It is fixed
  when that number comes back, so the number is the claim: the reproduction states it for an issue,
  Classify for a CI failure (`perf_claim`), and G5 measures it where it showed, on the reproduction
  or the failing test. A threshold moved in a test restores nothing, and G5 says so.
  A fix that is slower, or a number that does not come back, stops the task at Performance for a
  human, and nothing is rolled back: what a correct fix may cost is not a role's to decide.
- **What a fix changes decides its gates.** The fix's diff is read once, for G2 and for G5, by one
  line drawn by file: both gates run for every fix that changes a file other than tests,
  documentation and CI files (sglang: `test/`; `docs/`, `*.md`; `.github/`, `scripts/ci/`). That is
  what *code the server runs* means wherever a rule on a fix names it. Whether the server in fact
  runs such a file is nobody's to judge: a module under `python/` can be taken for a tool, a script
  can be one the launch path imports, and an accuracy or a speed loss let through on such a reading
  is the costly mistake. So a fix to a Dockerfile, a benchmark or tool script or a dependency file is
  measured like a fix to a model file, on gsm8k and on the task's client. On the three kinds left out
  the framework's own fixes agree: of the 23 fix pull requests merged from 2026-05-26 to 2026-11-26
  that changed only tests, documentation or CI files, none measured the server's accuracy or speed.
  A change outside the framework's code takes effect only once it is put into effect: a dependency
  declaration when what it names is installed, a Dockerfile when its image is built or the steps it
  changes are run in the container (a package it installs, an environment variable it sets, such as
  `SGLANG_USE_AITER`), a tool when it runs. So every tree runs in the environment its own files call
  for: the fix with the change in effect, the base with the image's, a parent or a mutant of a commit
  with what that tree declares. On a CI lane whose setup step installs over its image, what a tree
  calls for is what that setup puts in effect for it (`ci_triage.md` §2): the image's package is
  then no tree's, the base's included, and the triage record names the script that makes the
  lane's environment for a given tree (`RUN_DIR/lane_env.sh`). That holds for every run of the
  task: the unit test and its control at Implement, the feature-off checks, `issue_repro` or
  `failing_test`, both arms of G2 and of G5, and the command the pull request gives. The same run
  in the unchanged environment shows nothing.
  The commonest such change is a new version of a package the server runs (aiter, PyTorch, Triton,
  flashinfer), bumped or pinned: no line of the framework changes, and every kernel may.
  The environment is the arm's own wherever it can be: a variable set for the arm's processes alone,
  a package installed into a directory of the arm's (`pip install --no-deps --target
  RUN_DIR/env/<arm>`) and put first on its `PYTHONPATH`. The image's environment is then never
  changed, and a call that times out leaves nothing behind. Only a package that must replace the
  image's is installed in place, and then four things hold. The image's state and the commands that
  restore it are written first (`RUN_DIR/env_restore.sh`, the ledger). Every later launch, in this
  call or any other, checks the environment against that record before it starts: an interrupted
  call may have left the change in. The arms run one after the other, never side by side: stop every
  server, set the arm's environment, check it (the version the package reports), launch, measure,
  stop. And the image's state is put back once every process of the round has stopped, not before.
  Install what the change names and nothing else: never the framework again (`env_hygiene.md`, *The
  code under test*), never a package the change does not name. The report's commands carry the
  setup, so that whoever measures again measures the same thing.
  Only what this run's platform uses counts. A ROCm image is built from its own files (sglang:
  `python/pyproject_other.toml`, `python/pyproject_rocm.toml`, `docker/rocm.Dockerfile`): a version
  moved only in the CUDA declaration changes nothing in this run, which measures as it is and says so
  next to its numbers.
  Where the change cannot be put into effect on this machine, nothing was measured, and nothing is
  to be repaired in the code: the gate is a blocking failure of the class `environment`, `<package>
  <version> cannot be installed in this image`, and the run stops there for a human. It is not
  investigated, and no fix is planned for it.

## Failure taxonomy — classify before counting

Count each class separately; a single "correct %" hides the signal.

| Class | Looks like | Usual meaning |
|---|---|---|
| catastrophic collapse | every request in a decode batch turns into gibberish at the same step; per-token logprobs drop from ~0 to around −2 and stay there | corrupted state (KV, cache metadata, buffers) — or a pre-existing baseline bug (see `known_issues.md`) |
| mild deviation | one wrong digit in a copied key, a missed end-of-answer EOS, a near-tie token flip; the rest of the output is fine | numeric noise from low-precision paths and batch-dependent numerics |
| empty output | the first generated token is EOS | seen on baseline too; count it, do not chase it unless the rate moves |
| crash / OOM / hang | server error, `Prefill out of memory`, watchdog timeout | capacity accounting, synchronization, or a kernel fault |

How to tell them apart quickly:

- Record **per-token logprobs** (`return_logprob`) for every long-context request. Collapse is a sudden,
  persistent drop shared by the whole batch; mild deviation is one low-logprob token followed by a
  recovery.
- To locate a collapse, compare output token ids with a **reference output per prompt** (fixed seeds,
  greedy). The first divergent index, mapped onto the per-step trace, tells you which forward step went
  wrong and which requests were in that batch. This is a diagnosis, not a gate: a divergence alone
  fails nothing.
- The task metric can lie: a request that printed every key and then failed to stop (missed EOS, ran to
  `max_new_tokens`) is "correct" by key recall. Track output lengths too.

## Noise characterization

- Repeat every configuration **≥4 times** (≥6 when hunting an intermittent failure) and report the
  distribution, e.g. `27/32, 31/32, 32/32, 25/32`, not an average. G3 is the exception: one run of more
  than 48 hours.
- Use the same prompts in every configuration (fixed seed) and flush the prefix cache between runs.
- A configuration "fixes" an intermittent failure only when its failing-run rate is clearly below the
  baseline rate; one clean run after three failing runs is not evidence.
- Heavy verification (device-wide syncs after every kernel, CPU waits) changes timing and can hide a
  bug. A clean run with heavy checks on proves nothing about the run without them.
- On a small model gsm8k's own noise is larger than G2's 1-point budget. Qwen2.5-0.5B-Instruct on two
  trees whose BF16 path is the same (sglang #50386, a fix to the INT8 path only): six sampled runs spread
  0.3965-0.4284, with the two trees' medians 2.19 points apart, and greedy runs 1.51 points apart. On
  such a model measure a same-code pair of arms first, and judge the fix's gap against theirs.

## Same-pattern baseline control (the rule that would have saved the most time)

Before instrumenting any failure, reproduce **the same scheduling pattern on baseline**:

1. Describe the pattern the failing run had: how many requests were admitted at once, whether new
   requests joined while others were decoding, how full the pool was, which concurrency.
2. Recreate it on the baseline build — limit concurrency with `--max-running-requests N`, shrink the
   pool with `--max-total-tokens`, send the same prompts in the same waves.
3. Compare the failure taxonomy over repeated runs. Only a difference beyond the noise is attributable
   to the feature; a failure present on baseline goes to `known_issues.md` and the feature is judged on
   the remainder. G3 keeps its verdict even so: a failure the baseline shares does not block the change,
   and G3 is still reported as failed (*Notes per gate*). One failure is never the baseline's to keep:
   the one a fix is there to fix (an issue's reproduction, a CI failure's failing test or the score it
   must restore). The base shows it by definition, and its showing with the fix as well means that the
   fix does not fix.

Also run the **original upstream code** (an untouched checkout of the framework) when the branch carries
other people's commits, so a failure can be pinned to "framework", "dependency PR" or "this change".

## Checking the checkers

A debugging check that reports a false positive costs as much as a missed bug.

- Key per-request state by request id, not by slot index: slots are reused, and a new request whose
  first decode length happens to equal the previous occupant's last length looks like "state changed".
- Validate a new check on a known-good run before trusting it on a failing one.
- Prefer checks that count into a device tensor and are read at a coarse interval over checks that sync
  the device every step.
- A fix of several commits: run the gate on each commit in turn. A gate that already passes on the
  first does not check what the later ones add, so add a scenario that fails without them. sglang
  #49602 (the AMD nightly reporting a pass with skipped jobs): the reproduction passed on the first
  commit alone; the added scenario exits 0 ("All passed") on the parent, 0 with only a warning on the
  first commit, and 1 with the error on the last.

## Suites used on the reference stack

The `hisparse-v2` skill records concrete settings and expected numbers; in short:

- **G2:** gsm8k, all 1319 questions, once, with `scripts/eval_accuracy.sh` (its default set).
- **G3:** not yet run there under this rule (`scripts/stability.sh` on the run's performance client for
  more than 48 hours). What the skill records in its place are the earlier rules': long-context
  retrieval, NIAH single-needle and 8-needle prompts of ~30–37k tokens at concurrency 1, 8 and 16, and
  short stress runs, at least four, of 32 prompts × ~37k tokens with 8 needles at concurrency 32, with
  the same-pattern baseline control.
