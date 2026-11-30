#!/usr/bin/env python3
"""Throughput and accept length of a running sglang server on first turns (greedy), the shape of EAGLE-4's
own qualification workload.

Sends the first user turn of N conversations, spread over the set's categories, through /generate (chat
template applied client side, temperature 0) at a fixed client concurrency, after a warm pass over the same
prompts. Throughput is generated tokens divided by the elapsed time of a timed pass; the accept length is
generated tokens divided by verify rounds, from the replies' meta_info.

  EAGLE_HARNESS_TOOLS=<plugin>/tools bench_first_turns.py --port 30000 --data <conversations.jsonl> \
      --tokenizer <model dir> --concurrency 1 --prompts 22 --max-new-tokens 1024 --passes 2 [--out result.json]
  ... --concurrency 8 --prompts 88 --max-new-tokens 512 --passes 2

--data: SPEED-Bench conversations as JSON lines (question_id, category, turns). Use the ones whose text the
public files carry: the others are one placeholder sentence (SKILL.md, Pitfalls).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import statistics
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


def one(port: int, ids: list[int], max_new_tokens: int) -> dict:
    payload = {"input_ids": ids, "sampling_params": {"temperature": 0, "top_k": 1, "max_new_tokens": max_new_tokens}}
    start = time.perf_counter()
    reply = requests.post(f"http://127.0.0.1:{port}/generate", json=payload, timeout=7200)
    if not reply.ok:
        raise RuntimeError(f"/generate {reply.status_code}: {reply.text[:2000]}")
    data = reply.json()
    meta = data["meta_info"]
    return {
        "tokens": len(data["output_ids"]),
        "latency": time.perf_counter() - start,
        "accept": meta.get("spec_accept_length"),
        "verify_ct": meta.get("spec_verify_ct"),
        "output_ids": data["output_ids"],
    }


def run_pass(port: int, prompts: list[list[int]], max_new_tokens: int, concurrency: int):
    start = time.perf_counter()
    with cf.ThreadPoolExecutor(concurrency) as pool:
        rows = list(pool.map(lambda ids: one(port, ids, max_new_tokens), prompts))
    return rows, time.perf_counter() - start


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--data", required=True, help="conversations as JSON lines")
    ap.add_argument("--tokenizer", default=os.environ.get("MODEL"), required="MODEL" not in os.environ,
                    help="the target's tokenizer directory (default: $MODEL)")
    ap.add_argument("--prompts", type=int, default=22)
    ap.add_argument("--max-new-tokens", type=int, default=1024)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--no-warm", action="store_true")
    ap.add_argument("--passes", type=int, default=1, help="timed passes (each reported)")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer)
    prompts = [gp.encode_prompt(tokenizer, row) for row in gp.load_prompts(args.data, args.prompts)]
    if not args.no_warm:
        _, warm = run_pass(args.port, prompts, args.max_new_tokens, args.concurrency)
        print(f"warm pass {warm:.1f}s", flush=True)
    results = []
    for _ in range(args.passes):
        rows, wall = run_pass(args.port, prompts, args.max_new_tokens, args.concurrency)
        tokens = sum(r["tokens"] for r in rows)
        verify = sum(r["verify_ct"] or 0 for r in rows)
        line = {
            "concurrency": args.concurrency,
            "prompts": len(prompts),
            "max_new_tokens": args.max_new_tokens,
            "tokens": tokens,
            "wall": wall,
            "tok_per_s": tokens / wall,
            "accept_len": tokens / verify if verify else None,
            "mean_latency": statistics.mean(r["latency"] for r in rows),
        }
        results.append(line)
        print(json.dumps(line), flush=True)
    if args.out:
        with open(args.out, "w") as f:
            json.dump({"args": vars(args), "results": results, "rows": rows}, f)


if __name__ == "__main__":
    main()
