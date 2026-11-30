#!/usr/bin/env python3
"""Send a parity set in a fixed arrival order (so that the chunked prefill packs it the same way every time) and
report one row's token and top logprobs at a position.

  EAGLE_HARNESS_TOOLS=<plugin>/tools probe_order.py --port 30000 --data <conversations.jsonl> \
      --tokenizer <model dir> --prompts 6 --ref <reference run.json> \
      --order 07000 04000 09000 10000 11000 05000 --watch 11000 --index 48 [--repeat 3] [--stagger 0.05] [--logprobs]

--order and --watch name rows by a part of their question_id that no other row of the set has.

The first request is sent alone; the others follow --stagger seconds apart while its prompt is being prefilled, so
they queue in that order.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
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
    ap.add_argument("--ref", required=True)
    ap.add_argument("--order", nargs="+", required=True)
    ap.add_argument("--watch", required=True)
    ap.add_argument("--index", type=int, required=True)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--stagger", type=float, default=0.05)
    ap.add_argument("--tokens", type=int, default=64)
    ap.add_argument("--logprobs", action="store_true")
    ap.add_argument("--tokenizer", default=os.environ.get("MODEL"), required="MODEL" not in os.environ,
                    help="the target's tokenizer directory (default: $MODEL)")
    args = ap.parse_args()

    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(args.tokenizer)
    rows = gp.load_prompts(args.data, args.prompts)
    ref = {r["question_id"]: r for r in json.load(open(args.ref))["results"]}
    by_tag = {}
    for row in rows:
        tag = next(t for t in args.order if t in row["question_id"])
        by_tag[tag] = (row["question_id"], gp.encode_prompt(tok, row))
    watch_qid = by_tag[args.watch][0]
    expected = ref[watch_qid]["output_ids"]

    def gen(tag, out):
        qid, ids = by_tag[tag]
        payload = {"input_ids": ids, "sampling_params": {"temperature": 0, "top_k": 1, "max_new_tokens": args.tokens}}
        if args.logprobs and tag == args.watch:
            payload.update(return_logprob=True, top_logprobs_num=5)
        reply = requests.post(f"http://127.0.0.1:{args.port}/generate", json=payload, timeout=900)
        reply.raise_for_status()
        out[tag] = reply.json()

    for trial in range(args.repeat):
        out, threads = {}, []
        started = time.strftime("%H:%M:%S", time.gmtime())
        for tag in args.order:
            t = threading.Thread(target=gen, args=(tag, out))
            t.start()
            threads.append(t)
            time.sleep(args.stagger)
        for t in threads:
            t.join()
        ids = out[args.watch]["output_ids"]
        first = next((i for i, (a, b) in enumerate(zip(ids, expected)) if a != b), None)
        line = f"[{started} UTC] {args.watch}[{args.index}]={ids[args.index]} first divergence {first}"
        if args.logprobs:
            top = out[args.watch]["meta_info"]["output_top_logprobs"][args.index]
            line += f" top {[(round(lp, 3), t) for lp, t, *_ in top[:3]]}"
        print(line, flush=True)


if __name__ == "__main__":
    main()
