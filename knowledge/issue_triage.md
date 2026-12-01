# Issue triage — from an AMD user report to a reply, a reproduction and a fix

Read this in `mode=issue` and whenever a user report is the task source. The goal is that every AMD
user report gets an answer: a reproduction conclusion, a fix PR, or a clear reason why it is not
InferPilot's to fix. On sglang in late October 2026, 20 of the 21 open P0/P1 AMD issues had no reply from
anyone but the reporter, and issues untouched for 60 days are closed automatically (see *Auto-close*).

## 1. Intake

- **In scope:** open issues whose title or labels mention AMD, ROCm, MI3xx, aiter, gfx9xx, HIP or MoRI,
  or whose body names an AMD GPU (MI3xx, MI30x / MI35x, gfx942, gfx950), plus customer requests imported
  by hand. `scripts/scan_issues.py` collects them with the linked PRs, the reply status and the projected
  auto-close date. A body match (`found_in: body`) carries up to three lines that name the GPU
  (`gpu_lines`): many only mention it, and some are AMD bugs whose title does not say so.
- **Not user issues** (list them, do not triage them): roadmaps, `[Failure Tracker]` issues (those are
  `ci_triage.md` input), internal tracking issues (AITER upgrade readiness, PR review trackers, CI plans).
- **Not AMD** although the title mentions HIP or ROCm: e.g. an NVIDIA crash whose title says that a
  workaround path is HIP-only. These are P2.

## 2. Priority

The roadmap is the AMD roadmap issue of the quarter (sglang #46462 for 2026 Q4): its frontier models
(DeepSeek-V4.1, Kimi-K3/3+, GLM-5.3, MiniMax-M3.1, Qwen3.8 Flash, Muse Spark Open), its model families
for distributed inference and speculative decoding (DeepSeek-V4/4.1, Qwen3.X, GLM-5.X, Kimi-K3.X,
MiniMax-M3.X, GPT-OSS), its features (PD disaggregation, parallelisms, speculative decoding, KV-cache
tiers, load balancing, attention and low-precision KV cache, quantization, diffusion) and its platforms
(MI30x, MI35x, MI45x, Ryzen AI Halo).

| Priority | Definition |
|---|---|
| **P0** | A roadmap model or feature crashes or loses accuracy under the **default or cookbook** configuration, directly blocking a roadmap deliverable, and no usable fix PR exists |
| **P1** | A roadmap model or feature crashes or loses accuracy under a **specific** configuration; a CI failure that blocks testing of a roadmap feature; a performance problem |
| **P2** | Not on the AMD side: main shows a similar failure and the root cause is outside AMD code; or a model or platform outside the roadmap |

Judgement calls, decided once so they are applied the same way every time:

- A roadmap deliverable that is itself an opt-in feature (e.g. DCP for GLM-5.x) counts as default when
  it fails in the feature's standard usage (e.g. `--tp-size 8 --dcp-size 8`).
- Default or cookbook is read in the cookbook, not in the report: the recipe for the model on the
  reporter's platform (sglang: `docs/cookbook/` in the task worktree) decides it. The triage record
  cites the recipe (its file and launch flags) and names what the failure needs that the recipe does not
  have; where there is no recipe for that model and platform, it says so, and the framework's defaults
  decide. sglang #48483 needs `--moe-runner-backend gluon` with EP>1; in November 2026 the GLM-5.3 recipe
  for MI355X had EP 4 and no Gluon, so P1 held, but the record said "not the default or cookbook one"
  without the recipe. A new triage of an issue named here reads the recipe again: recipes change.
- A cookbook recipe the reporter changed (e.g. multi-GPU recipe run at TP1) stays P0 until the
  original recipe is shown not to fail; if only the changed setting fails, it becomes P1.
- A default-configuration failure that already has an open fix PR is P1: the work left is to verify
  and push that PR.
- "Accuracy failure" means a measured loss (e.g. a GSM8K or needle-in-a-haystack drop). A report of a
  precision difference without a measured loss is P1 until someone measures it.
- "AMD side" means AMD-specific code paths in the framework and AMD-maintained stacks (aiter, MoRI,
  ROCm, the ROCm build of PyTorch). Generic framework code and third-party libraries (flashinfer,
  Mooncake, UCX) are not, unless the failure only occurs on AMD. A root cause outside AMD code says
  where the fix belongs, not that AMD users are unaffected. Where that code does not run on AMD (a
  CUDA-only library), they are not. Where it does (the generic serving path), the code running there is
  not yet the failure: they are affected where the failing path ran on AMD or does not depend on the
  platform, and may be where nothing has shown it there. The reply says which (`not_amd`, §4).
- Already fixed but still open, feature requests and developer-tool problems are listed with P2 and
  an action of *close*, *plan* or *hand over*.

**The priority follows what the experiments show.** Triage grades the configuration the report gives.
Where a later experiment shows the failure under a configuration the rubric grades otherwise (the
default one, where Triage had a specific one; or only a narrower one than the report's), the
investigator returns the priority that configuration has, with the rule and the experiment, and the
rest of the run goes by it, the workaround a component's defect gets (§5) included. A raise comes with
that experiment's command, and the fix is verified on it as well as on the reproduction
(`regrade_repro`): the configuration that raised the issue is one the fix has to serve. The run record
keeps both. A workaround that exists only because Diagnose raised the issue to P0 says so in its pull
request, with the reason, and the reviewer checks the experiment that reason names (`pr_engineer.md`,
`reviewer.md`). sglang #46831 (November 2026) was graded P1 as needing `--mem-fraction-static` 0.87 or
more; Diagnose ran it without the flag, at sglang's own 0.91, and it aborted the same way, which makes
it a P0.

## 3. State checks before any work

| Check | Why | How |
|---|---|---|
| Linked PRs and their state | a fix PR is not a fix: of 44 AMD bugs with a fix PR from someone else in 2026, 21 were merged by November; PRs also get closed unmerged. And a PR that cites the issue is not always its fix: it may name it as background, or be the change that caused it (sglang #43815 cites #43526 because it made the GEMM that issue reports on the default for gfx942) | PRs whose title or body cites `#<n>` or the issue URL; `scan_issues.py`, which marks `closes` on those that close it with GitHub's keywords (`Fixes #<n>`). Another is a fix only when its title or description says it fixes this issue. Search open PRs by the report's error text and distinctive names too: a fix need not cite the issue (sglang #51525 fixed the abort of #51119 and cited only an AITER issue; the triage found it by `_rocm_sdk_devel`), and is then a candidate until the reproduction confirms it |
| Replies from anyone but the reporter | an unanswered report is the first thing to fix | issue comments, excluding the reporter and bots |
| Projected auto-close date | the report disappears without a fix | see *Auto-close* |
| Partial fixes | a merged PR may fix one of two problems (e.g. the correction-bias half of a routing precision report while the router GEMM still returns bf16) | read the merged diff against every point of the report, and run the reporter's check on main for every dtype it covers: sglang #44797 fixed the fake-dispatch correction bias for fp32 biases only, and on main a bf16 bias (fp8, compressed-tensors and Quark DeepSeek checkpoints) was still replaced by the real one (#44897) |
| Fixes in the AMD dependency | the component may have fixed it after the version the framework pins: sglang #51278's run found ROCm/aiter#7613, merged ten days earlier, only at PR time, after building its own fix | the component's merged PRs and commits after the pinned version, searched by the kernel, file and error the report names |
| Tests skipped instead of fixed | a CI skip hides the problem (e.g. a nightly accuracy test skipped for an FP8 checkpoint that still loses ~10 points) | look for `skip` commits that cite the issue |

## 4. Actions

| Action | When | Output |
|---|---|---|
| `reproduce` | no usable fix exists | reproduction on the reporter's configuration, then diagnosis and a fix PR |
| `push_existing_pr` | an open fix PR exists | on the user's word (`apply_prs`): verify it on AMD hardware, rebase, add the missing test, report results on the PR; where it does not pass, the comment says so and the run fixes the failure itself |
| `close_fixed` | the fix is merged and covers every point | verification on main and a closing comment draft |
| `needs_info` | the report cannot be reproduced as written | a reply asking for the exact command, image and commit |
| `not_amd` | the root cause is outside AMD code (§2): the fix belongs to the framework's generic code or a third-party library | a reply that names that code or library and says whether AMD users are affected, from whether that code runs on AMD and, where it does, whether the failing path was shown there (or does not depend on the platform) or only may be hit; what ran on which hardware (on AMD, what ran or that nothing did; a reproduction someone else reported is named as theirs); and, where that code runs on AMD, the offer to check a fix there once there is one |
| `plan` | feature request | a dispatch entry (`dispatch.md`) and a reply with the plan or the reason |
| `duplicate` | another open issue reports the same failure | a reply that names that issue, and what this report adds to it (a configuration, a log, a second model) |

Every action ends with a **reply draft** for the issue (`templates/issue_triage.md`). Posting it is a
human decision.

**An existing fix is verified on the user's word.** Verifying a pull request runs its author's code and
tests on this machine, next to the keys the agents hold. The run applies one only on the user's word,
whoever wrote it, as for a CI failure (`ci_triage.md` §2, which says what counts as that word): the
task names the pull request (`apply_prs`), or says `none`. The triage's action (`push_existing_pr`) is
no such word. A run that can reach the fix without it stops after Triage and asks which one to verify,
or none, before anything is reproduced: asked later, the answer would cost the reproduction a second
time. A run that stops before its fix applies nothing, and is not asked. With `none` the run fixes the
problem itself, with a diagnosis, at the priority the problem has while a pull request is open for it.
The priority the triage gave holds while a pull request it lists as a fix is open and has not failed
this run's verification: another one of this repository, which the run did not verify, or one in
another repository (a component's), which the run cannot apply. Where none is left (none was open after
all, or the one verified did not pass and no other is open), the problem has the priority it has
without one. One the user declines is still open, and keeps it. A pull request the task names is looked
up and returned whether or not it fixes the problem: one the triage does not itself find to fix it
(`fixes: false`) keeps no priority, and the user is told what the triage found where the run asks which
one to verify. One pull request is verified in a run, the one the user names; the others are named in
the run record. A pull request the task names is looked up whatever the triage's action: where the
triage returns it open it is verified on that word, and where it does not, the record says why it was
not. The word covers the reproduction as well: a reporter's commit that is on no main and no release, a
pull request's head or a fork's branch, is its author's code, and that arm runs only where the user's
own word names that pull request, and does not say `none` as well.

**An existing fix that does not pass is answered, then replaced.** The run verifies an open fix PR as
it is: the reproduction is its gate, and its accuracy and speed are measured by what it changes, as for
a fix of the run's own. Where it does not pass (it no longer applies to main, its own tests fail, the
reproduction still fails, it loses accuracy or speed against the base), nothing is repaired on top of
it. The run drafts a comment for that pull request with what it measured (`RUN_DIR/pr_comment.md`, for
a human to post), takes the pull request off the task branch, and goes on to Diagnose and a fix of its
own, as for an issue nobody had opened a pull request for. That fix's pull request names the earlier
one and says in one sentence what it did not pass. A failure the baseline shares is not the pull
request's (`validation_doctrine.md`, *Same-pattern baseline control*), and a measurement that could not
be trusted decides nothing: the run stops for a human then, as for any fix.

Verified as it is means that no conflict is resolved and no fix round repairs a test of its own
that fails (`implementer.md`, `verify_only`). And only what is shown to be the pull request's
counts against it: a conflict, a gate it failed, a failure the investigator explains or one the
controls attribute to it (the baseline ran to its end and passed), a trusted measurement that is
slower on the task's client or on a guard workload. A comparison that decided nothing, a round
accepted without the score the fix must restore, a package blocked for another reason and an answer
that never came prove nothing: the run stops for a human, with no comment. Nothing is rolled back
next to a call that may still be running (one that timed out, a gate that could not stop what it
started): the comment is drafted, and the run stops. A stop named for the phase the pull request
failed in holds as well: the comment is there, the branch is back at the base, and the run's own
fix is not started. That fix has the priority the problem has without a usable fix PR (§2 makes a
default-configuration failure P1 only while one is open), unless another pull request the triage
lists as a fix is still open, since only a P0 gets a workaround here for a component's defect. The
comment promises no fix: it is written before the run knows what becomes of its own.

What the run adds on top of the pull request is the run's own, and stays apart from it: a test where
the pull request brought none, a change the review or the PR phase asked for. A failure there is
repaired there (the unit gate says `failed_in`, the investigator `in_additions`), and is never held
against the pull request; a gate that cannot say whose failure it is stops the run for a human.
The gates run again after such additions, the unit gate of each addition and Verify, and a failure
of the pull request found then is answered as one found the first time. The pull request stays on
the branch until the comment for it is drafted, which reads the branch, and is taken off with
everything else after that. Before it is, every round has to have said that it left nothing running
(`left_running`, in every unit and Verify answer; after a Verify round that is not accepted and
does not say, the verify engineer stops what is left and checks the GPUs first, and nothing is
investigated where it could not stop something, or where a GPU that was idle before the round is
in use), and after it the branch has to be at the task's base
(`base_commit`, which Setup returns): the run's own fix starts on no other commit. A measurement
that fails after the pull request passed one is not the pull request's to answer for: what changed
between the two is the run's own additions, or noise, and a human decides.

**A duplicate is answered, not worked on twice.** Two reports are one failure when the signature and
the path that fails are the same, not when the titles are alike: a second model, GPU or flag that fails
the same way is the same failure with more evidence. One of them is the original: the one the
maintainers already call so (a label, a comment), else the one opened first. Only the others are
duplicates, so that two reports are never each the other's. A run on a duplicate ends at Triage, with
the original as `duplicate_of` and a reply that names it; the original keeps its normal actions. The
failure is fixed once, in a run on the original, whose triage searches for its duplicates and takes
what they add into its record and its reproduction.

**A report with several problems is several tasks.** One issue can list more than one defect (a crash
and an accuracy loss, a hang and a speed problem, a batch of eleven): each has its own category, its
own reproduction and its own fix, and what its pull request changes decides its gates one by one. The
triage record lists them separately, each with its priority and the fix PRs that are its own. A run
takes one, the one `task` names or else the most urgent, and says which in `reason`: the run's
priority, category, action and existing fix PRs are that problem's. The reply covers every one: what
this run showed for the problem it took, and for each of the others its known state (a fix linked to
it, open or merged, or nothing yet) and that this run did not cover it. Each of them starts as a run of
its own, with the issue and the problem's name as its `task`: the run's result offers those runs
(`next.start`), each on this run's own definition and with the operator's settings this run was given.
A run that has a model takes a problem on that model and configuration: G2 and G5 measure on what
the run was set up with. A problem the report puts on another one, were it another workload alone
(32k input where the run measures 8k), is offered as a follow-up that asks for its own model,
scripts and GPUs; where the task itself names such a problem, the run stops
before Reproduce and asks for them. So it does where the task names the issue alone and no problem
of the report is on the run's model and configuration: the most urgent of all is taken then, and
the run asks for what that one is on. A task without a model, one that stops before its fix, takes
the most urgent problem of all; what it pins all the same (its GPUs, its scripts) has to fit that
problem, or the run stops before Reproduce in the same way, whether or not a less urgent problem
would fit: that one is offered as a follow-up. It is then asked for those inputs, each
of them, and not for a model: a reproduction that serves none has none to give. A task that names
no model and pins nothing was set up by Setup alone, before the run knew which problem it takes:
where the GPUs Setup chose do not fit that problem, the run stops as well and asks for the GPUs,
since Reproduce uses the ones the run is set up with and no others. The run after such a stop, and
a follow-up on another configuration, is told which one the problem is on (`reported_on`): Setup
works before Triage, and one left to choose again takes the GPUs that configuration needs, not the
same ones.

## 5. Reproduction

- Use the reporter's image, commit and command first; record them in the triage record. A commit that
  is the repository's own (on main or a release) runs as it is. One that is only on a pull request's
  branch or on a fork is its author's code, and runs only on the user's word (§4).
- Pin what you change: one change at a time, each with its log.
- Run the same-pattern baseline control from `validation_doctrine.md` before blaming a recent change;
  for long-running crashes (e.g. a segfault after about a million served tokens) define the soak test
  and its length up front.
- "Not reproduced" is a result: state the environment, the duration and the counts.
- A reproduction becomes an extra verification gate for the fix (`issue_repro`), and so does the
  experiment a raise of the priority rests on (`regrade_repro`, §2). Besides them, the
  existing tests of the modules the fix touches still pass. G0 (`validation_doctrine.md`) only when the
  fix is behind a feature's switch: most fixes have none, and on the reported configuration main fails,
  so there is nothing to turn off and no baseline to compare with.
- A fix that changes anything but tests, documentation and CI files is measured on gsm8k as well (G2
  for a fix, `validation_doctrine.md`), on the reporter's model: at most 1 point below the base, or
  below the commit or release the report says worked where the base cannot serve the configuration;
  with neither, the fix's score is reported and not judged. Record the model, and what the report says
  worked, in the triage record. For a model that answers no text questions (a diffusion, speech or
  embedding model) the task's own output comparison stands in gsm8k's place (`output_script`; *G2
  for a model that answers no text questions*).
- Such a fix is measured for speed as well (G5 for a fix, `validation_doctrine.md`), on the task's
  `client_script`: no slower than the base beyond the noise band, or than the same stand-in for a base
  that cannot serve; with neither, its numbers are reported and not judged. A `performance` issue is
  measured whatever its fix changes: the number the reproduction states comes back.
- **A pass on main supports `close_fixed` only next to a control that fails.** Run the same command in
  the same container on the tree without the fix: the fixing commit's parent, or main with only the fix
  disabled (locally, never committed) where the fix landed with the code it guards, so that no main
  commit has the bug and Bisect cannot find it (`git log -S` can). The control has to show the reported
  symptom. sglang #39441: main passed 8/8 cases; main with only the row split disabled failed 5/8 on the
  reported allocation (`torch.empty(16260, 237568)`, 14.39 GiB). An environment gap the fix PR names is a
  hypothesis to test, not a reason to stop: for sglang #51119 the triage expected the abort to need RDMA,
  and the pre-fix tree aborted without any RDMA device. A candidate fix the triage called unrelated is
  bracketed the same way: the parent of #45722 failed 2/2 with #45850's signature. Where the control
  passes as well, the bug no longer fires on this stack and main passing is no evidence: the gate then
  also checks the trigger the fix removed. sglang #46829: the uncapped `waves_per_eu=4` hand config
  compiled 3/3 on Triton 3.8 / ROCm 10.0 at the pre-fix commit, so the gate reads the `waves_per_eu`
  the config requests (exit 0 on main, 2 on the pre-fix commit).
- **Match the load before concluding.** A crash the reporter saw on one request can need queued load
  elsewhere: sglang #41299, reported on an MI350X VF for a single 32k prompt, on the reporter's commit
  and bare metal passed 6 sequential 32k prompts and crashed 3 of 3 times with 32 of them at concurrency
  16. Run the reporter's pattern and a queued one before writing "not reproduced". A capacity-pressure
  bug needs the pressure as well: shrink the pool, replay a realistic trace, and state the operating
  point. sglang #50416: at the reporter's `--swa-full-tokens-ratio 0.1`, synthetic sessions on MI355X did
  not collapse the SWA prefix hits; 0.02 under an agentic trace replay did in one run (hit rate 0.5032
  with the switch unset, 0.7957 set, same tree).
- **Check which path main takes for the reporter's command.** Main may route it away from the
  configuration the report names, so the reporter's own command passing on main proves nothing about
  that path. sglang #41152: since #45295, main turns the hybrid SWA pool off for Gemma 3 on aiter
  (`_hybrid_swa_memory_backend_disable`, logged as "Disable hybrid SWA memory for ... on the aiter
  attention backend"), so the triage's "main runs this on the hybrid pool" was wrong. Read the server
  log and the effective `server_args=` line before concluding. Then force the reported path back on
  to test it, and report both results.
- **Cover each backend, with and without speculative decoding.** A grammar or sampling bug can depend on
  both. sglang #49250 (ignore_eos requests ending when their grammar terminates): llguidance passed on
  main without speculative decoding and failed 3/3 with NGRAM, while xgrammar failed both ways. One
  backend without spec would have called llguidance unaffected.
- **A CI failure is reproduced in the CI job's environment.** A test fixture can set what the job needs
  only under CI: sglang's AMD disaggregation fixture sets `UCX_NET_DEVICES=<HCAs>:1,lo` only with
  `SGLANG_IS_IN_CI=1`, and the same main passed with it and failed with the reported `NIXL_ERR_BACKEND`
  without it (sglang #45850, KI-011). A bug in the workflow's own logic (a job's `if:`, a `${{ }}`
  expression) can be reproduced offline: render the step with GitHub's semantics and run it in bash. The
  replay is faithful only when the rendered step is byte-identical to the one in the real run's log on
  the reporter's commit (sglang #49602, run 42704398541).
- **When the reporter's image cannot run here,** run the reporter's commit from a worktree on the
  current image: one runtime for both trees isolates the framework change. An old commit may not import
  on a new image (sglang v0.5.18 on transformers 5.19: `ValueError: 'qwen3_asr' is already used by a
  Transformers config`). When that is the only error, wrap `AutoConfig.register` in the reproduction
  script so it passes `exist_ok=True`. This changes only config registration. Run main with and without
  the wrapper as a control: matching results show it leaves the outcome alone. sglang #38710 needed this:
  v0.5.19 failed, v0.5.21 and main passed, and main's control matched. That run only resolved server
  arguments; a reproduction that loads a model whose config the wrapper replaces cannot rely on it. When
  no such workaround runs, only main is tested, and the report says so. Do not swap the reporter's older
  Triton into the current image instead: Triton 3.7.0 next to torch 2.11+rocm10.0 segfaults at import
  (sglang #46829).
- **An import failure under an unwritable HOME reproduces without a mount namespace.** Where the
  container refuses `unshare -m`, run as a non-root uid (`setpriv --reuid=65534`) with a mode-555 HOME:
  the same frames fail, with Errno 13 instead of the reporter's Errno 30 (sglang #49230: main failed
  3/3, the fix passed 3/3). `env -i` strips the ROCm library paths, so torch fails first on
  `libamd_smi.so`; and the sglang package import fails first in torch's inductor cache dir, so load the
  module alone (`runpy`) or make the torch, Triton and XDG caches writable.
- **A failure decided by the request's shape needs no server to show it on main.** When the report's
  symptom comes from how the serving layer turns a request into sampling parameters (a 400 from request
  validation, a constraint silently dropped), call that function directly on the tree under test, CPU
  only, with the reporter's request fields. sglang #47167 (tools + a JSON-schema format with
  `tool_choice: "auto"`): calling `to_sampling_params` of `ChatCompletionRequest` and `ResponsesRequest`
  in `entrypoints/openai/protocol.py` for a structural-tag, an EBNF and no parser grammar showed all
  four reported behaviours on main with no model or GPU, enough to grade it `not_amd`. Such a check is
  device-independent; the reply says the end-to-end script was not rerun on AMD.
- **"Works at batch 1" can be a broadcast hiding the bug.** Copying a 1-row result into a buffer
  padded to more rows succeeds silently; 2 rows up to the padding raise. sglang #53652: on ROCm with
  AITER off, the native FP8 quant fallbacks copied an M-row result into the 17-row buffer
  `apply_fp8_linear` asks for, so M=1 passed and M=2..16 failed, not only at decode graph capture but
  in eager decode with 2..16 running requests and on 2..16-token extends. Test the boundary rows
  (1, 2, padding-1, padding, padding+1) and short prompts before calling the batch-1 configuration a
  working control.
- **Read which graph sizes main captured before comparing with the report.** sglang main caps the
  decode graph batch sizes at `--max-running-requests` (seen on main 7716b0de, 2026-11): the reporter's
  `--cuda-graph-max-bs-decode 2 --max-running-requests 1`, which crashed at capture on v0.5.21, captures
  bs [1] only on main and starts; raising `--max-running-requests` to 2 brought the capture crash back.
  The capture log line names the sizes.
- **Identify each output by the order it was produced, not by what it contains.** A property that tells
  two outputs apart on one tree can flip on another. sglang #39092 (graph capture traces mislabelled): a
  gate that took the trace with more kernel launches for the sparse (DSA) graph misjudged main, where
  the dense graph launched more (1472 against 1409), while on the reporter's commit it was the other way
  (1630 against 1735). Matching each trace's `ProfilerStep#` to the known capture order worked on both
  trees: 3 of 4 traces mislabelled on the reporter's commit, 8 of 8 correct on main.
- **A GPU fault can leave the server up with a hung scheduler.** The gate needs a per-request timeout
  and a scan of the server log for fault lines, not only a liveness check.
- **The same gfx architecture is not the same kernel.** aiter keys its tuned MoE kernels on the gfx name
  and the CU count (the first two fields of the key in the `[fused_moe] using ...` log line): MI300X logs
  `('gfx942', 304, ...)`, while an MI308X, also gfx942, has 80 CUs, so it looks up other rows of the
  tuned table and may run another kernel. Compare the selected kernel name with the reporter's log
  before calling a reproduction faithful. Record bare metal or VF too: sglang #41299 and #38849 both
  came from VFs.
- **Another ISA is not the reporter's codegen.** A report from an RDNA part (gfx11xx, gfx115x) or a
  compiler this image lacks can be cheap to try here, since the reporter's kernel script runs on any GPU.
  But a clean result on Instinct says nothing about the reporter's machine. sglang #48967 (MLA Triton
  decode NaN on gfx1151, Triton 3.6.0 / ROCm 7.13 nightly) ran 520 kernel seed-runs on gfx950 / Triton 3.8.0,
  on main and on the reporter's commit with the reporter's launch config, plus a serving arm, and all were
  clean. A repro that passes on main cannot gate a fix, so the run ends `not_reproduced`, with nothing
  verified, not even a gated open fix PR. The reply asks the reporter to rerun on current main and names
  the machine the next run needs. Say this in Triage, before Reproduce, so nobody expects a fix from
  this machine.
- **A root cause in an AMD component outside the framework** (aiter, MoRI, ROCm, the ROCm build of
  PyTorch) is that component's to fix. Show it there first: the component's own call fails without the
  framework, on the shapes and dtypes of the reproduction, or the failure is gone with that call
  replaced. The investigator then drafts the issue for the component's repository
  (`RUN_DIR/component_issue.md`): that reproduction, the versions, the GPU, counts and short log
  excerpts. A human files it. What the framework does meanwhile goes by the priority (§2):
  - **P0:** a workaround in the framework, HIP-only (`pr_playbook.md`) and the smallest that serves
    the reported configuration (another kernel, or the reference path, for the shapes that fail). It
    is a fix that changes code the server runs, so G2 and G5 measure it. Its comment and its pull
    request name the component's issue, and say what to remove once the component is fixed.
  - **P1 and P2:** no workaround. The run ends at Diagnose (`diagnosed`), and the reply gives the root
    cause, the component, and what the reporter can do meanwhile (a version that works, a flag that
    avoids the path).

  A component that changed its interface on purpose has no defect: following it is the framework's
  fix, as for any other issue.

## 6. Auto-close

sglang's `.github/workflows/close-inactive-issues.yml` runs daily (cron `0 0 * * *` UTC) and closes
every open issue whose last update is older than 60 days, adding the `inactive` label. Projected close
date = first daily run after `updated_at + 60 days`. Any comment resets the clock, but the purpose of
triage is a conclusion, not a bump.
