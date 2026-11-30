#!/usr/bin/env python3
"""The logprob gap between two tokens at one position of one row, for several arrival orders of a set of
prompts, on several servers. The arrival order fixes how the chunked prefill packs the prompts, and with it
the bf16 numbers a near-tie turns on: put the same orders to the speculative server and to the one without
speculation, and a flip the baseline shows too is not the feature's (knowledge/known_issues.md KI-007).

  EAGLE_HARNESS_TOOLS=<plugin>/tools probe_orders.py --servers spec=30000 nospec=30001 \\
      --data <conversations.jsonl> --tokenizer <model dir> --ref <reference run.json> \\
      --tags 04000 05000 07000 09000 10000 11000 --watch 11000 --index 48 --tokens 16 15 \\
      [--orders 24] [--seed 7] [--out orders.json]

Runs probe_order.py (next to this file) once per order and server, and prints one line per order.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import random
import re
import subprocess
import sys

PROBE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe_order.py")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--servers", nargs="+", required=True, help="name=port")
    ap.add_argument("--data", required=True)
    ap.add_argument("--ref", required=True, help="the reference run the outputs are compared with")
    ap.add_argument("--tokenizer", default=os.environ.get("MODEL"), required="MODEL" not in os.environ)
    ap.add_argument("--tags", nargs="+", required=True, help="a part of each row's question_id, unique in the set")
    ap.add_argument("--watch", required=True, help="the tag of the row to read")
    ap.add_argument("--index", type=int, required=True, help="the output position to read")
    ap.add_argument("--tokens", type=int, nargs=2, required=True, help="the two token ids whose gap is printed")
    ap.add_argument("--orders", type=int, default=24)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    random.seed(args.seed)
    orders = random.sample(list(itertools.permutations(args.tags)), args.orders)
    servers = [s.split("=") for s in args.servers]
    results = {}
    pattern = re.compile(
        rf"{re.escape(args.watch)}\[{args.index}\]=(\d+) first divergence (\S+) "
        r"top \[\((-?[\d.]+), (\d+)\), \((-?[\d.]+), (\d+)\)"
    )
    for order in orders:
        row = {}
        for name, port in servers:
            out = subprocess.run(
                [
                    sys.executable, "-B", PROBE, "--port", port, "--data", args.data, "--tokenizer", args.tokenizer,
                    "--prompts", str(len(args.tags)), "--ref", args.ref, "--order", *order,
                    "--watch", args.watch, "--index", str(args.index), "--repeat", "1", "--logprobs",
                ],
                capture_output=True,
                text=True,
            )
            m = pattern.search(out.stdout)
            if not m:
                row[name] = {"error": (out.stdout + out.stderr)[-300:]}
                continue
            tok, first, lp1, t1, lp2, t2 = m.groups()
            lp = {int(t1): float(lp1), int(t2): float(lp2)}
            a, b = args.tokens
            row[name] = {
                "token": int(tok),
                "first_divergence": None if first == "None" else int(first),
                "gap": (lp[a] - lp[b]) if a in lp and b in lp else None,
            }
        results[" ".join(order)] = row
        cells = []
        for name, _ in servers:
            r = row[name]
            if "error" in r:
                cells.append(f"{name}: ? {r['error'][-80:]!r}")
                continue
            gap = "n/a" if r["gap"] is None else f"{r['gap']:+.3f}"
            early = r["first_divergence"] is not None and r["first_divergence"] < args.index
            cells.append(f"{name}: {r['token']} gap {gap}" + (f" (diverged at {r['first_divergence']})" if early else ""))
        print(" ".join(order), "|", " | ".join(f"{c:44s}" for c in cells), flush=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)


if __name__ == "__main__":
    main()
