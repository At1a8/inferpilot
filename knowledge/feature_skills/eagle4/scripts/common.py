"""What the clients of this directory share: argument and reply checks, the plugin's prompts and its
reference runs.

The prompts are the plugin's: its tools/greedy_parity.py loads the conversations and applies the chat template,
so a client here sends what the plugin's own acceptance tools send. It is imported from the user's checkout
(EAGLE_HARNESS_TOOLS), so none of the plugin's code is in this repository.
"""

from __future__ import annotations

import argparse
import json
import os
import sys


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
    if not rows:
        sys.exit(f"{data} holds no conversation")
    return rows, [tools.encode_prompt(tokenizer, row) for row in rows]


def raise_if_aborted(meta: dict) -> None:
    """A request the server aborted can still answer 200, with what it had generated: that is no result."""
    reason = meta.get("finish_reason")
    if isinstance(reason, dict) and reason.get("type") == "abort":
        raise RuntimeError(f"the server aborted the request: {reason.get('message')}")


def load_reference(path: str, rows: list[dict], top_logprobs: bool = False) -> dict[str, dict]:
    """The rows of a run recorded by the plugin's greedy_parity.py, by question_id.

    Exits where the run lacks one of `rows`, or (with `top_logprobs`) was recorded without --top-logprobs.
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
    return reference
