---
id: eagle4
title: "EAGLE-4 speculative decoding for Qwen3.8-27B through the out-of-tree eagle-harness plugin (sglang, ROCm gfx950): engine hooks for per-round verify widths and GDN tree-verify kernels, and split-KV tree verify"
kind: feature_skill
authors: [At1a8]
tags: [eagle4, eagle-4, eagle-harness, sglang#45750, sglang#53922, vllm#63028, speculative decoding, draft tree, tree verify, tree verification, cost model, speculative plugin, plugin hooks, out-of-tree plugin, verify width, split-kv verify, accept length]
match:
  framework: sglang
  framework_ref: cec500ec72          # PR head: the PR's 11 commits with main 04b4556998 (2026-11-30) merged in; validated in full on a604cf6dff (main 3cf39c1822)
  feature: eagle4_speculative_decoding
  model_arch: [qwen3_5]              # Qwen3.8-27B (Qwen3_5ForConditionalGeneration: 48 GDN and 16 attention layers) with the EAGLE-Corp/Qwen3.8-27B-EAGLE4 draft
  platforms: [rocm-gfx950]
depends_on: ["sgl-project/sglang#45750", "vllm-project/vllm#63028"]   # the closed sglang PR with the hooks' first form; the same integration on vLLM
reference_pr: "sgl-project/sglang#53922"
expects:
  accuracy: "gsm8k (1319 lines: 5 shots, 1314 questions) within 1 point of the target alone; greedy verification is exact, so gsm8k only"
  long_context: "not claimed as G3 (no needle test); decode speed after prompts of 1k to 30k tokens is part of G5"
  stability: "not claimed (no G4 run)"
  perf: "a speed-up over no speculation near the source's on its MI355X recipe (3.51x at concurrency 1, about 2.1x at 8, on the source's own engine and the full SPEED-Bench set, which this validation did not have)"
validation:
  status: validated                  # for the gates claimed below: G0 and G2. G1 in part: the plugin's contract check and tests on the PR head and each path against float32 on an earlier commit, but no standalone test of the tree kernel on the PR head, and the accept length reported, not judged. G5 is reported, not claimed: its speeds were measured next to other jobs on the node (perf_evaluation.md). G3 and G4 not run
  last_verified: "2026-11-30"
  framework_commit: "a604cf6dff (sglang main 3cf39c1822 + the PR's 11 commits) for every number not marked otherwise; the unit directories, the plugin's checks, the gsm8k test, the serve-mode speeds and the divergence sets ran again after each merge of main: 9390a7f42b (main aa1fb7030b) and the PR head cec500ec72 (main 04b4556998)"
  model: "Qwen3.8-27B (bf16) with EAGLE-Corp/Qwen3.8-27B-EAGLE4; eagle-harness 0.1.5 (b88bd4c) with its sglang adapter patched for main"
  gpu: "MI355X (gfx950) x1, TP1"
  measured:
    gsm8k_ci: "serve mode 0.951 to 0.957 at accept length 7.65 to 7.73 over 4 runs at the upstream defaults (the target alone 0.953), 0.960 and 0.961 at 7.58 and 7.60 with SGLANG_ROCM_GDN_ONLINE_MXFP4=0 (the target alone 0.961); at the upstream defaults after the merges of main, 0.956 at 7.74 on 9390a7f42b and 0.954 at 7.64 on cec500ec72 (5-shot, 1314 questions, greedy, 8 running requests; test_qwen38_27b_eagle4_eval_mi35x.py, thresholds 0.94 / 6.5)"
    speed: "reported, not a G5 result: the two arms ran at the same time, each on its own GPU, on a node whose other GPUs ran other jobs during part of it. Serve mode over no speculation on SPEED-Bench first turns (the 386 conversations with text), bf16 GDN projections, two timed passes: concurrency 1 265.2 / 265.5 against 82.4 tok/s (3.22x, accept length 4.58); concurrency 8 1231.7 / 1239.4 against 543.9 (2.27x, 3.71); concurrency 32 with graph padding 2425.1 / 2397.7 against 1207.6 measured on 359daf808d (2.0x, 3.55); on 9390a7f42b 3.24x and 2.26x; on cec500ec72 271.8 / 271.7 against 81.7 (3.33x) and 1218.3 / 1231.9 against 539.9 (2.26x, 2.28x)"
    long_context: "reported as the speeds above: one request, decode speed after a prompt of 900 / 3759 / 7863 / 16071 / 23253 / 30435 tokens: 238.3 / 244.2 / 254.1 / 219.1 / 213.6 / 209.9 tok/s against 82.7 / 81.4 / 80.6 / 80.2 / 79.1 / 78.8; with the hooks alone, before the split-KV tree verify: 252.9 / 195.1 / 166.5 / 116.7 / 101.2 / 79.8; on cec500ec72 249.5 / 277.6 / 245.2 / 223.0 / 232.2 / 246.8 against 82.0 / 81.0 / 80.3 / 80.0 / 78.6 / 78.2"
    oracle: "the plugin's contract check: every hook matches; its own tests: 1881 passed, 72 skipped, 114 failed, none of the 114 in the sglang adapter and the same 114 on every engine revision (after the merge of main 04b4556998, once a stub of the plugin's logprob test had followed main's sampling refactor: 6 more failed before that); first divergences from the server without speculation in 8 configurations: none failed the plugin's fp32 arbiter but one row, which the server without speculation shows too (KI-007)"
    feature_off: "sglang's unit directories on main 3cf39c1822 and on a604cf6dff, no test file changed: the same counts in each (layers 301 failed and 1829 passed on both, spec 542 passed and 7 failed on both), no test failing only with the PR; again at each merge: on cec500ec72 against main 04b4556998, 313 unit test files and 47 attention, GDN and Mamba kernel test files, none failing only on the PR head"
  artifact: "sglang PR #53922 (At1a8/sglang branch fangyuan/eagle4); the commit messages of b6ac402a6a, 994d0b0a15 and a604cf6dff hold the A/B and gsm8k tables; references/results.md"
role: advisory_prior
---

## When to use

- Running EAGLE-4 (github.com/eagle-hq/EAGLE-4: the `eagle-harness` plugin, a draft tree sized each round
  by a cost model) on sglang main on AMD GPUs, or keeping sglang #53922 in step with main.
- Bringing another out-of-tree speculative algorithm to sglang: the hook set (a verify width per round,
  the plugin's own GDN verify kernels, a draft-worker factory, a per-algorithm config string) and the
  method (port by the plugin's contract, trim by measurement) carry over.
- Tree verification (top-k above 1) at long context on gfx95x with any algorithm: the split-KV tree mode.
- Not for TP above 1, an FP8 KV cache or the FlashInfer backend: none was measured, and the last is
  rejected at startup.

## Source design

Three sources, none of which applies to main as it is:

- **The plugin** (`eagle-harness` 0.1.5). It registers the algorithm `EAGLE_HARNESS` through sglang's
  `sglang.srt.plugins` entry-point group. The draft (`LlamaForCausalLMEagle4`) is one layer that reads
  three hidden states of the target (`eagle_config`: layers 3, 31, 59) and ends in a low-rank candidate
  LM head. A round drafts a tree (top-k 4, depth up to 12) and verifies up to 32 of its nodes.
  `"mode": "static"` verifies the fixed shape of the flags; `"mode": "serve"` lets a cost model size
  each round, and a served policy decide per batch size whether to speculate or to decode plainly,
  from the rounds it serves (cached under `cost_cache`). Top-k 1 gives a chain.
- **Its engine contract**, `eagle_harness/sglang/hooks.py`: every sglang attribute the plugin overrides,
  calls or reads, with the parameters it expects, some marked optional. `python -m eagle_harness.compat`
  checks the installed sglang against it, and the plugin refuses to register on a mismatch.
- **The engines that have the hooks**: the plugin's fork of sglang (`eagle-hq/sglang`, Apache-2.0,
  forked from sglang `8e7601ae4a` of 2026-10-19; its ROCm branch `eagle/v0.1.0-rocm` adds a split-KV
  tree verify) and sglang #45750 (closed unmerged). vLLM #63028 is the same idea on vLLM.

The plugin and the draft weights come under the Eagle 4 Source-Available License, which is not an
open-source license. So the framework gets engine hooks only, taken from the Apache-2.0 sources above,
and the plugin stays outside the framework's tree and outside the image (Launch configuration).

## Facts about the target (sglang main `3cf39c1822`, gfx950)

- Main has `SpeculativeAlgorithm.register` and `CustomSpecAlgo`, the EAGLE V2 worker and
  `run_eagle_verify`, and none of the plugin's hooks. Since the fork point it moved what the plugin's
  adapter calls: the KV index translation (`RunnerIds`, `IterationIds`, `WindowRead`), sampling
  (`sampling_pipeline.plan_verify`, penalties in `step_penalties`), `run_eagle_verify`'s arguments,
  `draft_tp_context`, the decode graph runner (`../../frameworks/sglang/feature_dev_map.md` §8).
- Qwen3.8-27B is a hybrid: 48 Gated DeltaNet (GDN) layers and 16 attention layers (24 query heads on 4
  KV heads, head dimension 256), and multimodal: the server's warm-up sends an image.
- The decode graph runner captures one graph per batch size at one static verify width.
- Tree verify attention runs `extend_attention_fwd` under the tree mask on the Triton backend, and on
  the AITER backend too; only chains (top-k 1) have a split-KV kernel.
- `is_cuda()` is false on HIP, so a branch behind `_is_cuda` in shared code never runs here.
- On HIP, verify commits the argmax for sampled requests unless rejection sampling is on, which needs
  top-k 1: a tree always verifies greedily (`../../platforms/rocm.md`).
- `SGLANG_ROCM_GDN_ONLINE_MXFP4` is on by default (`../../known_issues.md` KI-008).
- Later main (`04b4556998`, with #42388): a chain's GDN verify on the Triton verify kernel keeps
  `(u, k, g)` tuples in place of the state snapshot of each verify token, and the engine replays the
  accepted state from them (the *lossless tuple verify*). A tree keeps the snapshots.

## Assumption table (the plugin and its engine fork → sglang main on ROCm)

| Source assumption | Holds on the target? | Consequence |
|---|---|---|
| the engine carries the contract's hooks | no | each hook the plugin needs is written on main's structures; the plugin's checker and adapter tests judge it |
| the fork's internal APIs of October | no: main moved them | the plugin's adapter asks the installed engine which name or signature it has; that patch is the plugin's, not the PR's |
| the verify width changes every round, one graph per (batch size, width) | no: one static width | `DecodeGraphVariants`: variants per batch size, keyed in `ShapeKey`, one of them a plain DECODE graph |
| FlashInfer plans each (batch size, width), with a tail-mask variant at batch size 1 | no FlashInfer on ROCm | variants only on backends that plan a replay from the forward's own shape (`supports_decode_graph_variants`); the others refuse them at startup; `flashinfer_verify_variant` dropped |
| the plugin's GDN kernels replace the verify conv and recurrence and commit the accepted state from their own records | no hook | `LinearAttnVerifyExtension`, with `commit_state` |
| the tree verify attention is fast at long context | no: the extend kernel walks the prefix serially per request and head | split-KV tree mode, from the fork's ROCm branch (its Triton stages, which the source's AMD recipe runs: FlyDSL is off there) |
| scratch sized by the request pool is small | no: main's pool has 2048 to 4096 rows, a tree takes up to 25 MB a request | tree scratch follows the batches that ran |
| KV indices are int64 | no: the AITER backend passes int32 | the kernel widens them before `slot * stride` |
| the target needs a hook to capture aux hidden states (`uses_aux_hidden_states`) | main captures them for the EAGLE-3 family, which the plugin joins (`is_eagle3()`) | hook dropped |
| the row headroom needs a hook (`req_to_token_extra_len`) | main reserves `2 * max(steps * topk, draft tokens)`, never less than the plugin's span | hook dropped |
| the relays follow `is_eagle()` | main asks a registered algorithm itself (`need_topk()`, `carries_draft_hidden_states()`, both False by default) | the plugin overrides both |
| a fused accept step with argmax-only verify output pays (one greedy request) | measured: no gain on MI355X | dropped |
| strided views of the GDN projection for the plugin's kernels | the model-side path is behind `_is_cuda` | dropped |
| sampled requests get a sampled tree (`sampling_step`) | on HIP verify commits the argmax | not ported |
| the engine refuses a multimodal request for a text-only draft | the target is multimodal and the warm-up sends an image | `supports_mm_inputs()`: refused per request (400), warm-up on text |
| the full SPEED-Bench set | the public files mask 494 of its 880 conversations | speeds on the 386 with text: not comparable to the source's digit for digit |

## Design as built (PR head: 18 engine files, +1000 / −86, and one test)

1. **Config string.** `--speculative-algorithm-config` (`arg_groups/fields/spec.py`, appended to
   `field_order.py`, a row in `server_arguments.mdx`): passed to the algorithm unparsed.
2. **Admission.** `supports_mm_inputs()` on `SpeculativeAlgorithm` and `CustomSpecAlgo`, True by
   default. Where it is False the scheduler refuses a request with media before it loads them
   (`_reject_bad_request`), and `_is_vlm_warmup_model` keeps the warm-up on text.
3. **Draft worker.** `EAGLEWorkerV2.create_draft_worker(...)` builds the `EagleDraftWorker`; a subclass
   returns its own.
4. **Graph variants.** `create_decode_graph_variants(info)` returns a `DecodeGraphVariants`
   (`runner/decode_graph_variants.py`): `capture_variants(bs)` lists `DecodeGraphVariant(label,
   num_tokens_per_req, forward_mode)`, `replay_variant(forward_batch)` names the one a step replays,
   `begin_capture` may edit the capture batch's `spec_info`. The runner keeps the variant under
   capture or replay in one attribute (`_spec_variant`), from which `_req_width` and `_forward_mode`
   follow, instead of passing it down its call chain; `ShapeKey.spec_variant` keys the graph; with
   padding, a (bucket, label) pair that was not captured runs eagerly.
5. **Backends that can.** `supports_decode_graph_variants`: Triton, the GDN backend, AITER unless MLA
   or its unified verify; `HybridLinearAttnBackend` needs both of its backends. The linear-attention
   base strides the cached verify query starts by the variant's width and copies the tree links of
   that width. Variants with ragged verify, PP above 1, the metadata glue graph or any other backend
   are a startup `ValueError`.
6. **GDN verify extension.** `create_linear_attn_verify_extension(state)` gets a
   `LinearAttnStateLayout` and returns a `LinearAttnVerifyExtension` (`linear/verify_extension.py`):
   `begin_forward(layout, in_graph=)` for every forward, the layout only for a target verify with
   tree links; `conv_update` and `recurrent_update`, each falling back to the backend's kernel on
   `None`; `commit_state`, which writes the accepted recurrent state from the extension's records, and
   the scatter then skips it (`skip_ssm`, which main has had of its own since #42388). Not built for
   ReplaySSM pools, nor for a pool that keeps tuples: there main's replay commits the state.
7. **AITER mask buffer.** `cuda_graph_custom_mask` holds a full tree mask:
   `max_num_tokens * (max_kv_len + max_num_tokens // max_bs)`.
8. **Split-KV tree verify** (`kernels/ops/attention/verify_splitkv.py`, `tree_mask=True`): the chain
   mode's per-head prefix stage, then `_verify_combine_stage2_tree`, which applies the tree mask to the
   draft-draft block. At least 256 prefix keys a split (a graph fixes the split count at its longest
   context), up to 64 nodes, scratch grown with the batches that ran and capped at 2 GiB, the outgrown
   buffers kept alive for the graphs that captured them. Triton backend: trees on gfx95x. AITER
   backend: its Triton verify path, chains included. It returns False, and the extend kernel runs, for
   attention sinks, a sliding window, a logit cap, an FP8 KV cache or a ragged batch.
9. **One test**: `test/registered/amd/accuracy/mi35x/test_qwen38_27b_eagle4_eval_mi35x.py`, registered
   `disabled` (the plugin is not in the AMD image) and skipped without `eagle_harness`.

The plugin's adapter, outside the PR: `run_eagle_verify` gets `metadata_ready_pre_pad` or
`speculative_runtime_hooks`, whichever the engine takes; penalties and watermark are read through
helpers that know both layouts; the read ids go as `runner_ids` / `plan` / `window` on main;
`draft_tp_context` gets the draft's `parallel_layout`; `begin_capture` takes no stream index; the hooks
the PR leaves out are optional capabilities; the algorithm overrides `need_topk()` and
`carries_draft_hidden_states()`. A changed file carries the notice its license asks for.

## Invariants

1. Without a registered algorithm, or with one whose two factory hooks return None, the runner is
   main's: `_spec_variant` stays None, so `_req_width` is `captured_req_width`, `_forward_mode` is
   `capture_forward_mode`, and `ShapeKey.spec_variant` is None. Shown by the unit directories.
2. A variant is no wider than the runner's static width, which sized the buffers (an assert at capture).
3. A step replays the graph of its (batch-size bucket, variant) or runs eagerly: `can_run_graph` is
   False when `replay_variant` gives None, the mode differs, or the input is not `bs * width` rows.
4. The extension sees a layout only for a target verify with tree links; `None` from it means the
   backend's kernel. `commit_state` is called only without state tracking (`mamba_track_indices`),
   and the layout allows it only with PP 1 and no extra buffer; conv windows come from the snapshots.
   The recurrent state is committed once, by `commit_state` (a tree) or by main's tuple replay (a
   chain): the scatter skips it after either (`skip_ssm=u_tuple_cache is not None or committed_ssm`).
5. The split-KV tree mode writes what `extend_attention_fwd` writes under the same mask, or nothing.
6. A request with media to a text-only algorithm gets 400 and the server keeps serving.
7. Greedy requests are verified exactly: speculation changes speed, not the score.

## Work packages

The order that paid: the contract first, correctness before speed, one long-context speed run before
calling it done, and the trim last.

| WP | Goal | Files (sglang) | Closed by |
|---|---|---|---|
| 0 | read the contract: what the plugin overrides, calls and reads; which are optional | the plugin's `hooks.py` | a table of hooks against main's code |
| 1 | config string, admission, draft-worker factory | `arg_groups/fields/spec.py`, `field_order.py`, `server_arguments.mdx`, `speculative/spec_registry.py`, `spec_info.py`, `managers/scheduler.py`, `entrypoints/http_server.py`, `speculative/eagle_worker_v2.py` | the docs coverage test; the server starts with its warm-up; an image request gets 400 |
| 2 | graph variants | `runner/decode_graph_variants.py`, `decode_cuda_graph_runner.py`, `shape_key.py`, the backends' `supports_decode_graph_variants`, `hybrid_linear_attn_backend.py` | the decode log lines say `cuda graph: True` in static and in serve mode |
| 3 | GDN verify extension | `linear/verify_extension.py`, `linear/gdn_backend.py`, `hybrid_linear_attn_backend.py` (and `skip_ssm` in `kernels/ops/mamba/mamba_state_scatter_triton.py`, until main brought the same with #42388) | serve mode at concurrency 1 is about 15% slower on the backend's own verify kernels (results) |
| 4 | the plugin's adapter on main | the plugin's `eagle_harness/sglang/` | `python -m eagle_harness.compat`; its adapter tests |
| 5 | AITER mask buffer | `layers/attention/aiter_backend.py` | 8 requests at 32 verify tokens replay |
| 6 | split-KV tree verify | `kernels/ops/attention/verify_splitkv.py`, `triton_backend.py`, `aiter_backend.py` | decode speed at 30k context (results) |
| 7 | trim: drop what the plugin does not use on main and what an A/B does not pay for | every file above | the same speeds and gates on about half the lines |
| 8 | CI accuracy test | `test/registered/amd/accuracy/mi35x/test_qwen38_27b_eagle4_eval_mi35x.py` | gsm8k and accept length at the thresholds |

## Launch configuration

The plugin is not installed: its documented install is a hash-locked set with an engine wheel and a
Torch wheel of its own, which would replace the image's. Put its checkout on `PYTHONPATH` with the
entry-point metadata sglang's loader reads (`eagle_harness.egg-info/entry_points.txt`):

```
[sglang.srt.plugins]
eagle_harness = eagle_harness.sglang.plugin:register
```

The source's MI355X recipe (`docs/quickstart-amd.md` of EAGLE-4), eight running requests.
`scripts/serve_eagle4.sh serve` runs these flags under the recipe's environment variables, with a
`cost_cache` of the launch's own added to the config string (a new directory, unless
`EAGLE4_COST_CACHE` names one):

```bash
SGLANG_USE_AITER=1 python3 -m sglang.launch_server --model-path "$MODEL" --tp-size 1 --dtype bfloat16 \
  --host 127.0.0.1 --port 30000 --trust-remote-code --attention-backend aiter --page-size 1 \
  --disable-prefill-cuda-graph --cuda-graph-backend-decode full --disable-cuda-graph-padding \
  --cuda-graph-bs-decode 1 2 3 4 5 6 7 8 --max-running-requests 8 --max-mamba-cache-size 8 \
  --mem-fraction-static 0.90 --context-length 32768 --chunked-prefill-size 8192 \
  --max-total-tokens 65536 --mamba-ssm-dtype bfloat16 --reasoning-parser qwen3 --random-seed 721 \
  --skip-server-warmup --disable-radix-cache --disable-overlap-schedule \
  --speculative-algorithm EAGLE_HARNESS --speculative-draft-model-path "$DRAFT" \
  --speculative-draft-model-quantization unquant --speculative-draft-attention-backend triton \
  --speculative-attention-mode prefill --speculative-num-steps 12 --speculative-eagle-topk 4 \
  --speculative-num-draft-tokens 32 --speculative-algorithm-config '{"mode":"serve"}'
```

- `$MODEL` and `$DRAFT` are local directories: the plugin picks its packaged MI355X cost profile from
  both `config.json` files and logs `selected packaged MI355X cost profile`. A Hub id selects none.
- Fixed tree: `'{"mode":"static"}'`. Fixed chain: `--speculative-num-steps 7 --speculative-eagle-topk 1
  --speculative-num-draft-tokens 8` with `'{"mode":"static"}'`; its GDN verify is main's, with
  tuples since #42388 (the log line `Lossless GDN tuple cache is on`).
- Serve mode on a new `cost_cache` first explores (Pitfalls): the log line
  `Served chain rates at batch key 8 ...: {0: (...), 32: (...)} -> ('decide', 32, None)` says that
  batch key speculates from then on. Warm each concurrency once before measuring.
- Of the recipe's environment only `SGLANG_USE_AITER=1` is needed: the test passed with the image's
  other `SGLANG_*` variables unset (0.9551 at 7.73). The recipe skips the server's warm-up request;
  the PR's test does not, and its server starts with it (Design as built, 2).
- Also validated: Triton target attention, the radix cache with `--mamba-radix-cache-strategy
  extra_buffer`, the overlap scheduler, graph padding with up to 32 running requests.

## Validation recipe

| Gate | Command / setup | Expected (measured) |
|---|---|---|
| G0 | sglang's unit directories `managers spec speculative model_executor layers server_args mem_cache entrypoints attention models plugins` on untouched main and on the PR head, one process per file in `spec`, no test file changed | no test fails only on the PR head; the same counts in each directory |
| G1 | `python -m eagle_harness.compat`; the plugin's own tests on the PR head; each path's logprobs against the unmodified model in float32, teacher-forced along fixed token sequences (a tool of the validation that is not in this skill: it loads the model in float32 on a GPU of its own) | `ok, every hook matches`; failures only outside the sglang adapter (114, the same list on every engine revision); the split-KV tree mode is 0.0095 from float32 on average, the extend kernel 0.0096 and the target alone 0.0092, and at no position does a path's token cost float32 more than 0.5 (`references/results.md` §5, on `359daf808d`). The tree mode has no standalone test on the PR head: those of the first version went with the trim (Do-no-harm) |
| G1, accept length | reported, not judged: the source gives none for its recipe, and its prompt set was not available | SPEED-Bench first turns, serve: 4.58 at concurrency 1, 3.71 at 8, 3.55 at 32; static tree 4.87 / 4.75; chain 3.46 / 3.26; gsm8k 5-shot at 8 running requests 7.6 to 7.7 |
| G2 | the PR's test: gsm8k, 5 shots and 1314 questions, completion API, greedy, 512 new tokens, 128 client threads; a 64-question pass first, then `/flush_cache`; the target alone with the same client | at most 1 point below the target alone (`validation.measured.gsm8k_ci`); the test's thresholds 0.94 and 6.5 |
| G5 | `scripts/bench_first_turns.py` at concurrency 1 (22 prompts, 1024 new tokens) and 8 (88 prompts, 512), one warm pass and two timed ones, against the same launch without the speculative flags; `scripts/bench_context.py` at 1k to 30k tokens | `validation.measured.speed`, `long_context`: reported, not claimed (below) |
| requests | `scripts/request_smoke.py --port <spec> --ref-port <no speculation> --image refused` (Invariant 6), both servers started with `SGLANG_ROCM_GDN_ONLINE_MXFP4=0` (KI-008): the bounds of its two logprob cases were measured there | 23 of 23 cases in each of the 7 configurations it ran on (`references/results.md` §5) |

- A diagnosis, not a gate (`../../validation_doctrine.md`, *G2 compares scores, not tokens*): the
  plugin's own acceptance compares tokens. Its `tools/greedy_parity.py run` sends 20 prompts greedily
  to a server, one at a time (for a client concurrency, put its request in a thread pool: a change to
  the plugin's file, which stays with the plugin); `compare` calls a first divergence from the server
  without speculation a near tie when that server's own top logprobs are within 0.13 there, and
  `tools/fp32_arbiter.py` settles the rest on the unmodified model in float32. Run them with
  `SGLANG_ROCM_GDN_ONLINE_MXFP4=0` (KI-008). They found no defect of the port; the one failing row took
  about 500 trials to explain (Pitfalls, KI-007).
- Engagement evidence in every gate: the `selected packaged MI355X cost profile` line, `accept len`
  above 1 with `cuda graph: True` in the decode log lines, `avg_spec_accept_length` in `/server_info`.
- G1 is claimed in part. Shown: the plugin's contract and its tests against the PR head, and each path's
  logprobs against float32 on `359daf808d`. Not shown: a standalone test of the split-KV tree mode
  against the extend kernel on the PR head (the first version had twelve, which went with the PR's other
  tests in the trim), and the accept length against the source's, which gives none for its recipe.
- G5 is reported, not claimed. `../../perf_evaluation.md` takes a speed measured next to another job as
  no evidence, and these were: the two arms ran at the same time, each on its own GPU, and other users'
  jobs ran on the node's other GPUs during part of the runs. Repeats agreed within about 2%, and the
  gain is 2x to 3x; the trim decisions below rest on speeds of the same kind. A port that claims G5
  measures its arms alone.
- G3 and G4 were not run.

## Trimming by measurement

The first version carried every hook of the fork: 33 engine files, +2125 / −152, and 18 test files.
Each optional piece was then switched off alone on that build (bf16, serve mode, tables in
`references/results.md`):

| Piece | Without it | Decision |
|---|---|---|
| fused accept step (`accept_step`) and argmax-only verify ids | 267.6 against 267.7 tok/s at concurrency 1 | dropped |
| strided GDN inputs | 268.1 against 267.7 | dropped |
| `commit_state` | 258.6: 8% more per round, 211 → 184 tok/s at 30k context | kept |
| the GDN verify extension | 226.4: 15% slower | kept |
| the GQA-packed prefix stage of the tree verify | within 2% at 8 requests, 1% faster on the concurrency-8 set, 0.5% to 8% slower at 4 requests of 4k to 30k tokens | dropped, with its switch |
| `uses_aux_hidden_states`, `req_to_token_extra_len` | no-ops on main (Assumption table) | dropped |
| `validate_request`, `flashinfer_verify_variant`, `begin_replay`, `end_metadata` | the plugin never overrides them, or nothing calls them | dropped |

The engine diff fell to 19 files, +998 / −84, at the same speeds (18 files, +1000 / −86 on the PR head:
main has since brought the state scatter's `skip_ssm` itself).

## Pitfalls

| Symptom | Cause | Fix |
|---|---|---|
| tokens differ from the server without speculation on most prompts, and that server differs from itself between concurrency 1 and 8 | GDN projections quantized to MXFP4 online by default (KI-008) | compare tokens only with `SGLANG_ROCM_GDN_ONLINE_MXFP4=0`; judge by gsm8k at the defaults |
| accept length about 1.2 and less speed than without speculation in a serve-mode server's first minute, or for a whole accuracy run | on a new `cost_cache` each batch key serves 32 speculative periods, then 32 of plain decode; a request measured on plain decode never speculates again and its batch decodes plainly until it empties, which under sustained load is never | a short pass at the gate's concurrency, let the batch drain, then `/flush_cache`, which resets the accept-length counters; a `cost_cache` of the gate's own, since the plugin's default one under the home directory keeps decisions across starts (`scripts/serve_eagle4.sh` makes a new one for each launch). The speed clients do the pass themselves: `scripts/bench_first_turns.py` by its warm pass, `scripts/bench_context.py` by a warm run at the context's own concurrency, after which it takes a measured run only where a probe run of the same requests, 64 tokens longer, shows by the server's verify-round counts that plain decode had not taken over |
| serve mode at 30k context is as fast as no speculation (79.8 against 78.5 tok/s), a chain slower above 16k | tree verify on the extend kernel: 2.06 ms a layer at 32 nodes and a 30k prefix, 16 attention layers | the split-KV tree mode (0.25 ms): 211.7 tok/s; measure long context before calling a speculative port done |
| tens of GB allocated at the first tree verify | scratch sized by `req_to_token_pool.size` as in the fork | size it by the batches that ran |
| `Memory access fault by GPU` in the split-KV prefix stage with a large KV pool | int32 `kv_indices` from the AITER backend: `slot * stride` wraps at 2^31 elements (`../../platforms/rocm.md`) | `kv_loc.to(tl.int64)` |
| replay crashes at 8 requests of 32 verify tokens on AITER | the graph's mask buffer was sized without the draft-draft block | WP 5 |
| `eagle-harness ... is disabled: sglang ... lacks N of the hooks it needs` | the plugin's contract names a hook the engine does not have | make the adapter treat it as optional, or add the hook; never edit the contract to pass |
| the plugin imports but `EAGLE_HARNESS` is unknown | a checkout on `PYTHONPATH` has no entry-point metadata | the `egg-info/entry_points.txt` above |
| no `selected packaged ... cost profile` line | the model or the draft was given as a Hub id | local directories (the PR's test resolves an id with `snapshot_download`) |
| a served chain (`"intensity":"chain_intensity"`) accepts 1.0 to 1.1 tokens a round, 69 against 79 tok/s | the packaged MI355X profile has tree cost tables only | the tree recipe, or a fixed chain (2.6x at concurrency 1) |
| concurrency-1 speed moves between 269 and 281 tok/s, and 9 or 10 of 22 prompts are one sentence | the public SPEED-Bench files mask 494 of 880 conversations with a placeholder (`../../perf_evaluation.md` §3) | the 386 conversations with text |
| one row fails the fp32 arbiter (6 prompts of 4k to 11k tokens at once, the chain: token 48 of the 11k prompt) in 8 of 221 concurrent trials, after a trim commit only | not the port: the arrival order decides how chunked prefill packs the prompts, and the server without speculation takes the other token under one of 24 orders (KI-007); the commit moved which order lands on the tie | fix the arrival order (`scripts/probe_order.py`), then measure the baseline's gap over many orders (`scripts/probe_orders.py`) before bisecting (`../../debugging_playbook.md` §5) |
| upstream unit tests fail on `AttributeError` after a hook is added | they build the runner or the server args by hand: a `SimpleNamespace` has no class-level default | read new state with a class-level default where the object is the real class (`__new__`), and not at all on a path a foreign fake drives (the profile trace tag lost its variant label for this) |
| `test_server_args_docs_coverage` fails | the new flag has no row in `server_arguments.mdx` | add the row |
| a conflict in `field_order.py` at every merge of main | `../../pr_playbook.md`, *Keeping up with main* | main's lines, then `speculative_algorithm_config` |
| a merge of main conflicts in the GDN verify (`linear/gdn_backend.py`, `hybrid_linear_attn_backend.py`, `mamba_state_scatter_triton.py`) | main's lossless tuple verify (#42388) changed the same commit of the recurrent state for chains, and added a `skip_ssm` of its own | keep both: main's tuple buffers on the engine's kernel call that the extension falls back to, `skip_ssm` after either commit, no extension on a pool that keeps tuples (Invariant 4); then the gates again, a chain among them: it now runs main's tuple verify, a 0.16 GB ring where the snapshots took 5.06 GB, at the same speed |
| after a merge of main, 6 more of the plugin's tests fail (`tests/test_sglang_logprobs.py`) | main's sampling refactor (#53649) replaced `SamplingBatchInfo.is_all_greedy` by `facts`, and a stub of those tests built the old object; the adapter itself needed no change | the stub follows main, in the plugin; G1 at every merge, not G0 alone |
| the fp32 arbiter runs out of memory, or takes a neighbour's GPU | it loads the target in float32, and HIP numbers GPUs unlike rocm-smi (`../../env_hygiene.md`) | an idle GPU, checked by its HIP number |
| `gpucore.<pid>.gpu` files in the checkout | `unit/spec/test_dflash_mla.py` aborts on main too (KI-006): 8 files, 1.4 GB, each run | delete them; never `git add -A` |
| `no GEMM solutions usable ...`, `Cost table ... clamps context ... at calibration context_stop=4096` | the plugin's GEMM table and cost profile were made on the source's stack and for short contexts | harmless; retune with the plugin's tools for more |

## Do-no-harm

- No plugin registered: every hook returns its default, no variant and no extension exist, and the
  built-in algorithms ignore `--speculative-algorithm-config`. That is the hooks' guarantee, not the
  kernels': on gfx95x one verify path changes for the built-in algorithms too (the last item).
- CUDA: the split-KV tree mode is behind `is_gfx95_supported()`; the hooks are plain Python defaults.
  FlashInfer does not support graph variants, so a plugin that asks for them there fails at startup.
- The AITER mask buffer is `max_num_tokens * (max_num_tokens // max_bs)` bytes larger for every server
  on that backend: 8 KB at 8 requests of 32 verify tokens.
- On gfx95x the split-KV tree mode also takes the verify of the built-in algorithms on the same paths
  (top-k above 1 on the Triton backend, every verify of the AITER backend's Triton path), and has no
  switch. Those were not measured, and the tree mode's unit tests went with the trim: the widest
  do-no-harm gap of the PR. Main's own tests of the chain mode, which shares the prefix stage
  (`test/registered/attention/test_verify_splitkv.py`), give 14 passed on main and on the PR head.

## Limitations and open items

- TP1, bf16, Qwen3.8-27B only. No FP8 KV cache (the tree verify falls back to the extend kernel), no
  FlashInfer wiring, no Mamba2 verify extension, no sampled tree.
- G1 is claimed in part, and G5 is not claimed: the tree kernel has no standalone test on the PR head,
  and no speed was measured alone, nor on the source's prompt set (Validation recipe). G3 and G4 were
  not run.
- The plugin needs its adapter patch to run on main, and the patch is not published with the PR: until
  the plugin follows main, the PR's test runs only where that patch is.
- Sampled requests under tree verify are close to greedy on HIP (`../../platforms/rocm.md`).
- The tree scratch is about 0.8 GiB at 8 requests of 32 verify tokens; one buffer is capped at 2 GiB.
- Main's pool holds a GDN state snapshot for each verify token of a tree: 20.25 GB at 8 running
  requests of 32 verify tokens (5.06 GB for a chain of 8 before #42388). Whether a tree needs them
  once the extension commits the state from its own records was not looked at.
- A profile trace of several variants of one batch size reuses one file name.
- The split-KV tree mode could go in a PR of its own (about 430 of the 1000 lines): without it the
  hooks still work, and long context loses its speed-up.

## Porting checklist

- The plugin's contract: for each hook, does the target's main already do it (aux hidden states, row
  headroom, relays), does the plugin override or call it at all, is it optional?
- The plugin's license, and where each ported line comes from.
- The graph runner: one static width or several; which backends plan a replay from the forward's shape.
- The model: hybrid (GDN, Mamba) or attention only; multimodal or not; the index dtype its attention
  backend hands to kernels.
- The verify attention at 30k context for the tree shape in use, in milliseconds a layer.
- The source's benchmark set and whether the public copy is complete.
- The environment defaults that change numerics (KI-008) before any token comparison.
- For each optional fast path of the source: an A/B on the target before it is kept.

## Scripts

A launcher and clients of the server it starts, with nothing of the plugin's code in them. The clients
marked * load their prompts with the plugin's `tools/greedy_parity.py`, so that they send what its own
tools send: set `EAGLE_HARNESS_TOOLS` to that directory, and `MODEL` to the target's directory for the
tokenizer. Each client prints its options with `--help`. They are the clients of the validation above
as tightened in review: argument and reply checks (a request the server aborted is no result), a
request's tokens counted from the window's start where several decode together, `ignore_eos` on the
probes that read a fixed number of tokens, the prefix cache emptied before each timed pass, measured
run, trial and repeat (the validation ran with the radix cache off, where there is no prefix to reuse),
a stream that is cut or tells an error refused, a warning where `/server_info` shows that the server
cannot run the requests at once, a probe run whose verify-round counts tell a steady state from the cost
model's own measurement.
The tightened versions ran against a stand-in server, not on the model again.

- `scripts/serve_eagle4.sh <nospec|serve|static|chain> [gpu] [port]`: the launch above (`MODEL`,
  `DRAFT`, `EAGLE_HARNESS`, optional `SGLANG_TREE` and `PYTHON`; `EAGLE4_ATTN`, `EAGLE4_MAX_BS`,
  `EAGLE4_PADDING`, `EAGLE4_RADIX`, `EAGLE4_OVERLAP`, `EAGLE4_COST_CACHE`; `DRY_RUN=1` prints the
  command). The server's output goes to stdout: give each launch a log of its own
  (`../../env_hygiene.md`, Servers). Without `[gpu]` it takes the device the caller's
  `HIP_VISIBLE_DEVICES` pins. The command it prints holds no value of a key, token, secret or
  password argument.
- `scripts/request_smoke.py`: 23 request features against a speculative server (streaming, sampling,
  logprobs, JSON schema and regex, stops and limits, penalties, logit bias, batches, `n`, a mixed
  batch, 13k and 28k prompts, an image, two turns, the prefix cache, an abort); `--ref-port` for the
  cases that compare with a server without speculation, `--only` for some of the cases.
- `scripts/bench_first_turns.py` *: tok/s and accept length on first turns at a client concurrency.
- `scripts/bench_context.py`: decode speed after a prompt of about N tokens, one request or several.
- `scripts/parity_trials.py` *: sends a set at once, again and again, and tallies where the outputs
  leave a reference run of the plugin's `greedy_parity.py`.
- `scripts/probe_order.py` *, `scripts/probe_orders.py` *: one row's token and top logprobs at a position
  under a fixed arrival order of the set; the gap between two tokens over many orders, on several
  servers.
- `scripts/common.py`: what the clients share (argument checks, the plugin's prompts and reference
  runs); not run by itself.

## Sources

- EAGLE-4: github.com/eagle-hq/EAGLE-4 at b88bd4c (eagle-harness 0.1.5; `docs/quickstart-amd.md`,
  `eagle_harness/sglang/hooks.py`, `tools/`); its engine fork eagle-hq/sglang (`eagle/v0.1.0-rocm`).
- sglang #45750 (closed 2026-11-17) and its RFC #45695; vLLM #63028.
- sglang PR #53922, branch `fangyuan/eagle4`: c398cd778e, 5d933b45cf, 8b625a5f40, 2dd2708d7f,
  c0b86ae23d (the hooks as first ported), 26c1fe2752, 359daf808d (split-KV), 0fdb1cceb8, b6ac402a6a,
  994d0b0a15 (the trim), a604cf6dff (the test), 9390a7f42b (merge of main aa1fb7030b), cec500ec72
  (merge of main 04b4556998, which had taken #42388).
- Measurements, Qwen3.8-27B on one MI355X, 2026-11-28 to 2026-11-30: `references/results.md`; logs stay
  with the runs.
