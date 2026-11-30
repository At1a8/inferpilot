# EAGLE-4 on sglang main: measured tables

Qwen3.8-27B (bf16) with the EAGLE-Corp/Qwen3.8-27B-EAGLE4 draft, TP1 on one MI355X, the launch of
`../SKILL.md` (AITER target attention unless a row says Triton), 2026-11-28 to 2026-11-30.

- Speeds are tok/s on SPEED-Bench first turns, the 386 conversations whose text the public files carry,
  greedy, after one warm pass; `x / y` are two timed passes; a number in brackets is the accept length.
- `SGLANG_ROCM_GDN_ONLINE_MXFP4=0` (bf16 GDN projections) unless a table says "upstream defaults".
- Commits are of sglang PR #53922: `359daf808d` before the trim, `0fdb1cceb8`, `b6ac402a6a` and
  `994d0b0a15` its three steps, `a604cf6dff` with the test (the engine of `994d0b0a15` but for the
  profile trace tag), `9390a7f42b` after main `aa1fb7030b` was merged in, `cec500ec72` after main
  `04b4556998`, which had taken the lossless tuple verify of chains (sglang #42388).
- No speed here was measured alone, as `../../../perf_evaluation.md` asks: the arms of a table ran at the
  same time, each on its own GPU, and other users' jobs ran on the node's other GPUs during part of the
  runs. Read the tables for the size of a gain, and differences under about 2% as none.

## 1. gsm8k

5 shots and 1314 questions, completion API, greedy, 512 new tokens, 128 client threads, 8 running
requests. One run a row. The serve rows on `994d0b0a15` and later are the PR's test, with its 64-question
pass and `/flush_cache` before the measured pass; the other rows are the same evaluation without that
pass.

| Environment | Commit | Arm | Score | Accept length | Output tok/s |
|---|---|---|---|---|---|
| upstream defaults | 994d0b0a15 | target alone | 0.9528 | | 512.8 |
| upstream defaults | 994d0b0a15 | serve | 0.9513 | 7.73 | 1354 |
| upstream defaults | 994d0b0a15 | serve | 0.9574 | 7.65 | 1386 |
| upstream defaults | a604cf6dff | serve, the image's other `SGLANG_*` variables unset | 0.9551 | 7.73 | 1407 |
| upstream defaults | a604cf6dff | serve | 0.9551 | 7.67 | 1393 |
| upstream defaults | 9390a7f42b | serve | 0.9559 | 7.74 | 1378 |
| upstream defaults | cec500ec72 | serve | 0.9536 | 7.64 | 1359 |
| bf16 GDN projections | 0fdb1cceb8 | target alone | 0.9612 | | 497.5 |
| bf16 GDN projections | 994d0b0a15 | serve | 0.9597 | 7.58 | 1280 |
| bf16 GDN projections | a604cf6dff | serve | 0.9612 | 7.60 | 1321 |
| bf16 GDN projections | 0fdb1cceb8 | serve | 0.9627 | 7.59 | 1324 |
| bf16 GDN projections | 0fdb1cceb8 | static tree, Triton target attention | 0.9604 | 8.46 | 1211 |
| bf16 GDN projections | 0fdb1cceb8 | static chain | 0.9619 | 5.56 | 1311 |

The rows on `0fdb1cceb8` were taken while that commit was being made, on servers that had already
served the divergence sets of §5. The score follows the environment (0.8 points), not the speculation.

## 2. Speed on first turns

| | Target alone | Serve | Static tree, Triton | Static chain |
|---|---|---|---|---|
| concurrency 1, 22 prompts of up to 1024 new tokens (994d0b0a15) | 82.4 | 265.2 / 265.5 (4.58) | 261.8 / 261.8 (4.87) | 214.2 / 214.1 (3.46) |
| concurrency 8, 88 prompts of up to 512 (994d0b0a15) | 543.9 | 1231.7 / 1239.4 (3.71) | 976.7 / 989.1 (4.75) | 1189.2 / 1148.6 (3.26) |
| concurrency 32 with graph padding, 220 prompts of up to 512 (a604cf6dff) | 1207.6, on 359daf808d | 2425.1 / 2397.7 (3.55) | | |
| concurrency 1 (9390a7f42b) | 82.4 | 266.9 / 267.8 (4.58) | | 214.0 / 214.0 (3.46) |
| concurrency 8 (9390a7f42b) | 546.9 | 1239.0 / 1236.3 (3.66) | | 1159.4 / 1159.4 (3.33) |
| concurrency 1 (cec500ec72) | 81.7 | 271.8 / 271.7 (4.67) | | 215.7 / 215.9 (3.44) |
| concurrency 8 (cec500ec72) | 539.9 | 1218.3 / 1231.9 (3.70 / 3.73) | | 1179.9 / 1182.0 (3.33 / 3.32) |
| concurrency 1 (359daf808d) | 82.3 | 263.4 / 262.9 (4.58) | 264.3 / 264.5 | 214.3 / 212.5 (3.46) |
| concurrency 8 (359daf808d) | 529.7 | 1199.2 / 1185.3 (3.7) | 999.2 / 1008.1 | 1138.3 / 1137.9 (3.3) |
| concurrency 32 with graph padding (359daf808d) | 1207.6 | 2353.0 / 2418.2 (3.58) | | |
| concurrency 1, upstream defaults (359daf808d) | 85.8 | 292.6 / 294.0 | | |
| concurrency 8, upstream defaults (359daf808d) | 564.3 | 1276.9 / 1298.5 | | |

The static chains of `9390a7f42b` and `cec500ec72` are one side-by-side run: the state snapshot of each
verify token against main's tuple verify (#42388). At 8 running requests of 8 verify tokens the pool
logs 5.06 GB of `intermediate_ssm_state_cache` for the first and a 0.159 GB `(u, k, g)` ring for the
second. The serve-mode tree keeps its snapshots: 20.25 GB at 8 running requests of 32 verify tokens.

The source's own numbers for this recipe (`docs/quickstart-amd.md` of EAGLE-4: its engine, the full set,
44 conversations and 60 turns, 1024 new tokens): 82.93 → 290.67 / 291.22 at concurrency 1 (3.51x) and
552.39 → 1151.43 / 1184.13 at 8 (2.08x / 2.14x).

## 3. Decode speed after a long prompt

One request; a prompt of N tokens, then 400 new tokens, timed from the first streamed chunk to the last.

| Prompt tokens | 900 | 3759 | 7863 | 16071 | 23253 | 30435 |
|---|---|---|---|---|---|---|
| target alone (994d0b0a15) | 82.7 | 81.4 | 80.6 | 80.2 | 79.1 | 78.8 |
| serve (994d0b0a15) | 238.3 | 244.2 | 254.1 | 219.1 | 213.6 | 209.9 |
| static tree, Triton (994d0b0a15) | 245.9 | 209.9 | 221.3 | 218.9 | 214.0 | 221.1 |
| static chain (994d0b0a15) | 183.7 | 199.2 | 190.8 | 182.4 | 178.5 | 162.8 |
| target alone (9390a7f42b) | 82.0 | 81.0 | 80.7 | 79.9 | 78.4 | 78.1 |
| serve (9390a7f42b) | 241.8 | 248.3 | 257.1 | 222.3 | 216.4 | 212.3 |
| target alone (cec500ec72) | 82.0 | 81.0 | 80.3 | 80.0 | 78.6 | 78.2 |
| serve (cec500ec72) | 249.5 | 277.6 | 245.2 | 223.0 | 232.2 | 246.8 |
| serve, hooks alone: the extend kernel (c0b86ae23d) | 252.9 | 195.1 | 166.5 | 116.7 | 101.2 | 79.8 |
| static chain, the extend kernel (c0b86ae23d) | 159.1 | | 112.5 | 78.8 | | 53.9 |

A point is one request and 399 counted tokens. The serve row moved with main between `9390a7f42b` and
`cec500ec72`, and repeats there (a run beside the unit tests: 248.7 / 277.5 / 242.2 / 218.2 / 232.5 /
239.1); what moved it was not looked for. Read the row as 2.7x to 3.4x, not point by point.

The verify attention of one layer at 32 nodes over a 30k prefix: 2.06 ms on the extend kernel and 0.25 ms
in the split-KV tree mode for one request, 2.42 ms and 0.87 ms for eight. The model has 16 such layers.

## 4. What each optional piece is worth

On `359daf808d`, serve mode, one piece switched off per arm.

| Arm | Concurrency 1 | ms per round at 1 | Concurrency 8 | After 900 / 7863 / 16071 / 30435 tokens |
|---|---|---|---|---|
| everything | 267.7 / 268.3 | 17.06 | 1205.7 / 1225.4 | 240.6 / 254.3 / 221.7 / 211.4 |
| no fused accept step | 267.6 / 267.6 | 17.11 | 1206.6 / 1218.7 | 240.7 / 256.9 / 221.6 / 209.9 |
| no argmax-only verify ids | 266.6 / 267.3 | 17.13 | | |
| no strided GDN inputs | 268.1 / 267.8 | 17.09 | 1217.1 / 1223.4 | 240.4 / 256.8 / 221.7 / 211.7 |
| no `commit_state` | 258.6 / 258.7 | 18.45 | 1132.6 / 1152.7 | 212.1 / 217.1 / 210.5 / 184.3 |
| no GDN verify extension | 226.4 / 226.5 | 20.20 | 1183.1 / 1171.5 | 206.1 / 216.8 / 188.3 / 167.4 |

The GQA-packed prefix stage of the tree verify (the query heads of one KV head in one program, from 4
requests up), all requests' tok/s. The rows of 4 and 8 requests were counted by the first version of
`scripts/bench_context.py`, which left out of the window each request's first chunk in it: about 1% low
(one verify round's tokens of the 400 a request generates), in both arms alike.

| | Concurrency 8, first turns | 4 requests after 3759 / 7863 / 16071 / 30435 tokens | 8 requests after 3759 / 7863 / 16071 |
|---|---|---|---|
| with it | 1208.2 / 1234.4 | 770.2 / 735.0 / 674.1 / 594.1 | 1321.2 / 1309.5 / 1226.8 |
| per-head stage only | 1226.7 / 1249.4 | 742.8 / 731.0 / 644.7 / 545.5 | 1329.9 / 1315.6 / 1203.9 |

The diff against main: 51 files, +5074 / −159 before the trim (33 engine files, +2125 / −152; 18 test
files, +2949 / −7); 20 files, +1181 / −84 after it (19 engine files, +998 / −84; one test, +183). On
`cec500ec72`: 19 files, +1183 / −86, since main brought the state scatter's `skip_ssm` itself.

## 5. First divergences from the server without speculation

A diagnosis (`../../../validation_doctrine.md`), by the plugin's tools: 20 first turns of 256 new tokens,
8 prompts of 4k to 31k tokens one at a time, 6 prompts of 4k to 11k tokens at once. Each cell is
identical / near tie / sent to the fp32 arbiter, with ✓ where the arbiter passed them all.

| Configuration (994d0b0a15, the last four a604cf6dff) | 20 prompts, one at a time | 20 prompts, 8 at once | Long, one at a time | Long, 6 at once | Request smoke |
|---|---|---|---|---|---|
| serve | 5 / 14 / 1 ✓ | 6 / 14 / 0 | 1 / 7 / 0 | 0 / 6 / 0 | 23 / 23 |
| static tree, Triton | 9 / 9 / 2 ✓ | 6 / 13 / 1 ✓ | 1 / 7 / 0 | 1 / 5 / 0 | 23 / 23 |
| static chain | 6 / 12 / 2 ✓ | 7 / 13 / 0 | 1 / 7 / 0 | 0 / 5 / 1, failed (§6) | 23 / 23 |
| static tree | 5 / 15 / 0 | 7 / 13 / 0 | 0 / 8 / 0 | | 23 / 23 |
| static tree, radix cache (`extra_buffer`) | 7 / 12 / 1 ✓ | 6 / 14 / 0 | 0 / 8 / 0 | | 23 / 23 |
| serve, overlap scheduler | 6 / 13 / 1 ✓ | 7 / 13 / 0 | 1 / 7 / 0 | | 23 / 23 |
| serve, graph padding, 9 / 13 / 20 at once | 7 / 12 / 1 ✓, 4 / 15 / 1 ✓, 6 / 13 / 1 ✓ | | | 0 / 6 / 0 | |

On `9390a7f42b` the first three rows again: serve 5 / 14 / 1 ✓, 9 / 10 / 1 ✓, 1 / 7 / 0, 0 / 6 / 0; static
tree on Triton 9 / 9 / 2 ✓, 5 / 13 / 2 ✓, 1 / 7 / 0, 0 / 6 / 0; static chain 6 / 12 / 2 ✓, 5 / 12 / 3 ✓,
1 / 7 / 0, 1 / 5 / 0.

On `cec500ec72`: serve 5 / 14 / 1 ✓, 9 / 11 / 0, 2 / 6 / 0, 2 / 4 / 0; static tree on Triton 9 / 9 / 2 ✓,
4 / 16 / 0, 1 / 7 / 0, 1 / 5 / 0; static chain, now on main's tuple verify, 6 / 12 / 2 ✓, 7 / 12 / 1 ✓,
0 / 7 / 1 ✓, 2 / 4 / 0; a served chain 9 / 11 / 0, 7 / 13 / 0, 0 / 8 / 0, 0 / 6 / 0 (it decodes plainly in
most rounds: accept length 1.0 to 1.2). Request smoke 23 / 23 on each of the four.

Logprob error of each path against the unmodified model in float32, about 4.8k positions teacher-forced
along the baseline's outputs (`359daf808d`):

| Path | Mean abs. error | p99 | Max | Positions whose argmax is not fp32's | of those, fp32 regret above 0.5 |
|---|---|---|---|---|---|
| target alone, prefill | 0.0092 | 0.063 | 0.241 | 35 | 0 |
| target alone, decode | 0.0092 | 0.057 | 0.184 | 29 | 0 |
| EAGLE-4 verify, extend kernel | 0.0096 | 0.060 | 0.156 | 51 | 0 |
| EAGLE-4 verify, split-KV tree mode | 0.0095 | 0.060 | 0.131 | 48 | 0 |

## 6. The row that failed, and the arrival order (`../../../known_issues.md` KI-007)

Six prompts of 3846 / 4992 / 6891 / 8897 / 9905 / 10974 tokens sent at once, 256 new tokens, greedy.
The failing row: output token 48 of the last prompt, 15 where the reference run has 16. In float32 the
two logits are 23.335 and 22.873, a gap of 0.46, which is 3.7 bf16 steps of the logits there.

Rows over repeated trials (6 rows a trial), against one reference run of the server without speculation:

| Server | Trials | Identical | Near tie | Other |
|---|---|---|---|---|
| static chain, 994d0b0a15 | 221 | 193 | 1125 | 8, all at that position |
| static chain, 359daf808d | 80 | 44 | 436 | 0 |
| static chain, 0fdb1cceb8 | 80 | 28 | 452 | 0 |
| static chain, b6ac402a6a | 80 | 46 | 434 | 0 |
| no speculation | 40 | 75 | 165 | 0 |

With the arrival order fixed (the first request alone, the others 50 ms apart) the result repeats: the
order decides which prompts share an 8192-token prefill chunk. Logprob gap between tokens 16 and 15 at
that position, and the token taken:

| Order of arrival (prompt tokens, thousands) | Static chain, 994d0b0a15 | Static chain, 359daf808d | No speculation |
|---|---|---|---|
| 7, 4, 9, 10, 11, 5 | 0.375: 16 (4 of 4) | 0.375: 16 (3 of 3) | 0.500: 16 (3 of 3) |
| 7, 5, 9, 10, 11, 4 | 0.000: 15 (4 of 4) | 0.125: 16 (3 of 3) | 0.625: 16 (3 of 3) |
| 24 random orders, once each | 0.125 to 0.750, median 0.375: 16 in all | | 0.000 to 0.375, median 0.250: 15 under one |

The server without speculation comes closer to the tie than the chain does, and crosses it under one
order. The trim that "caused" the failure moved the chain's gap under one order by one bf16 step.
