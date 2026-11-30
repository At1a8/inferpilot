#!/usr/bin/env python3
"""Repeat a parity set at a client concurrency and tally where the outputs leave the reference.

  EAGLE_HARNESS_TOOLS=<plugin>/tools parity_trials.py --port 30000 --data <conversations.jsonl> \
      --tokenizer <model dir> --prompts 6 --concurrency 6 --ref <reference run.json> --trials 40 \
      [--max-new-tokens 256] [--out trials.json]

--ref: a run of the plugin's tools/greedy_parity.py against the server without speculation, recorded with
--top-logprobs.

Each trial sends the whole set at once (as parity_run.py does). For every row the first divergence from the
reference is classified by the reference's own bf16 logprob gap to the candidate's token at that position
(the reference run was recorded with --top-logprobs): at most --tie-gap is a near tie, more is "other" (what the
fp32 arbiter would have to decide), "out" means the candidate's token is not among the reference's top 5.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import json
import os
import sys
import time

import requests

# The prompts are the plugin's: its tools/greedy_parity.py loads the conversations and applies the chat
# template, so that a run here sends what its own acceptance tools send.
TOOLS = os.environ.get("EAGLE_HARNESS_TOOLS", "")
if not os.path.isfile(os.path.join(TOOLS, "greedy_parity.py")):
    sys.exit("set EAGLE_HARNESS_TOOLS to the tools/ directory of an eagle-harness checkout")
sys.path.insert(0, TOOLS)
import greedy_parity as gp  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--prompts", type=int, default=6)
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--ref", required=True)
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--max-new-tokens", type=int, default=256)
    ap.add_argument("--tie-gap", type=float, default=0.13)
    ap.add_argument("--tokenizer", default=os.environ.get("MODEL"), required="MODEL" not in os.environ,
                    help="the target's tokenizer directory (default: $MODEL)")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(args.tokenizer)
    rows = gp.load_prompts(args.data, args.prompts)
    ref = {r["question_id"]: r for r in json.load(open(args.ref))["results"]}
    inputs = [gp.encode_prompt(tok, row) for row in rows]

    def gen(ids):
        payload = {
            "input_ids": ids,
            "sampling_params": {"temperature": 0, "top_k": 1, "max_new_tokens": args.max_new_tokens},
        }
        reply = requests.post(f"http://127.0.0.1:{args.port}/generate", json=payload, timeout=1800)
        reply.raise_for_status()
        return reply.json()["output_ids"]

    counts = collections.Counter()
    others = collections.Counter()
    events = []
    with cf.ThreadPoolExecutor(args.concurrency) as pool:
        for trial in range(args.trials):
            started = time.strftime("%H:%M:%S", time.gmtime())
            outs = list(pool.map(gen, inputs))
            line = []
            for row, out in zip(rows, outs):
                base = ref[row["question_id"]]
                a = base["output_ids"]
                n = min(len(a), len(out))
                first = next((i for i in range(n) if a[i] != out[i]), None)
                if first is None:
                    counts["identical"] += 1
                    line.append("=")
                    continue
                ranked = {t: lp for lp, t in base["top"][first]}
                gap = base["top"][first][0][0] - ranked[out[first]] if out[first] in ranked else None
                kind = "out" if gap is None else ("near_tie" if gap <= args.tie_gap else "other")
                counts[kind] += 1
                line.append(f"{first}{'~' if kind == 'near_tie' else '!'}")
                if kind != "near_tie":
                    key = (row["question_id"], first, a[first], out[first], None if gap is None else round(gap, 4))
                    others[key] += 1
                events.append((trial, row["question_id"], first, a[first], out[first], gap))
            ended = time.strftime("%H:%M:%S", time.gmtime())
            print(f"trial {trial:3d} [{started}-{ended} UTC]: {' '.join(line)}", flush=True)
    total = sum(counts.values())
    print(f"rows {total}: {dict(counts)}")
    for key, n in others.most_common():
        print(f"  other x{n}: question {key[0]} at {key[1]}: ref {key[2]} vs {key[3]}, ref bf16 gap {key[4]}")
    if args.out:
        with open(args.out, "w") as f:
            json.dump({"counts": dict(counts), "events": events}, f)


if __name__ == "__main__":
    main()
