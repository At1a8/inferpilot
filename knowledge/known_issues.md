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
    blackwell and hopper platform cases);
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
- **Status:** open as of 2026-11-14.

## KI-007 — Qwen3.8-27B / ROCm: a greedy token at a near-tie follows how chunked prefill packs concurrent prompts

- **Stack:** sglang `main` `3cf39c1822` (2026-11-28) under the EAGLE-4 hooks of sglang #53922 with no
  speculative algorithm set (an untouched main was not run); Qwen3.8-27B bf16, TP1, gfx950, AITER
  attention, `--chunked-prefill-size 8192`, `--mamba-ssm-dtype bfloat16`,
  `SGLANG_ROCM_GDN_ONLINE_MXFP4=0`.
- **Symptom:** six prompts of 3.8k to 11k tokens sent at once, greedy, 256 new tokens. Against one run
  of the same build, the server repeats a row token for token in 75 of 240 rows (40 trials); every
  other row first leaves it at a position where that run's top two logprobs were within 0.13, one bf16
  step of the logits. At one such position (output token 48 of the 11k prompt; 0.46 between the two
  logits in float32) the gap the server reports goes from 0.000 to 0.375 over 24 arrival orders of the
  six requests, and under one of them it emits the other token.
- **Reproduction:** fix the order of arrival (the first request alone, the others 50 ms apart). The
  order decides which prompts share a prefill chunk, and one order gives the same tokens and logprobs
  every time (3 of 3, on two orders). `feature_skills/eagle4/scripts/probe_order.py` and
  `probe_orders.py`; the tables are in `feature_skills/eagle4/references/results.md` §6.
- **Excluded:** speculation (none set). Not isolated: whether the chunk boundaries (the recurrent state
  is kept in bf16 between chunks) or the batch composition of each prefill chunk moves the logits. Not
  tried: `--mamba-ssm-dtype float32`, a chunk larger than the prompts.
- **Meaning:** a token that differs on long prompts under concurrency, at a position within a few bf16
  steps of a tie, is the baseline's unless the same arrival orders show the baseline holding. With
  speculation on, one such row failed an fp32 comparison in 8 of 221 trials and was bisected to a
  commit that had only moved which order lands on the tie.
- **Workaround:** compare tokens one request at a time, or under one fixed arrival order on both arms;
  judge a feature under concurrency by its score (G2), not by a token.
- **Status:** not confirmed on an untouched main. The control ran on the pull request's branch with no
  speculative algorithm set, where by the port's invariants the server takes none of the branch's new
  paths (`feature_skills/eagle4`), and the same arrival orders have not been put to main itself: until
  they have, read it as the likely cause of such a flip, not as an established one. If it holds on
  main, it is expected behaviour of bf16 numerics that depend on batch composition, as KI-003.

## KI-008 — sglang main on gfx950: the GDN projections of Qwen3.5 / Qwen3.8 are quantized to MXFP4 online by default

- **Stack:** as KI-007 (sglang `3cf39c1822`, Qwen3.8-27B from its bf16 checkpoint, TP1, gfx950,
  `SGLANG_USE_AITER=1`). `SGLANG_ROCM_GDN_ONLINE_MXFP4` defaults to true (sglang #43839): the GDN
  `in_proj_qkvz` and `out_proj` are quantized to MXFP4 after loading.
- **Symptom:** at the default, the server without speculation gives other greedy tokens at concurrency
  8 than at concurrency 1 on 20 of 20 prompts (256 new tokens), on 13 of them from a position that was
  no near-tie; its logprobs are about 0.09 from an fp32 reference on average, against 0.009 with the
  variable at 0, and its argmax is not fp32's at about 8% of positions. gsm8k (5 shots, 1314 questions,
  greedy) scores 0.953 at the default and 0.961 at 0, one run each; with EAGLE-4 on, 0.951 to 0.957
  (6 runs) and 0.960 to 0.963 (5 runs).
- **Reproduction:** the same launch with and without `SGLANG_ROCM_GDN_ONLINE_MXFP4=0`, with no
  speculative algorithm set. The numbers above were taken on the branch of sglang #53922, not on an
  untouched main; the default and the quantization are main's own code (sglang #43839).
- **Excluded:** speculation (none set).
- **Workaround:** set it to 0 for any comparison of tokens or logprobs. G2 runs at the default on both
  arms, where the 0.8 points are the baseline's too.
- **Status:** by design: a speed optimization that is on by default, 4% to 11% faster on this model in
  runs side by side that were not measured alone (`feature_skills/eagle4/references/results.md` §2).
  Listed because the first token comparisons of a port were read as the port's bug.
