#!/usr/bin/env python3
"""Throughput and accept length of a running sglang server on first turns (greedy), the shape of EAGLE-4's
own qualification workload.

Sends the first user turn of N conversations, spread over the set's categories, through /generate (chat
template applied client side, temperature 0) at a fixed client concurrency, after a warm pass over the same
prompts: on a serve-mode server that pass also gives the cost model the rounds it needs at this concurrency,
and ends with the batch empty. The prefix cache is emptied before each timed pass
(knowledge/perf_evaluation.md), so that with the radix cache on a pass does not start from the prefixes of
the pass before it. Throughput is generated tokens divided by the elapsed time of a timed pass; the accept
length is generated tokens divided by verify rounds, from the replies' meta_info (none without speculation).
Timed passes that differ by more than 5% get a warning: the server was not steady in each of them.

  EAGLE_HARNESS_TOOLS=<plugin>/tools bench_first_turns.py --port 30000 --data <conversations.jsonl> \\
      --tokenizer <model dir> --concurrency 1 --prompts 22 --max-new-tokens 1024 --passes 2 [--out result.json]
  ... --concurrency 8 --prompts 88 --max-new-tokens 512 --passes 2

--data: SPEED-Bench conversations as JSON lines (question_id, category, turns). Use the ones whose text the
public files carry: the others are one placeholder sentence (SKILL.md, Pitfalls).

A speed is a measurement only with no other job on any GPU of the machine, and with a server log that shows
no out-of-memory retraction and no kernel compiled inside a timed pass (knowledge/perf_evaluation.md).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import statistics
import sys
import time

import requests

from common import (
    add_prompt_arguments,
    flush_cache,
    load_prompts,
    over_capacity,
    positive_int,
    raise_if_aborted,
    server_limits,
)


def one(port: int, ids: list[int], max_new_tokens: int) -> dict:
    payload = {"input_ids": ids, "sampling_params": {"temperature": 0, "top_k": 1, "max_new_tokens": max_new_tokens}}
    start = time.perf_counter()
    reply = requests.post(f"http://127.0.0.1:{port}/generate", json=payload, timeout=7200)
    if not reply.ok:
        raise RuntimeError(f"/generate {reply.status_code}: {reply.text[:2000]}")
    data = reply.json()
    meta = data["meta_info"]
    raise_if_aborted(meta)
    return {
        "tokens": len(data["output_ids"]),
        "latency": time.perf_counter() - start,
        "accept": meta.get("spec_accept_length"),
        "verify_ct": meta.get("spec_verify_ct"),
        "output_ids": data["output_ids"],
    }


def run_pass(port: int, prompts: list[list[int]], max_new_tokens: int, concurrency: int) -> tuple[list[dict], float]:
    """(one row per prompt, elapsed seconds) of the prompts sent at the client concurrency."""
    start = time.perf_counter()
    with cf.ThreadPoolExecutor(concurrency) as pool:
        rows = list(pool.map(lambda ids: one(port, ids, max_new_tokens), prompts))
    return rows, time.perf_counter() - start


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, required=True)
    add_prompt_arguments(ap)
    ap.add_argument("--prompts", type=positive_int, default=22)
    ap.add_argument("--max-new-tokens", type=positive_int, default=1024)
    ap.add_argument("--concurrency", type=positive_int, default=1)
    ap.add_argument("--no-warm", action="store_true", help="no warm pass before the timed ones")
    ap.add_argument("--no-flush", action="store_true", help="do not empty the prefix cache before each timed pass")
    ap.add_argument("--passes", type=positive_int, default=2,
                    help="timed passes, each reported (two or more show whether the server was steady)")
    ap.add_argument("--out", default=None, help="a JSON file for the results and the last timed pass's rows")
    args = ap.parse_args()

    _, prompts = load_prompts(args.data, args.prompts, args.tokenizer)
    why = over_capacity(server_limits(args.port), args.concurrency)
    if why:
        print(f"warning: {why}; the passes measure a queue, not a batch of that size", file=sys.stderr, flush=True)
    if not args.no_warm:
        _, warm = run_pass(args.port, prompts, args.max_new_tokens, args.concurrency)
        print(f"warm pass {warm:.1f}s", flush=True)
    results, rows = [], []
    for _ in range(args.passes):
        if not args.no_flush:
            flush_cache(args.port)  # the pass before sent the same prompts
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
            "p50_latency": statistics.median(r["latency"] for r in rows),
            "max_latency": max(r["latency"] for r in rows),
        }
        results.append(line)
        print(json.dumps(line), flush=True)
    speeds = [line["tok_per_s"] for line in results]
    if max(speeds) > 1.05 * min(speeds):
        # A serve-mode server that was still measuring this batch size decodes plainly for the rest of a pass.
        print(f"warning: the timed passes differ by {max(speeds) / min(speeds) - 1:.0%}: the server was not in a "
              "steady state in each of them (SKILL.md, Pitfalls); run more passes", file=sys.stderr, flush=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"args": vars(args), "results": results, "rows": rows}, f)


if __name__ == "__main__":
    main()
