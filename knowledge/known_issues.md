# Known issues — check here before blaming your change

Pre-existing behaviour of the reference stacks that a feature run can mistake for its own bug. Each
entry says how it was reproduced **without** any feature change. Add an entry whenever a same-pattern
baseline control (see `validation_doctrine.md`) shows a failure is pre-existing; update the status when
upstream fixes it.

Format: symptom · reproduction · what was excluded · workaround · status.

---

## KI-001 — DeepSeek-V4.1 / ROCm: decode CUDA graph at batch size 1 produces garbage

- **Stack:** sglang `main` (Oct 2026) and an untouched October-8 snapshot, DeepSeek-V4.1-Flash, TP4,
  gfx950.
- **Symptom:** when exactly one request is decoding and the bs=1 decode graph is replayed, the output
  turns into gibberish.
- **Reproduction:** baseline server (no HiCache, no HiSparse), single request; also on the October-8
  snapshot.
- **Excluded:** `--disable-overlap-schedule` does not fix it. A test meant to disable decoder SWA
  bounded replay only dropped the explicit enable flag, which leaves the auto-enabled feature on — so
  bounded replay is **not** yet excluded; re-test with `--no-enable-decoder-swa-bounded-replay`.
- **Workaround:** do not capture bs=1:
  `--cuda-graph-bs-decode 2 4 8 12 16 24 32 ...`. A single request is then padded to the bs=2 graph and
  still replays a graph (one inert padded row). Concurrency-1 accuracy tests pass with this setting.
- **Status:** open; root cause unknown.

## KI-002 — DeepSeek-V4.1 / ROCm: whole-batch collapse when long requests join a running batch

- **Stack:** sglang `main` (Oct 2026) and the October-8 snapshot, DeepSeek-V4.1-Flash, TP4, gfx950.
- **Symptom:** at one decode step every request in the batch collapses together — per-token logprobs
  drop from ~0 to about −2 and stay there; outputs become multilingual gibberish until
  `max_new_tokens`. Requests that never touched any feature path collapse too. The first admitted group
  is fine; groups formed after earlier requests finish are the ones that fail.
- **Reproduction** (NIAH: 32 prompts × ~37k tokens, 8 needles, concurrency 32, `max_new_tokens` 120,
  seed 3; correct out of 32 per run):

  | Configuration (baseline unless noted) | Results |
  |---|---|
  | default pool, `--max-running-requests 8` (pool ~1% used) | 17, 30, 16, 16 |
  | `--max-total-tokens 300000` (≈8 requests fit) | 15, 24, 8, 16, 13 |
  | October-8 snapshot, `--max-running-requests 8` | 16, 8, 24, 8 |
  | waves of 8 requests sent one after another, no flush | waves 1–4 pass, wave 5: 0/8 |
  | **control:** default pool, no concurrency cap (all 32 prefill, then decode together) | 31 (one empty output) |

- **Excluded:** memory pressure (reproduces at ~1% pool usage); decoder SWA bounded replay (reproduces
  with `--no-enable-decoder-swa-bounded-replay`); custom all-reduce (reproduces with
  `--disable-custom-all-reduce`). In HiSparse V2 runs with the same symptom it also survived
  `--disable-overlap-schedule`, eager decode, `SGLANG_OPT_USE_MULTI_STREAM_OVERLAP=0` and
  `SGLANG_ENABLE_WAR_BARRIER=1` — so it is a logic bug, not a CPU/GPU race.
- **Workaround:** none known. Any stress gate on this stack must be judged against the same pattern on
  baseline.
- **Status:** open. Leads not yet checked: state indexed by request row that survives row reuse (e.g.
  compressor state rings), and the forward step at which the batch composition changes.

## KI-003 — long-context NIAH: mild deviations on baseline

- **Symptom:** occasional single wrong digit in a copied key (the same prompt produced `88188` instead of
  `88186` on baseline and with HiSparse V2), a missed EOS after the last key (the request keeps
  generating), or an empty output (first token is EOS).
- **Meaning:** run-to-run noise from low-precision paths (FP8 KV cache, FP4 indexer, FP8/MXFP4 GEMMs) and
  batch-composition-dependent numerics flipping near-tie decisions. Count these separately from
  collapses; they are a regression only if their rate moves beyond the baseline spread.
- **Status:** expected behaviour.

## KI-004 — sglang PR #32314 (HiSparse V2 for DSA): `reserve_prefill` has no rollback after load-back

- **Symptom (code reading, not reproduced):** `reserve_prefill` can return `NO_TOKEN` after
  `init_load_back` already ran, without undoing it. Only prefix-hit requests can reach it.
- **Status:** unverified; the stress tests used distinct prompts (no prefix hits). Check before relying
  on HiSparse V2 with prefix reuse.

## KI-005 — sglang: decoder SWA bounded replay is auto-enabled

- **Symptom:** omitting `--enable-decoder-swa-bounded-replay` leaves the feature on
  (`'enable_decoder_swa_bounded_replay': True` in the `server_args=` log line).
- **Workaround:** pass `--no-enable-decoder-swa-bounded-replay` to disable it; read `server_args=` to
  confirm any toggle.
- **Status:** by design; listed because it silently invalidated one bisection experiment.

## KI-006 — sglang main on ROCm (gfx950): unit tests that fail on main itself

- **Symptom:** in `test/registered/`, on an untouched worktree of main (`1be399bd11`, 2026-11-14), one
  GPU visible, one pytest process per file:
  - `unit/server_args/test_server_args.py`: 4 subtests of `TestMuseSparkLaunchDefaults` (the
    blackwell and hopper platform cases), the same 4 on main `1918da6349` (2026-11-22: 4 failed, 370
    passed in the file; issue run for sglang#50416);
  - `unit/spec/test_eagle_post_verify_graphs.py`: 4 (`test_forced_acceptance*`, `test_fused_accept_greedy`,
    `test_greedy`);
  - `unit/spec/test_eagle_draft_sampling.py`: 2 (`ValueError: Pointer argument ... cannot be accessed
    from Triton (cpu tensor?)`), seen on main `552e16968b` (2026-11-16);
  - `unit/spec/test_verify_target_probs.py`: 2 (`test_matches_full_vocab_temperature[151936-top_ks5/6-True-cuda]`);
  - `kernels/ops/speculative/test_draft_sampling.py`: 3; `kernels/ops/speculative/test_speculative_sampling.py`: 7;
  - `unit/spec/test_dflash_mla.py`: the process aborts (`Fatal Python error: Aborted`) in
    `test_matches_specforge_reference`, which also ends a combined pytest run of the directory;
  - collection errors: `unit/spec/test_uno_tree_sparse_sampling.py`, `unit/spec/test_weight_update_runners.py`
    (no `flashinfer` on ROCm), `kernels/ops/speculative/test_dspark_npu_dispatch.py`.
- **Excluded:** a feature branch (FLy) showed the same failures with the same counts.
- **Workaround:** run files one per process and judge a change only by failures the untouched worktree
  does not have.
- **Also on main `93edbeb3a1` (2026-11-21), image `rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261120`, on the
  untouched base and on a fix's branch alike (issue run for sglang#49250, `logs/unit_WP1_neighbours.log`,
  `logs/unit_WP1_servingchat_base.log`, `logs/unit_WP1_servingchat_head.log`):**
  - `unit/entrypoints/openai/test_serving_chat.py::ServingChatTestCase::test_streaming_created_is_stable_across_chunks`,
    subtest `spec='inkling'`: `No module named 'tml_renderers'`. Cause not confirmed: only the CUDA
    package file lists `tml-renderers`.
- **Also on main `8d4ad5230c` (2026-11-28), image `rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261127`, one pytest
  process per file, the same 118 FAILED lines on the untouched parent and on a branch that changes only
  the HIP native FP8 quant fallbacks (issue run for sglang#53652, `logs/g0_FIX1_parent.log`,
  `logs/g0_FIX1_commit.log`, `logs/pr/unit_base_*.log`):**
  - `kernels/ops/quantization/test_per_tensor_quant_fp8.py`: 33 failed, with `SGLANG_USE_AITER=1` and `=0`
    alike. The JIT build fails with `invalid input constraint 'l' in asm` at `sgl_kernel/atomic.cuh:40-64`
    (NVPTX inline asm without a HIP guard). No upstream issue or PR found;
  - `kernels/ops/quantization/test_per_token_quant_fp8.py`: 26 failed, `Tensor match failed ...
    dtype=float8_e4m3fn` at `per_token_quant_fp8.cuh:144`. Tracked upstream by sglang PR #41277 (open);
  - `unit/layers/quantization/test_compressed_tensors_w8a8_fp8.py`: 1 failed,
    `TestCompressedTensorsFp8ApplyInto::test_matches_apply_and_returns_output`, `NameError: name
    'per_token_group_quant' is not defined` at `fp8_kernel.py:631`. Tracked upstream by sglang PR #51389
    (open). First seen on main `9fc0e2a6ba` (2026-11-20): 1 failed, 64 passed, 1 skipped in the file on
    the base and on a fix's branch alike (issue run for sglang#50386, `logs/unit_WP2_featureoff_base.log`);
  - `unit/layers/quantization/test_fp8_blockwise_linear_backends.py`: collection error, no `flashinfer`;
  - so the per-tensor and per-token JIT tests give no signal on gfx950: judge a change to the
    quantization code by them only against the untouched worktree.
- **Also on main `8355306d9a` (2026-11-28), the same image, `pytest -q --continue-on-collection-errors
  test/registered/unit/managers test/registered/unit/test_environ.py -rfE` in one process: 10 failed and
  12 errors (1617 passed), with identical FAILED/ERROR lines on a base worktree and on a fix's tree with
  its switch off (issue run for sglang#50920, ledger "G0 final"):**
  - `test_hisparse_unit.py`: 11 setup errors; `test_hisparse_hicache_buffer.py`: 4 failures and 4
    subtest failures, all `ValueError: config namespace 'exec' not published` (listed in the CI-failures
    tracking issue sglang#17050);
  - `test_mm_process_config.py`: 2 failures (`test_attention_dp_uses_only_the_routed_scheduler_group`,
    `test_consumer_slot_uses_global_tp_rank`), `parallel topology is inconsistent (set by override)`.
    They pass when the file runs alone, so an earlier test probably leaks a topology override
    (unconfirmed);
  - `test_disagg_idle_step_counters.py`: collection error, `No module named 'parameterized'` (a test
    dependency missing from the image);
  - `test_async_shm_materializer.py::test_byte_fallback_and_receive_admission` fails in the full suite
    only when it runs from the image's own checkout; it passes alone and from a worktree elsewhere;
  - without `--continue-on-collection-errors` collection stops the run. Two such suites started at the
    same time make every `test_hisparse_unit.py` setup fail with `EADDRINUSE` on port 29599: run base and
    change one after the other.
- **Also on main `bae1c401a4` (2026-11-29), one pytest process per file, the same failures on the untouched
  base and on a branch over it (issue run for sglang#38709, PR G0 slices):**
  - `unit/test_model_overrides.py`: pytest counts 15 failed (`TestGoldenModelOverrides`: 6 tests plus
    subtests of `test_nemotron_h_overrides_at_callable_level` and `test_sm100_leaves_awq_gptq_quantization_to_the_loader`;
    `TestBoundaryParallelismResolution::test_context_parallel_model_support`: 2 subtests);
  - `unit/attention/test_triton_sparse_mla_prefill.py`: pytest counts 12 failed (`TestTritonSparseMLAValidator`:
    5 tests plus 7 subtests of `test_union_tile_must_be_a_power_of_two_of_at_least_16`);
  - `unit/server_args/test_server_args.py::TestMuseSparkLaunchDefaults::test_minimal_local_recipe_resolves_through_the_full_pipeline`:
    4 subtests, `ValueError: modelopt_fp4 quantization is currently not supported in ROCm` (a CUDA-recipe
    test that does not skip on ROCm).
- **Status:** open as of 2026-11-29.

## KI-007 — sglang main on ROCm: GLM-5.x (DSA) at TP8/DCP8 aborts every rank at the default memory fraction

- **Stack:** sglang main `bae1c401a4` (2026-11-29) and `cc0a00696a` (2026-11-30), GLM-5.3 FP8
  (`GlmMoeDsaForCausalLM`), `--tp-size 8 --dcp-size 8`, fp8_e4m3 KV, triton DSA prefill and decode
  backends, 8x MI355X (gfx950), image `rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261129`.
- **Symptom:** the server starts at the default `mem_fraction_static` (0.908) and serves a single
  1024/256 request. On the first wave of 16 concurrent 1024-token prompts (a ~16k-token extend), every
  rank aborts with `HSA_STATUS_ERROR_OUT_OF_RESOURCES` (`Available Free mem : 0 MB`, in
  `ncclDevKernel_Generic_1`), then `hipErrorLaunchOutOfResources` and a segfault. The Python frame
  differs from run to run, because the launch error surfaces at whichever later call syncs.
- **Cause (Diagnose):** under DCP on HIP, every eager DSA extend runs an RCCL all_to_all per layer on the
  dcp group. ROCr allocates that kernel's scratch lazily, outside torch, and aborts at 0 MB free. (1) The
  default activation reserve has no DCP term, so at 0.908 the first extend already takes all free memory.
  (2) At any fraction, torch's caching allocator adds a segment for each new extend size. At 0.887 the
  reserved pool went 266.951 → 271.723 GB over extends of 15360 → 15595 tokens, with a flat live peak and
  0 alloc retries, until free memory fell to 0.123 GB and every rank aborted on the 4th wave. With torch
  capped 20 GB below the device total, the same load passed 3/3 with 6 retries and at least 2.40 GB free.
  (`platforms/rocm.md`, *Device memory*.)
- **Reproduction:** without any change, on the base and on the latest main above, at server defaults: the
  issue_repro gate of the run for sglang#38709 (one 1024/256 request, then waves at concurrency 16). It
  aborted on every main commit the run tried, on two images.
- **Excluded:** the filed tilelang unpack error of #38709. Since #44322 main refuses tilelang DSA with DCP
  on ROCm at launch, with a `ValueError` naming the backend. A run without DCP, on the same model and
  backend, served (earlier main commits only; it was not re-run on `bae1c401a4`).
- **Workaround:** `--mem-fraction-static 0.85`. It served G2 (GSM8K, 1319/1319, 0.9773) and two G5
  servers on `bae1c401a4` with 0 faults. A static fraction is not enough on its own under varying extend
  sizes: at 0.887, without a cap, every rank aborted.
- **Status:** open upstream as of 2026-11-30. The run prepared a fix, not yet proposed upstream: a DCP term
  in the default reserve, plus a cap on torch's allocator after graph capture that leaves 4 GB of
  headroom. It passed issue_repro at defaults, G2 (0.9742 vs 0.9773) and G5 (+0.11%, inside a 0.23%
  band). Its constants come from this one configuration only. Untested: MI300X, DCP2/4, other DSA
  models, PD with DCP. sglang #46831 reports the same signature with GLM-5.2-MXFP4 in PD P4D4 with
  EAGLE; this run did not test that.

## KI-008 — sglang main on ROCm (gfx950): GPU memory access fault in DFlash2 fused candidate selection

- **Stack:** sglang main `ce448abd` (and `77ea0150`), image `rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261127`,
  Kimi-K3.1-Pro + Kimi-K3.1-Dflash2-Preview draft, TP8, 8x MI355X (gfx950); no feature change (the
  task's branch had no commits).
- **Symptom:** a few minutes into an agentic long-prompt load, right after a fresh multi-chunk admission
  with 9-10 requests running, every rank dies on `HSA_STATUS_ERROR_MEMORY_APERTURE_VIOLATION` in
  `triton_poi_fused_cat_expand_index_mul_slice_unsqueeze_0` (DFlash2 CandidateSelector `_score_edges`,
  `models/dflash.py`). Before the fault the outputs and accept lengths (2.70-2.87) are normal.
- **Reproduction:** the launch of sglang#49274 (DFLASH, 8 draft tokens, block verification, fp8_e4m3
  draft KV, mamba `extra_buffer_lazy`, `--max-running-requests 32`, `--cuda-graph-max-bs-decode 64`)
  with the default env, where fused candidates are on for gfx950: 5 of 5 runs faulted within about
  2-3 min (4 on `77ea0150`, 1 on `ce448abd`, at 2.1 min).
- **Excluded:** no fault with fused candidates on at 4 running requests: the unchanged cookbook MI355X
  DFLASH recipe c4 (MRR 4, decode graphs to 4; 20.2 min, 815 responses) and the same launch with
  `--max-running-requests 4 --cuda-graph-max-bs-decode 4` (12.4 min, 376 responses). Which of the two
  flags matters is not known. Not yet run as a dedicated lead on a base worktree, nor on gfx942
  (where the switch is a no-op).
- **Workaround:** `SGLANG_ROCM_MUSE_DFLASH_FUSED_CANDIDATES=0` (gfx942's unfused candidate path): 0
  faults in about 660 min of the same load and launch (24,966 responses).
- **Status:** open as of 2026-11-30; not reported upstream (no issue or PR found for the kernel or the
  switch).

## KI-009 — sglang before #51525 on ROCm 10 MI35x images: NIXL PD aborts on a duplicate LLVM option

- **Stack:** image `rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261119` (aiter `581579ab5`), MI35x, with sglang
  older than `f6726b4caa` (sglang #51525), the image's own sglang `b1970bc473` included. An older tree
  aborts the same way on the 2026-11-20 rocm10 image (sglang#45850's run, at `8cd3c494a3`).
- **Symptom:** PD disaggregation over NIXL aborts at the first aiter JIT op with the LLVM error
  `Option 'spirv-expand-step' registered more than once`.
- **Reproduction:** `test/registered/amd/disaggregation/test_nixl_transfer_engine_e2e.py` on untouched
  main `cc97c13817`: 2 of 2 runs aborted, and the NIXL PD smoke (Llama-3.2-1B, prefill and decode at TP1)
  aborted 1 of 1 with no RDMA device in the container. A probe shows the mechanism: after UCX's dlopen
  hooks, aiter's soname lookup loads the `_rocm_sdk_devel` HIP runtime, whose first call brings in a
  second libLLVM. The same op runs without NIXL.
- **Excluded:** RDMA: the abort needs no RDMA device, where the triage expected UCX's ib transport.
- **Workaround:** sglang at or after `f6726b4caa`: main `f5cc4856ac` passed the smoke 2/2 and the whole
  file once (gsm8k 0.75, Llama-3.1-8B, 200 questions). A reproduction of an older commit on these images
  hits this abort first; judge only the reported signature there.
- **Status:** fixed in sglang by #51525 (2026-11-20). The causes in aiter (ROCm/aiter#8176) and in the
  image's copies of `_rocm_sdk_devel` were open as of 2026-11-20.

## KI-010 — aiter MLA decode on gfx950: fp8 KV cache with `SGLANG_AITER_MLA_PERSIST=0` gives garbage

- **Stack:** sglang main `518dd30af2` and `ea442ff4ab` (2026-11-20) and the reporter's `21dae9b1`, aiter
  `581579ab5` (image `rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261119`), DeepSeek-V2-Lite-Chat, TP1,
  `--attention-backend aiter --kv-cache-dtype fp8_e4m3`, decode CUDA graph on, gfx950.
- **Symptom:** with `SGLANG_AITER_MLA_PERSIST=0`, GSM8K questions sent one at a time score 0/50, with 8 to
  24 of the 50 outputs degenerate (`number of the number of the ...`).
- **Cause:** the stage-2 split merge granularity (`mgc` 64) does not match stage 1's 128-token blocks, so
  stage 2 merges partials that were never written. An op probe with NaN-poisoned scratch: relative error
  1.000 on stock aiter, 0.021-0.026 with `mgc` 128.
- **Reproduction:** without any change, the issue_repro gate of the run for sglang#51278 on main; it also
  failed on the reporter's commit.
- **Excluded:** each of the three conditions alone. On `518dd30af2` the default persistent path with fp8
  KV scored 24/50, bf16 KV with `PERSIST=0` 25/50, and fp8 KV with `PERSIST=0` without the decode graph
  29/50, none with a degenerate output.
- **Workaround:** keep the default persistent path (`SGLANG_AITER_MLA_PERSIST=1`).
- **Status:** fixed for qlen 1 in ROCm/aiter#7613, which was not yet in sglang's aiter pin as of
  2026-11-20. qlen 2 is covered only by reading the code; gfx942 untested.

## KI-011 — sglang main on ROCm: NIXL PD gets UCX "Destination is unreachable" outside the CI env

- **Stack:** sglang main `93edbeb3a1` (2026-11-21), image `rocm/sgl-dev:v0.5.23-rocm10-mi35x-20261120`,
  `test/registered/amd/disaggregation/test_nixl_transfer_engine_e2e.py`, MI35x.
- **Symptom:** `NIXL_ERR_BACKEND`, with UCX `Destination is unreachable`, when
  `--disaggregation-ib-device` names an HCA that UCX cannot open (`rdma0`, or `mlx5_0`, which is in
  `/sys/class/infiniband` while the container has no `/dev/infiniband`) and `UCX_NET_DEVICES` is not set:
  the device list built from the flag has no loopback.
- **Reproduction:** outside the CI env, 4 of 4 runs failed (the e2e class with `rdma0` twice and with
  `mlx5_0` once, the accuracy class with `rdma0` once).
- **Excluded:** with no ib device the same tree passed 2 of 2 (gsm8k 0.75). In the CI env
  (`SGLANG_IS_IN_CI=1`, where the AMD disaggregation fixture sets `UCX_NET_DEVICES=<HCAs>:1,lo`) it passed
  3 of 3.
- **Workaround:** `UCX_NET_DEVICES=<hca>:1,lo`, as the CI fixture sets it, or no
  `--disaggregation-ib-device` in a container without usable HCAs.
- **Status:** open as of 2026-11-21. The CI failure sglang#45850 reported is fixed on main by #45722,
  whose parent failed 2 of 2 in the CI env with the reported signature; this is what is left outside it.
