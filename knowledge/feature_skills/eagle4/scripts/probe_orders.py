#!/usr/bin/env python3
"""The logprob gap between two tokens at one position of one row, for several arrival orders of a set of
prompts, on several servers. The arrival order fixes how the chunked prefill packs the prompts, and with it
the bf16 numbers a near-tie turns on: put the same orders to the speculative server and to the one without
speculation, and a flip the baseline shows too is not the feature's (knowledge/known_issues.md KI-007).
Start the servers with SGLANG_ROCM_GDN_ONLINE_MXFP4=0 (KI-008).

  EAGLE_HARNESS_TOOLS=<plugin>/tools probe_orders.py --servers spec=30000 nospec=30001 \\
      --data <conversations.jsonl> --tokenizer <model dir> --ref <reference run.json> \\
      --tags 04000 05000 07000 09000 10000 11000 --watch 11000 --index 48 --tokens 16 15 \\
      [--orders 24] [--seed 7] [--max-new-tokens 64] [--out orders.json]

Runs probe_order.py (next to this file) once per order and server, and prints one line per order: on each
server the token the watched row has at --index and the gap between the two --tokens there (n/a where one of
them is not among the row's top 5 logprobs). A probe that fails is a cell with a question mark, and the
exit status is then 1.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import random
import subprocess
import sys

from common import add_prompt_arguments, positive_int

PROBE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe_order.py")


def server(text: str) -> tuple[str, str]:
    """An argparse type: name=port."""
    name, _, port = text.partition("=")
    if not name or not port.isdigit():
        raise argparse.ArgumentTypeError(f"{text}: expected name=port")
    return name, port


def sample_orders(tags: list[str], count: int, seed: int) -> list[tuple[str, ...]]:
    """`count` distinct orders of the tags, the same for a seed; every order where there are no more than `count`."""
    rng = random.Random(seed)
    total = math.factorial(len(tags))
    if count >= total:
        return list(itertools.permutations(tags))
    if total <= 40320:  # up to 8 tags: draw from the list of every order
        return rng.sample(list(itertools.permutations(tags)), count)
    orders: dict[tuple[str, ...], None] = {}  # more tags: draw shuffles until `count` differ
    while len(orders) < count:
        orders[tuple(rng.sample(tags, len(tags)))] = None
    return list(orders)


def probe(args: argparse.Namespace, port: str, order: tuple[str, ...]) -> dict:
    """What probe_order.py reads on one server under one order, or {"error": the end of its output}."""
    out = subprocess.run(
        [
            sys.executable, "-B", PROBE, "--port", port, "--data", args.data, "--tokenizer", args.tokenizer,
            "--prompts", str(len(args.tags)), "--ref", args.ref, "--order", *order,
            "--watch", args.watch, "--index", str(args.index), "--max-new-tokens", str(args.max_new_tokens),
            "--repeat", "1", "--logprobs", "--json",
        ],
        capture_output=True,
        text=True,
    )
    try:
        if out.returncode != 0:
            raise ValueError(f"exit status {out.returncode}")
        record = json.loads(out.stdout.strip().splitlines()[-1])
        logprob = {token: value for value, token in record["top"]}
        a, b = args.tokens
        return {
            "token": record["token"],
            "first_divergence": record["first_divergence"],
            "gap": logprob[a] - logprob[b] if a in logprob and b in logprob else None,
        }
    except (ValueError, IndexError, KeyError, TypeError):  # it failed, or its last line is no reading
        return {"error": (out.stdout + out.stderr).strip()[-300:]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--servers", nargs="+", required=True, type=server, metavar="NAME=PORT")
    add_prompt_arguments(ap)
    ap.add_argument("--ref", required=True, help="the reference run the outputs are compared with")
    ap.add_argument("--tags", nargs="+", required=True, help="a part of each row's question_id, unique in the set")
    ap.add_argument("--watch", required=True, help="the tag of the row to read")
    ap.add_argument("--index", type=int, required=True, help="the output position to read, from 0")
    ap.add_argument("--tokens", type=int, nargs=2, required=True, metavar="ID",
                    help="the two token ids whose gap is printed")
    ap.add_argument("--orders", type=positive_int, default=24, help="how many arrival orders to try")
    ap.add_argument("--seed", type=int, default=7, help="of the draw of the orders")
    ap.add_argument("--max-new-tokens", type=positive_int, default=64)
    ap.add_argument("--out", default=None, help="a JSON file for every order's readings")
    args = ap.parse_args()
    if len({name for name, _ in args.servers}) != len(args.servers):
        ap.error("--servers: the names must differ")
    if len(set(args.tags)) != len(args.tags):
        ap.error("--tags must differ")
    if args.watch not in args.tags:
        ap.error("--watch must be one of --tags")
    if not 0 <= args.index < args.max_new_tokens:
        ap.error("--index must be below --max-new-tokens")

    results = {}
    for order in sample_orders(args.tags, args.orders, args.seed):
        row = {name: probe(args, port, order) for name, port in args.servers}
        results[" ".join(order)] = row
        cells = []
        for name, reading in row.items():
            if "error" in reading:
                cells.append(f"{name}: ? {reading['error'][-80:]!r}")
                continue
            gap = "n/a" if reading["gap"] is None else f"{reading['gap']:+.3f}"
            first = reading["first_divergence"]
            early = f" (diverged at {first})" if first is not None and first < args.index else ""
            cells.append(f"{name}: {reading['token']} gap {gap}{early}")
        print(" ".join(order), "|", " | ".join(f"{cell:44s}" for cell in cells), flush=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
    failed = sum("error" in reading for row in results.values() for reading in row.values())
    if failed:
        sys.exit(f"{failed} probes failed (the cells with a question mark)")


if __name__ == "__main__":
    main()
