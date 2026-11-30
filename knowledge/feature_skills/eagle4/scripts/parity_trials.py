#!/usr/bin/env python3
"""Repeat a parity set at a client concurrency and tally where the outputs leave the reference.

  EAGLE_HARNESS_TOOLS=<plugin>/tools parity_trials.py --port 30000 --data <conversations.jsonl> \\
      --tokenizer <model dir> --prompts 6 --concurrency 6 --ref <reference run.json> --trials 40 \\
      [--max-new-tokens 256] [--out trials.json]

--ref: a run of the plugin's tools/greedy_parity.py against the server without speculation, recorded with
--top-logprobs and the same --data, --prompts and --max-new-tokens. Start both servers with
SGLANG_ROCM_GDN_ONLINE_MXFP4=0 (knowledge/known_issues.md KI-008): at the default the server without
speculation gave other tokens at concurrency 8 than at concurrency 1 on each of 20 prompts.

Each trial sends the whole set at once, after emptying the server's prefix cache; where a request fails,
the tally of the trials before it is still printed and written. A row whose tokens are the reference's is
"identical"; one that agrees
with it until one of the two ends is "length". For every other row the first divergence is classified by the
reference's own bf16 logprob gap between its token and the candidate's at that position: at most --tie-gap is
a "near_tie", more is "other" (what the plugin's fp32 arbiter would have to decide), and "out" means the
candidate's token is not among the reference's top logprobs there. One line per trial: = for an identical
row, < for a length, the position with ~ for a near tie and with ! for the others.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import json
import time

import requests

from common import add_prompt_arguments, flush_cache, load_prompts, load_reference, positive_int, raise_if_aborted


def classify(base: dict, out: list[int], tie_gap: float) -> tuple[str, int | None, float | None]:
    """(kind, first divergence, the reference's logprob gap there) of one output against its reference row."""
    expected = base["output_ids"]
    first = next((i for i, (a, b) in enumerate(zip(expected, out)) if a != b), None)
    if first is None:
        return ("identical" if len(expected) == len(out) else "length"), None, None
    ranked = {token: logprob for logprob, token in base["top"][first]}  # the reference's top logprobs there
    if out[first] not in ranked:
        return "out", first, None
    gap = max(ranked.values()) - ranked[out[first]]  # the reference's own token is its best one (greedy)
    return ("near_tie" if gap <= tie_gap else "other"), first, gap


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, required=True)
    add_prompt_arguments(ap)
    ap.add_argument("--prompts", type=positive_int, default=6, help="rows of the set")
    ap.add_argument("--concurrency", type=positive_int, default=6)
    ap.add_argument("--ref", required=True, help="the reference run (see above)")
    ap.add_argument("--trials", type=positive_int, default=20)
    ap.add_argument("--max-new-tokens", type=positive_int, default=256)
    ap.add_argument("--tie-gap", type=float, default=0.13, help="the largest gap counted as a near tie")
    ap.add_argument("--no-flush", action="store_true", help="do not empty the prefix cache before each trial")
    ap.add_argument("--out", default=None, help="a JSON file for the counts and every row that is not identical")
    args = ap.parse_args()

    rows, inputs = load_prompts(args.data, args.prompts, args.tokenizer)
    ref = load_reference(args.ref, rows, top_logprobs=True)

    def gen(ids: list[int]) -> list[int]:
        payload = {
            "input_ids": ids,
            "sampling_params": {"temperature": 0, "top_k": 1, "max_new_tokens": args.max_new_tokens},
        }
        reply = requests.post(f"http://127.0.0.1:{args.port}/generate", json=payload, timeout=1800)
        reply.raise_for_status()
        data = reply.json()
        raise_if_aborted(data["meta_info"])
        return data["output_ids"]

    counts = collections.Counter()
    others = collections.Counter()
    events = []

    def report() -> None:
        print(f"rows {sum(counts.values())}: {dict(counts)}")
        for key, n in others.most_common():
            kind = "out" if key[4] is None else "other"
            print(f"  {kind} x{n}: question {key[0]} at {key[1]}: ref {key[2]} vs {key[3]}, ref bf16 gap {key[4]}")
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump({"counts": dict(counts), "events": events}, f)

    try:
        with cf.ThreadPoolExecutor(args.concurrency) as pool:
            for trial in range(args.trials):
                if not args.no_flush:
                    flush_cache(args.port)  # every trial prefills the whole set, as the first one did
                started = time.strftime("%H:%M:%S", time.gmtime())
                outs = list(pool.map(gen, inputs))
                line = []
                for row, out in zip(rows, outs):
                    qid = row["question_id"]
                    base = ref[qid]
                    kind, first, gap = classify(base, out, args.tie_gap)
                    counts[kind] += 1
                    if kind == "identical":
                        line.append("=")
                        continue
                    event = {"trial": trial, "question_id": qid, "kind": kind, "first": first, "gap": gap,
                             "lengths": [len(base["output_ids"]), len(out)]}
                    if first is None:  # the same tokens until one of the two ends
                        line.append("<")
                    else:
                        expected, got = base["output_ids"][first], out[first]
                        event.update(expected=expected, got=got)
                        line.append(f"{first}{'~' if kind == 'near_tie' else '!'}")
                        if kind != "near_tie":
                            others[(qid, first, expected, got, None if gap is None else round(gap, 4))] += 1
                    events.append(event)
                ended = time.strftime("%H:%M:%S", time.gmtime())
                print(f"trial {trial:3d} [{started}-{ended} UTC]: {' '.join(line)}", flush=True)
    finally:
        report()  # of the trials that ran, also where a request of a later one failed


if __name__ == "__main__":
    main()
