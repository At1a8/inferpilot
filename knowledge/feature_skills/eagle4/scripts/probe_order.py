#!/usr/bin/env python3
"""Send a parity set in a fixed arrival order (so that the chunked prefill packs it the same way every time) and
report one row's token and top logprobs at a position.

  EAGLE_HARNESS_TOOLS=<plugin>/tools probe_order.py --port 30000 --data <conversations.jsonl> \\
      --tokenizer <model dir> --prompts 6 --ref <reference run.json> \\
      --order 07000 04000 09000 10000 11000 05000 --watch 11000 --index 48 [--repeat 3] [--stagger 0.05] \\
      [--max-new-tokens 64] [--logprobs] [--json]

--order and --watch name rows by a part of their question_id that no other row of the set has; a row --order
leaves out is not sent. --ref: a run of the plugin's tools/greedy_parity.py with the same --data and --prompts.
Start the servers with SGLANG_ROCM_GDN_ONLINE_MXFP4=0 (knowledge/known_issues.md KI-008).

The server's prefix cache is emptied before each repeat. The first request is sent alone; the others follow
--stagger seconds apart while its prompt is being prefilled, so they queue in that order. One line per repeat:
the watched row's token at --index, where its output first leaves the reference, and with --logprobs its top
logprobs there; with --json the same as one JSON object.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time

import requests

from common import add_prompt_arguments, flush_cache, load_prompts, load_reference, positive_int, raise_if_aborted


def rows_by_tag(rows: list[dict], order: list[str]) -> dict[str, int]:
    """{tag: index of the row it names}: each tag names one row of the set, and no row twice."""
    by_tag = {}
    for tag in order:
        hits = [k for k, row in enumerate(rows) if tag in str(row["question_id"])]
        if len(hits) != 1:
            sys.exit(f"--order {tag}: it is part of the question_id of {len(hits)} rows of the set, not of one")
        if hits[0] in by_tag.values():
            sys.exit(f"--order {tag}: it names a row that an earlier tag names")
        by_tag[tag] = hits[0]
    return by_tag


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, required=True)
    add_prompt_arguments(ap)
    ap.add_argument("--prompts", type=positive_int, default=6, help="rows of the set")
    ap.add_argument("--ref", required=True, help="the reference run the watched row is compared with")
    ap.add_argument("--order", nargs="+", required=True, help="the rows to send, in their order of arrival")
    ap.add_argument("--watch", required=True, help="the row to read")
    ap.add_argument("--index", type=int, required=True, help="the output position to read, from 0")
    ap.add_argument("--repeat", type=positive_int, default=3)
    ap.add_argument("--stagger", type=float, default=0.05, help="seconds between two requests")
    ap.add_argument("--max-new-tokens", type=positive_int, default=64)
    ap.add_argument("--logprobs", action="store_true", help="read the watched row's top 5 logprobs at --index")
    ap.add_argument("--json", action="store_true", help="print one JSON object per repeat")
    ap.add_argument("--no-flush", action="store_true", help="do not empty the prefix cache before each repeat")
    args = ap.parse_args()
    if args.watch not in args.order:
        ap.error("--watch must be one of --order")
    if args.stagger < 0:
        ap.error("--stagger must not be negative")
    if not 0 <= args.index < args.max_new_tokens:
        ap.error("--index must be below --max-new-tokens")

    rows, inputs = load_prompts(args.data, args.prompts, args.tokenizer)
    by_tag = rows_by_tag(rows, args.order)
    watched = rows[by_tag[args.watch]]
    expected = load_reference(args.ref, [watched])[watched["question_id"]]["output_ids"]

    def gen(tag: str, out: dict) -> None:
        payload = {
            "input_ids": inputs[by_tag[tag]],
            "sampling_params": {"temperature": 0, "top_k": 1, "max_new_tokens": args.max_new_tokens},
        }
        if args.logprobs and tag == args.watch:
            payload.update(return_logprob=True, top_logprobs_num=5)
        try:
            reply = requests.post(f"http://127.0.0.1:{args.port}/generate", json=payload, timeout=900)
            reply.raise_for_status()
            data = reply.json()
            raise_if_aborted(data["meta_info"])
            out[tag] = data
        except Exception as error:  # noqa: BLE001 - whatever fails in a worker, the main thread tells it
            out[tag] = error

    for _ in range(args.repeat):
        if not args.no_flush:
            flush_cache(args.port)  # the order packs the prefill only of prompts the server has not cached
        out, threads = {}, []
        started = time.strftime("%H:%M:%S", time.gmtime())
        for k, tag in enumerate(args.order):
            if k:
                time.sleep(args.stagger)
            thread = threading.Thread(target=gen, args=(tag, out))
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join()
        failed = [f"{tag}: {reply}" for tag, reply in out.items() if isinstance(reply, Exception)]
        if failed:
            sys.exit("a request failed: " + "; ".join(failed))
        ids = out[args.watch]["output_ids"]
        if args.index >= len(ids):
            sys.exit(f"the watched row ended after {len(ids)} tokens: it has no position {args.index}")
        first = next((i for i, (a, b) in enumerate(zip(ids, expected)) if a != b), None)
        top = None
        if args.logprobs:
            rows_top = out[args.watch]["meta_info"]["output_top_logprobs"]
            top = [[logprob, token] for logprob, token, *_ in rows_top[args.index]]
        if args.json:
            record = {"watch": args.watch, "index": args.index, "token": ids[args.index], "first_divergence": first,
                      "top": top, "started_utc": started}
            print(json.dumps(record), flush=True)
            continue
        line = f"[{started} UTC] {args.watch}[{args.index}]={ids[args.index]} first divergence {first}"
        if top is not None:
            line += f" top {[(round(logprob, 3), token) for logprob, token in top[:3]]}"
        print(line, flush=True)


if __name__ == "__main__":
    main()
