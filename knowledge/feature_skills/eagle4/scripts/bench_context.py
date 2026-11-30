#!/usr/bin/env python3
"""Decode throughput at long contexts: prompts of about N tokens, then 400 new tokens each.

One request at a time by default; with --concurrency C, C requests with distinct prompts of that length at once.
Decode speed is measured from the streamed chunks, so the prefill is left out: for one request from its first
chunk to its last, for C requests over the window in which all of them decode (from the last request's first
chunk to the first request's last one), as the tokens all of them produced in it.

  bench_context.py --port 30000 [--contexts 1000 4000 8000 16000 23000 30000] [--concurrency 8]

The prompts are generated text (no data set): a context is "about N tokens", and each line prints the
prompt tokens the server counted. A context runs once warm, at the measured concurrency and length; then, after
the prefix cache is emptied (knowledge/perf_evaluation.md), the measured run, and on a speculative server a probe
run: the same requests for 64 tokens more, which the server's context must have room for.

The probe tells whether the measured run was the steady state of its batch size. A serve-mode server measures
a batch size before it serves it: speculative rounds, then plain decode, and a request decoded plainly does not
speculate again (SKILL.md, Pitfalls). Each reply ends with the verify rounds the server counted for it, and a
token decoded plainly is a round of its own (but for a request's first token, which its prefill gives): where
the probe's 64 tokens took 64 rounds more, or the probe took fewer rounds than the measured run, plain decode
had taken over, and both runs are sent again (--tries), each after the prefix cache is emptied, so that both
start alike. The counts are the server's, so the way it cuts a stream into chunks does not matter. They do not
show a cost model that is comparing two tree sizes.

A context that fails (too long for the server, an aborted or cut stream, no window in which all requests
decode, no steady state) is told and skipped, and the exit status is then 1; where /server_info shows that the
server cannot run the requests at once, a warning says so first.

A speed is a measurement only with no other job on any GPU of the machine, and with a server log that shows
no out-of-memory retraction and no kernel compiled inside the measured run (knowledge/perf_evaluation.md).
"""

from __future__ import annotations

import argparse
import bisect
import concurrent.futures as cf
import json
import sys
import time
from typing import List, Optional, Tuple

import requests

from common import flush_cache, over_capacity, positive_int, raise_if_aborted, server_limits

CHUNK = (
    "The quarterly report covers revenue, logistics, staffing and research. "
    "Section {i} lists the figures for region {i}: sales rose {i} percent while costs fell. "
)


def prompt_of(tokens: int, stream: int = 0) -> str:
    # about 37 tokens per chunk with the Qwen tokenizer (the section numbers take several tokens)
    head = f"Report number {stream} of the series.\n" if stream else ""
    body = "".join(CHUNK.format(i=i) for i in range(1, max(2, tokens // 37)))
    return head + body + "\n\nWrite a long, detailed commentary on the report above, section by section.\n"


# One streamed request: its prompt tokens, the time of each chunk, the completion tokens at each chunk, and the
# verify rounds the server counted for it (None on a server without speculation).
Stream = Tuple[int, List[float], List[int], Optional[int]]

# Tokens a probe run generates beyond the measured one: enough that speculation cannot take a round for each.
PROBE_EXTRA = 64


def stream_one(port: int, text: str, new_tokens: int) -> Stream:
    """One request, streamed to its end."""
    body = {
        "text": text,
        "sampling_params": {"temperature": 0, "max_new_tokens": new_tokens, "ignore_eos": True},
        "stream": True,
    }
    times, counts, prompt_tokens, rounds = [], [], 0, None
    with requests.post(f"http://127.0.0.1:{port}/generate", json=body, stream=True, timeout=3600) as reply:
        reply.raise_for_status()
        for line in reply.iter_lines():
            if not line.startswith(b"data: ") or line == b"data: [DONE]":
                continue
            now = time.perf_counter()
            chunk = json.loads(line[6:])
            if "meta_info" not in chunk:  # e.g. the prompt is longer than the context window
                raise RuntimeError(f"server error: {str(chunk)[:300]}")
            meta = chunk["meta_info"]
            raise_if_aborted(meta)  # an aborted stream is no throughput sample
            times.append(now)
            counts.append(meta["completion_tokens"])
            prompt_tokens = meta["prompt_tokens"]
            rounds = meta.get("spec_verify_ct", rounds)  # in the last chunk of a request that speculated
    if not times:
        raise RuntimeError("the server streamed no chunk")
    if counts[-1] != new_tokens:  # ignore_eos: a stream that ran to its end has every token asked for
        raise RuntimeError(f"the stream ended after {counts[-1]} of {new_tokens} tokens")
    return prompt_tokens, times, counts, rounds


def run_streams(port: int, context: int, new_tokens: int, concurrency: int) -> list[Stream]:
    """`concurrency` requests at once, each with its own prompt of about `context` tokens."""
    with cf.ThreadPoolExecutor(concurrency) as pool:
        return list(pool.map(lambda k: stream_one(port, prompt_of(context, k), new_tokens), range(concurrency)))


def unsteady(measured: list[Stream], probe: list[Stream], extra: int) -> str | None:
    """Why the measured run was not the steady state of its batch size, or None where the server's counts show
    none. `probe` is a run of the same requests that generated `extra` tokens more."""
    for (_, _, counts, rounds), (_, _, probe_counts, probe_rounds) in zip(measured, probe):
        if rounds is None and probe_rounds is None:
            continue  # this request ran without speculation in both
        if rounds is None or probe_rounds is None:
            return "one of the two runs counted verify rounds and the other none"
        # Plain decode: a verify round for every token but the first, which the prefill gives.
        plain, probe_plain = rounds >= counts[-1] - 1, probe_rounds >= probe_counts[-1] - 1
        if plain != probe_plain:
            return "one of the two runs decoded plainly and the other speculated"
        if plain:
            continue  # the cost model serves this batch size without speculation
        if probe_rounds - rounds >= extra:
            return f"the probe's {extra} more tokens took {probe_rounds - rounds} verify rounds: plain decode had taken over"
        if probe_rounds < 0.95 * rounds:  # the same tokens take a few rounds more or fewer from run to run, not this
            return f"the probe took {probe_rounds} verify rounds, the shorter measured run {rounds}: it held plain decode"
    return None


def decode_speed(streams: list[Stream]) -> tuple[int, int, float]:
    """(prompt tokens of a request, tokens counted, tokens per second) of the requests of a run decoding together."""
    start = max(times[0] for _, times, _, _ in streams)
    end = min(times[-1] for _, times, _, _ in streams)
    if end <= start:
        raise RuntimeError(
            "the requests never decoded together: the server queued some of them (its capacity), or --new-tokens "
            "is too small for the last one to start before the first one ends"
        )
    tokens = 0
    for _, times, counts, _ in streams:
        # What the request produced in the window: its count at the last chunk the window holds, less its count
        # when the window opened. Every request has a chunk at or before `start`, so neither index is negative.
        opened = bisect.bisect_right(times, start) - 1
        closed = bisect.bisect_right(times, end) - 1
        tokens += counts[closed] - counts[opened]
    return streams[0][0], tokens, tokens / (end - start)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--contexts", type=positive_int, nargs="+", default=[1000, 8000, 16000, 30000],
                    help="prompt lengths in tokens, about")
    ap.add_argument("--new-tokens", type=positive_int, default=400, help="tokens generated after each prompt")
    ap.add_argument("--concurrency", type=positive_int, default=1, help="requests decoding together")
    ap.add_argument("--no-flush", action="store_true",
                    help="do not empty the prefix cache before each measured run and each probe run")
    ap.add_argument("--tries", type=positive_int, default=6,
                    help="measured runs a context may take until a probe run shows a steady state")
    args = ap.parse_args()
    limits = server_limits(args.port)
    try:
        run_streams(args.port, 1000, 64, 1)  # warm
    except (RuntimeError, requests.RequestException) as error:
        sys.exit(f"the first request failed: {error}")
    failed = 0
    for context in args.contexts:
        over = over_capacity(limits, args.concurrency, context + args.new_tokens)
        if over:
            print(f"warning, context ~{context} tokens: {over}; some will queue", file=sys.stderr, flush=True)
        try:
            # Warm at the measured concurrency and length: the kernels of this shape, and on a serve-mode
            # server the first rounds its cost model needs for this batch size. Every run ends with the batch empty.
            run_streams(args.port, context, args.new_tokens, args.concurrency)
            why: str | None = None
            for _ in range(args.tries):
                if not args.no_flush:
                    flush_cache(args.port)  # the measured run prefills its prompts, as on a server that never saw them
                streams = run_streams(args.port, context, args.new_tokens, args.concurrency)
                if all(rounds is None for _, _, _, rounds in streams):
                    why = None  # no speculation: no cost model to settle
                    break
                if not args.no_flush:
                    flush_cache(args.port)  # the probe starts as the measured run did, or their rounds would differ
                probe = run_streams(args.port, context, args.new_tokens + PROBE_EXTRA, args.concurrency)
                why = unsteady(streams, probe, PROBE_EXTRA)
                if why is None:
                    break
            if why is not None:
                raise RuntimeError(f"no steady state in {args.tries} measured runs: {why} (raise --tries)")
            prompt_tokens, tokens, speed = decode_speed(streams)
        except (RuntimeError, requests.RequestException) as error:  # this context failed: go on with the next
            failed += 1
            print(f"context ~{context} tokens: {error}", flush=True)
            continue
        at = f" x {args.concurrency} requests" if args.concurrency > 1 else ""
        counted = [(counts[-1], rounds) for _, _, counts, rounds in streams if rounds is not None]
        accept = f", accept length {sum(t for t, _ in counted) / sum(r for _, r in counted):.2f}" if counted else ""
        print(f"context {prompt_tokens:6d} tokens{at}: {speed:7.1f} tok/s decode ({tokens} tokens counted{accept})",
              flush=True)
    if failed:
        sys.exit(f"{failed} of {len(args.contexts)} contexts were not measured")


if __name__ == "__main__":
    main()
