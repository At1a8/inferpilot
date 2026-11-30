#!/usr/bin/env python3
"""Decode throughput at long contexts: prompts of about N tokens, then 400 new tokens each.

One request at a time by default; with --concurrency C, C requests with distinct prompts of that length at once.
Decode speed is measured from the streamed chunks, so the prefill is left out: for one request from its first
chunk to its last, for C requests over the window in which all of them decode (from the last request's first
chunk to the first request's last one), as the tokens all of them produced in it.

  bench_context.py --port 30000 [--contexts 1000 4000 8000 16000 23000 30000] [--concurrency 8]

The prompts are generated text (no data set): a context is "about N tokens", and each line prints the
prompt tokens the server counted. Each context first runs warm, at the measured concurrency and length, until
two runs in a row decode the same way: several tokens a chunk up to the end, or one token a chunk throughout.
A serve-mode server measures a batch size before it serves it (speculative rounds, then plain decode, and a
request decoded plainly stays so: SKILL.md, Pitfalls), so a run that turns to one token a chunk, or one run
alone that is plain, may be that measurement. Then, after the prefix cache is emptied
(knowledge/perf_evaluation.md), the measured run, which is refused unless it decodes as the warm runs did. A
context that fails (too long for the server, an aborted or cut stream, no window in which all requests
decode, a cost model that has not decided) is told and skipped, and the exit status is then 1; where
/server_info shows that the server cannot run the requests at once, a warning says so first.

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


def stream_one(port: int, text: str, new_tokens: int) -> tuple[int, list[float], list[int]]:
    """(prompt tokens, chunk times, completion tokens at each chunk) of one streamed request."""
    body = {
        "text": text,
        "sampling_params": {"temperature": 0, "max_new_tokens": new_tokens, "ignore_eos": True},
        "stream": True,
    }
    times, counts, prompt_tokens = [], [], 0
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
    if not times:
        raise RuntimeError("the server streamed no chunk")
    if counts[-1] != new_tokens:  # ignore_eos: a stream that ran to its end has every token asked for
        raise RuntimeError(f"the stream ended after {counts[-1]} of {new_tokens} tokens")
    return prompt_tokens, times, counts


def run_streams(port: int, context: int, new_tokens: int, concurrency: int) -> list[tuple[int, list[float], list[int]]]:
    """`concurrency` requests at once, each with its own prompt of about `context` tokens."""
    with cf.ThreadPoolExecutor(concurrency) as pool:
        return list(pool.map(lambda k: stream_one(port, prompt_of(context, k), new_tokens), range(concurrency)))


# One-token chunks in a row up to a stream's end that are plain decode, not the spread of accept lengths.
PLAIN_RUN = 32


def stream_mode(counts: list[int]) -> str:
    """How a request decoded, from the tokens of its chunks: "speculative" (several tokens a chunk up to its
    end), "plain" (one token a chunk throughout) or "turned" (several tokens a chunk, then one a chunk to the end).

    A serve-mode server measures a batch size before it serves it: speculative rounds, then plain decode, and a
    request decoded plainly does not speculate again (SKILL.md, Pitfalls). A stream that turned holds that
    measurement, however few speculative chunks came first, and so may one that is plain throughout: the
    requests that arrive while plain decode is being measured stay plain to their end.
    """
    steps = [after - before for before, after in zip(counts, counts[1:])]
    if all(step <= 1 for step in steps):
        return "plain"
    tail = 0
    for step in reversed(steps):
        if step > 1:
            break
        tail += 1
    return "turned" if tail >= PLAIN_RUN else "speculative"


def run_mode(streams: list[tuple[int, list[float], list[int]]]) -> str:
    """The way every request of a run decoded, or "mixed" where they differ."""
    modes = {stream_mode(counts) for _, _, counts in streams}
    return modes.pop() if len(modes) == 1 else "mixed"


def decode_speed(streams: list[tuple[int, list[float], list[int]]]) -> tuple[int, int, float]:
    """(prompt tokens of a request, tokens counted, tokens per second) of the requests of a run decoding together."""
    start = max(times[0] for _, times, _ in streams)
    end = min(times[-1] for _, times, _ in streams)
    if end <= start:
        raise RuntimeError(
            "the requests never decoded together: the server queued some of them (its capacity), or --new-tokens "
            "is too small for the last one to start before the first one ends"
        )
    tokens = 0
    for _, times, counts in streams:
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
    ap.add_argument("--no-flush", action="store_true", help="do not empty the prefix cache before each measured run")
    ap.add_argument("--warm-runs", type=positive_int, default=8,
                    help="warm runs a context may take until two in a row decode the same way (at least 2)")
    args = ap.parse_args()
    if args.warm_runs < 2:
        ap.error("--warm-runs must be at least 2: a context is warm when two runs in a row decode the same way")
    limits = server_limits(args.port)
    try:
        run_streams(args.port, 1000, 64, 1)  # warm
    except (RuntimeError, requests.RequestException) as error:
        sys.exit(f"the first request failed: {error}")
    failed = 0
    for context in args.contexts:
        why = over_capacity(limits, args.concurrency, context + args.new_tokens)
        if why:
            print(f"warning, context ~{context} tokens: {why}; some will queue", file=sys.stderr, flush=True)
        try:
            # Warm at the measured concurrency and length: the kernels of this shape, and on a serve-mode
            # server the rounds its cost model needs for this batch size. Each run ends with the batch empty.
            # Warm is two runs in a row that decode the same way, speculative or plain, with no turn in them.
            modes: list[str] = []
            for _ in range(args.warm_runs):
                modes.append(run_mode(run_streams(args.port, context, args.new_tokens, args.concurrency)))
                if modes[-2:] in (["speculative"] * 2, ["plain"] * 2):
                    break
            else:
                raise RuntimeError(
                    f"no two warm runs in a row decoded the same way ({', '.join(modes)}): the server's cost "
                    "model has not decided for this batch size (raise --warm-runs)"
                )
            if not args.no_flush:
                flush_cache(args.port)  # the measured run prefills its prompts, as on a server that never saw them
            streams = run_streams(args.port, context, args.new_tokens, args.concurrency)
            mode = run_mode(streams)
            if mode != modes[-1]:
                raise RuntimeError(
                    f"the measured run decoded {mode} after warm runs that decoded {modes[-1]}: no steady state"
                )
            prompt_tokens, tokens, speed = decode_speed(streams)
        except (RuntimeError, requests.RequestException) as error:  # this context failed: go on with the next
            failed += 1
            print(f"context ~{context} tokens: {error}", flush=True)
            continue
        at = f" x {args.concurrency} requests" if args.concurrency > 1 else ""
        print(f"context {prompt_tokens:6d} tokens{at}: {speed:7.1f} tok/s decode ({tokens} tokens counted, "
              f"{mode} after {len(modes)} warm runs)", flush=True)
    if failed:
        sys.exit(f"{failed} of {len(args.contexts)} contexts were not measured")


if __name__ == "__main__":
    main()
