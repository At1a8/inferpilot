"""What the clients of this directory share: argument and reply checks, the server's cache and capacity,
the plugin's prompts and its reference runs.

The prompts are the plugin's: its tools/greedy_parity.py loads the conversations and applies the chat template,
so a client here sends what the plugin's own acceptance tools send. It is imported from the user's checkout
(EAGLE_HARNESS_TOOLS), so none of the plugin's code is in this repository.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import requests


def positive_int(text: str) -> int:
    """An argparse type: an integer of at least 1."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"{text}: must be at least 1")
    return value


def add_prompt_arguments(ap: argparse.ArgumentParser) -> None:
    """--data and --tokenizer, which every client that sends the plugin's prompts takes."""
    model = os.environ.get("MODEL") or None
    ap.add_argument("--data", required=True, help="conversations as JSON lines (question_id, category, turns)")
    ap.add_argument("--tokenizer", default=model, required=model is None,
                    help="the target's tokenizer directory (default: $MODEL)")


def plugin_tools():
    """The plugin's tools/greedy_parity.py module, from the checkout EAGLE_HARNESS_TOOLS names."""
    tools = os.environ.get("EAGLE_HARNESS_TOOLS", "")
    if not tools or not os.path.isfile(os.path.join(tools, "greedy_parity.py")):
        sys.exit("set EAGLE_HARNESS_TOOLS to the tools/ directory of an eagle-harness checkout")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import greedy_parity

    return greedy_parity


def load_prompts(data: str, count: int, tokenizer_path: str) -> tuple[list[dict], list[list[int]]]:
    """(rows, input ids) of `count` conversations of `data`, chosen and encoded as the plugin's tools do."""
    from transformers import AutoTokenizer

    tools = plugin_tools()
    tokenizer = AutoTokenizer.from_pretrained(tokenizer_path)
    rows = tools.load_prompts(data, count)
    if len(rows) != count:  # fewer would be another workload, and a set its reference run does not match
        sys.exit(f"{data} gave {len(rows)} conversations, not the {count} asked for (--prompts)")
    return rows, [tools.encode_prompt(tokenizer, row) for row in rows]


def flush_cache(port: int, wait: float = 30.0) -> None:
    """Empty the server's prefix cache, so that a pass or a trial starts as the first one did.

    With the radix cache on, prompts sent again would otherwise start from what the pass before them left
    (knowledge/perf_evaluation.md: flush between runs); with it off, the call changes nothing they see.
    The server refuses while a request is still running or queued: asked again for up to `wait` seconds.
    """
    deadline = time.monotonic() + wait
    while True:
        reply = requests.post(f"http://127.0.0.1:{port}/flush_cache", timeout=120)
        if reply.ok:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"/flush_cache {reply.status_code}: {reply.text[:300]}")
        time.sleep(0.5)


def server_limits(port: int) -> dict[str, int | None]:
    """The server's capacity as /server_info tells it: the requests it runs at once and the tokens it holds,
    each None where the server does not say."""
    try:
        info = requests.get(f"http://127.0.0.1:{port}/server_info", timeout=30).json()
    except (requests.RequestException, ValueError):
        info = None
    if not isinstance(info, dict):
        info = {}

    def number(*names: str) -> int | None:
        for name in names:
            value = info.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        return None

    return {
        "max_running_requests": number("max_running_requests"),
        "max_total_num_tokens": number("max_total_num_tokens", "max_total_tokens"),
    }


def over_capacity(limits: dict[str, int | None], concurrency: int, tokens_per_request: int | None = None) -> str | None:
    """Why a server with these limits cannot run `concurrency` requests at once, or None where it can or does
    not say. The requests beyond its capacity queue, and a number then is not that of the batch asked for."""
    running, total = limits["max_running_requests"], limits["max_total_num_tokens"]
    if running is not None and concurrency > running:
        return f"the server runs at most {running} requests at once (--max-running-requests), not {concurrency}"
    if total is not None and tokens_per_request is not None and concurrency * tokens_per_request > total:
        return (f"the server holds {total} tokens (--max-total-tokens), and {concurrency} requests of about "
                f"{tokens_per_request} need {concurrency * tokens_per_request}")
    return None


def raise_if_aborted(meta: dict) -> None:
    """A request the server aborted can still answer 200, with what it had generated: that is no result.

    `meta` is a reply's meta_info, or anything else that holds its finish_reason.
    """
    reason = meta.get("finish_reason")
    if isinstance(reason, dict) and reason.get("type") == "abort":
        raise RuntimeError(f"the server aborted the request: {reason.get('message')}")


def load_reference(path: str, rows: list[dict], top_logprobs: bool = False) -> dict[str, dict]:
    """The rows of a run recorded by the plugin's greedy_parity.py, by question_id.

    Exits where the run lacks one of `rows`, holds one the server aborted, or (with `top_logprobs`) was
    recorded without --top-logprobs.
    """
    try:
        with open(path, encoding="utf-8") as f:
            reference = {row["question_id"]: row for row in json.load(f)["results"]}
    except OSError as error:
        sys.exit(f"cannot read the reference run: {error}")
    except (ValueError, KeyError, TypeError) as error:
        sys.exit(f"{path} is not a run recorded by greedy_parity.py: {error!r}")
    missing = [row["question_id"] for row in rows if row["question_id"] not in reference]
    if missing:
        sys.exit(f"{path} has no row for {', '.join(map(str, missing))}: record it with the same --data and --prompts")
    if top_logprobs and not all("top" in reference[row["question_id"]] for row in rows):
        sys.exit(f"{path} holds no top logprobs: record it with --top-logprobs")
    for row in rows:  # greedy_parity.py records an aborted reply as it records any other
        try:
            raise_if_aborted(reference[row["question_id"]])
        except RuntimeError as error:
            sys.exit(f"{path}, row {row['question_id']}: {error}; record the run again")
    return reference
