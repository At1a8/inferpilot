#!/usr/bin/env python3
"""Decode throughput at long contexts: prompts of about N tokens, then 400 new tokens each.

One request at a time by default; with --concurrency C, C requests with distinct prompts of that length at once.
Decode speed is measured from the streamed chunks, so the prefill is left out: for one request from its first
chunk to its last, for C requests over the window in which all of them decode (from the last request's first
chunk to the first request's last one), as the tokens all of them produced in it.

  bench_context.py --port 30000 [--contexts 1000 4000 8000 16000 23000 30000] [--concurrency 8]

The prompts are generated text (no data set): a context is "about N tokens", and each line prints the
prompt tokens the server counted.
"""

from __future__ import annotations

import argparse
import bisect
import concurrent.futures as cf
import json
import time

import requests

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
            times.append(now)
            counts.append(meta["completion_tokens"])
            prompt_tokens = meta["prompt_tokens"]
    return prompt_tokens, times, counts


def decode_speed(port: int, context: int, new_tokens: int, concurrency: int) -> tuple[int, int, float]:
    """(prompt tokens of a request, tokens counted, tokens per second) of `concurrency` requests decoding together."""
    with cf.ThreadPoolExecutor(concurrency) as pool:
        streams = list(
            pool.map(lambda k: stream_one(port, prompt_of(context, k), new_tokens), range(concurrency))
        )
    start = max(times[0] for _, times, _ in streams)
    end = min(times[-1] for _, times, _ in streams)
    if end <= start:
        raise RuntimeError("the requests never decoded together; raise --new-tokens")
    tokens = 0
    for _, times, counts in streams:
        first = bisect.bisect_left(times, start)
        last = bisect.bisect_right(times, end) - 1
        tokens += counts[last] - counts[first]
    return streams[0][0], tokens, tokens / (end - start)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--contexts", type=int, nargs="+", default=[1000, 8000, 16000, 30000])
    ap.add_argument("--new-tokens", type=int, default=400)
    ap.add_argument("--concurrency", type=int, default=1)
    args = ap.parse_args()
    decode_speed(args.port, 1000, 64, 1)  # warm
    for context in args.contexts:
        try:
            decode_speed(args.port, context, 64, args.concurrency)  # compile / warm this shape
            prompt_tokens, tokens, speed = decode_speed(args.port, context, args.new_tokens, args.concurrency)
        except RuntimeError as error:
            print(f"context ~{context} tokens: {error}", flush=True)
            continue
        at = f" x {args.concurrency} requests" if args.concurrency > 1 else ""
        print(f"context {prompt_tokens:6d} tokens{at}: {speed:7.1f} tok/s decode ({tokens} tokens counted)", flush=True)


if __name__ == "__main__":
    main()
