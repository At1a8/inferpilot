#!/usr/bin/env python3
"""Request-feature smoke of a speculative sglang server (written for EAGLE-4 on Qwen3.8-27B).

Each case sends real requests and checks the reply's shape and content: streaming, sampling, logprobs,
JSON schema and regex, stops and limits, penalties, logit bias, batches, n, a mixed batch, long prompts,
an image, two turns, the prefix cache, an abort. No case fails because a token stream differs from another
run's. Run it against the server without speculation too: a case that fails on both is not about speculation.

  request_smoke.py --port 30000 [--ref-port 30001] [--tokenizer <model dir>] [--image served|refused]
      [--only name ...]

--ref-port: a server without speculation, for the two cases that compare logprobs with one
(logprobs_long, prefix_cache). --tokenizer (default: $MODEL): the target's tokenizer, which prefix_cache
needs. The image case needs Pillow; a text-only algorithm passes it by refusing the request (400), and
--image served or --image refused says which of the two the server must do.
--only: run these cases alone (names as printed). Exit status 1 where a case failed.

The logprob bounds of those two cases were measured with bf16 GDN projections: start every server they
use with SGLANG_ROCM_GDN_ONLINE_MXFP4=0 (knowledge/known_issues.md KI-008). At sglang's default the
projections are quantized online, the logprobs are about ten times further from float32, and the bounds
were not measured.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import io
import json
import os
import re
import sys
import time
import traceback

import requests

from common import flush_cache, raise_if_aborted

LONG_WORDS = (
    "The quarterly report covers revenue, logistics, staffing and research. "
    "Section {i} lists the figures for region {i}: sales rose {i} percent while costs fell. "
)


class Client:
    def __init__(self, port: int):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"

    def chat(self, messages, timeout=900, **kw) -> dict:
        body = {"model": "default", "messages": messages, **kw}
        reply = requests.post(f"{self.base}/v1/chat/completions", json=body, timeout=timeout)
        data = _json(reply)
        if reply.status_code == 200:
            _raise_if_chat_aborted(data)
        return {"status": reply.status_code, "json": data}

    def generate(self, timeout=900, **body) -> dict:
        reply = requests.post(f"{self.base}/generate", json=body, timeout=timeout)
        data = _json(reply)
        if reply.status_code == 200:  # the server can answer 200 for a request it aborted: that is no result
            for item in data if isinstance(data, list) else [data]:
                raise_if_aborted(item.get("meta_info") or {})
        return {"status": reply.status_code, "json": data}

    def stream_chat(self, messages, stop_after: int | None = None, **kw):
        body = {"model": "default", "messages": messages, "stream": True, **kw}
        chunks = []
        with requests.post(f"{self.base}/v1/chat/completions", json=body, stream=True, timeout=900) as reply:
            assert reply.status_code == 200, reply.text[:500]
            for line in reply.iter_lines():
                if not line or not line.startswith(b"data: "):
                    continue
                data = line[6:]
                if data == b"[DONE]":
                    break
                chunk = json.loads(data)
                if "error" in chunk:  # a stream that has started tells its error as an event, under 200
                    raise RuntimeError(f"the stream told an error: {str(chunk['error'])[:300]}")
                _raise_if_chat_aborted(chunk)
                chunks.append(chunk)
                if stop_after is not None and len(chunks) >= stop_after:
                    break  # closes the connection: the server must abort the request
            else:
                raise RuntimeError(f"the stream was cut after {len(chunks)} chunks, before [DONE]")
        return chunks


def _json(reply):
    try:
        return reply.json()
    except ValueError:
        return {"raw": reply.text[:1000]}


def _raise_if_chat_aborted(reply: dict) -> None:
    """The chat API's form of a request the server aborted under 200: a choice that finished for "abort"."""
    for choice in reply.get("choices") or []:
        if choice.get("finish_reason") == "abort":
            raise RuntimeError("the server aborted the request")


def user(text: str):
    return [{"role": "user", "content": text}]


def content(reply: dict) -> str:
    assert reply["status"] == 200, reply
    message = reply["json"]["choices"][0]["message"]
    return (message.get("content") or "") + (message.get("reasoning_content") or "")


# ------------------------------------------------------------------ cases
def case_chat_greedy(c: Client):
    r = c.chat(user("What is 17 * 23? Answer with the number only."), temperature=0, max_tokens=400)
    assert r["status"] == 200, r
    usage = r["json"]["usage"]
    assert usage["completion_tokens"] > 0
    assert "391" in content(r), content(r)[-300:]
    return f"{usage['completion_tokens']} tokens"


def case_chat_no_thinking(c: Client):
    r = c.chat(
        user("Name the capital of Japan in one word."),
        temperature=0,
        max_tokens=64,
        chat_template_kwargs={"enable_thinking": False},
    )
    text = content(r)
    assert "Tokyo" in text, text
    return repr(text[:60])


def case_stream(c: Client):
    chunks = c.stream_chat(user("Count from 1 to 30, separated by commas."), temperature=0, max_tokens=300)
    text = "".join(
        (ch["choices"][0]["delta"].get("content") or "") + (ch["choices"][0]["delta"].get("reasoning_content") or "")
        for ch in chunks
        if ch.get("choices")
    )
    assert "29" in text and "30" in text, text[-200:]
    return f"{len(chunks)} chunks"


def case_sampling(c: Client):
    def one(i):
        return c.chat(
            user(f"Write two sentences about the number {i}."), temperature=0.8, top_p=0.95, max_tokens=200, seed=i
        )

    with cf.ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(one, range(16)))
    assert all(r["status"] == 200 for r in replies), [r for r in replies if r["status"] != 200][:1]
    lengths = [r["json"]["usage"]["completion_tokens"] for r in replies]
    assert min(lengths) > 5
    return f"16 sampled requests at concurrency 8, {sum(lengths)} tokens"


def case_temperature_one(c: Client):
    r = c.generate(text="Once upon a time", sampling_params={"temperature": 1.0, "max_new_tokens": 128})
    assert r["status"] == 200, r
    assert len(r["json"]["output_ids"]) > 10
    return f"{len(r['json']['output_ids'])} tokens, accept {r['json']['meta_info'].get('spec_accept_length')}"


def case_logprobs(c: Client):
    r = c.chat(
        user("Say hello in French."),
        temperature=0,
        max_tokens=40,
        logprobs=True,
        top_logprobs=3,
        chat_template_kwargs={"enable_thinking": False},
    )
    assert r["status"] == 200, r
    items = r["json"]["choices"][0]["logprobs"]["content"]
    assert items and all(len(item["top_logprobs"]) == 3 for item in items), items[:2]
    assert all(item["logprob"] <= 1e-6 for item in items)
    # greedy: every token is its position's top-1
    assert all(abs(item["logprob"] - item["top_logprobs"][0]["logprob"]) < 1e-4 for item in items), items[:3]
    return f"{len(items)} tokens with top-3 logprobs"


def case_logprobs_long(c: Client):
    """Logprobs of a long greedy generation: every token is its position's top-1 (a tree's accepted path is not
    a prefix of its verify rows, so logprobs taken from the wrong rows would not be), and up to the first token
    where the outputs part they match a server without speculation (REF_PORT)."""
    body = dict(
        text="Write a detailed explanation of how tides work, covering the moon, the sun and local geography.\n",
        # ignore_eos: the case reads exactly 300 positions, and max_new_tokens alone is an upper bound.
        sampling_params={"temperature": 0, "max_new_tokens": 300, "ignore_eos": True},
        return_logprob=True,
        top_logprobs_num=5,
    )
    r = c.generate(**body)
    assert r["status"] == 200, r
    ids = r["json"]["output_ids"]
    meta = r["json"]["meta_info"]
    token_lp, top_lp = meta["output_token_logprobs"], meta["output_top_logprobs"]
    assert len(token_lp) == len(top_lp) == len(ids) == 300, (len(token_lp), len(top_lp), len(ids))
    for k, ((lp, tok, *_), top) in enumerate(zip(token_lp, top_lp)):
        assert tok == ids[k], (k, tok, ids[k])
        best_lp, best_tok, *_ = max(top, key=lambda t: t[0])
        assert abs(lp - best_lp) < 1e-4, (k, lp, best_lp, tok, best_tok)
    note = "300 tokens, each the top-1 of its row"
    if REF is not None:
        ref = REF.generate(**body)
        assert ref["status"] == 200, ref
        ref_ids = ref["json"]["output_ids"]
        ref_lp = ref["json"]["meta_info"]["output_token_logprobs"]
        shared = min(len(ids), len(ref_ids))
        common = next((k for k in range(shared) if ids[k] != ref_ids[k]), shared)
        worst = max((abs(token_lp[k][0] - ref_lp[k][0]) for k in range(common)), default=0.0)
        # Every bf16 path measured is within 0.25 of the float32 model at each position (references/results.md §5),
        # so two that are right are within 0.5 of each other.
        assert worst < 0.5, (common, worst)
        note += f"; {common} tokens shared with the no-spec server, max logprob difference {worst:.3f}"
    return note


def case_json_schema(c: Client):
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "age": {"type": "integer"},
            "skills": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 4},
        },
        "required": ["name", "age", "skills"],
        "additionalProperties": False,
    }
    r = c.chat(
        user("Invent a software engineer and describe them as JSON."),
        temperature=0,
        max_tokens=300,
        chat_template_kwargs={"enable_thinking": False},
        response_format={"type": "json_schema", "json_schema": {"name": "person", "schema": schema}},
    )
    assert r["status"] == 200, r
    obj = json.loads(r["json"]["choices"][0]["message"]["content"])
    assert isinstance(obj["age"], int) and 2 <= len(obj["skills"]) <= 4, obj
    return json.dumps(obj)[:80]


def case_regex(c: Client):
    r = c.generate(
        text="The IPv4 address of localhost is ",
        sampling_params={"temperature": 0, "max_new_tokens": 32, "regex": r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}"},
    )
    assert r["status"] == 200, r
    assert re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}", r["json"]["text"]), r["json"]["text"]
    return r["json"]["text"]


def case_stop_and_limits(c: Client):
    r = c.generate(text="1, 2, 3, 4, 5,", sampling_params={"temperature": 0, "max_new_tokens": 64, "stop": [" 9"]})
    assert r["status"] == 200, r
    assert " 9" not in r["json"]["text"] and "8" in r["json"]["text"], r["json"]["text"]
    # ignore_eos: an end of sequence before the limit would be a shorter output, and no fault of the limit.
    exact = {"temperature": 0, "ignore_eos": True}
    one = c.generate(text="The sky is", sampling_params={**exact, "max_new_tokens": 1})
    assert one["status"] == 200 and len(one["json"]["output_ids"]) == 1, one
    three = c.generate(text="The sky is", sampling_params={**exact, "max_new_tokens": 3})
    assert three["status"] == 200 and len(three["json"]["output_ids"]) == 3, three
    assert three["json"]["output_ids"][0] == one["json"]["output_ids"][0]
    return f"stop text ok; max_new_tokens 1 and 3 exact ({three['json']['meta_info']['finish_reason']})"


def case_penalties(c: Client):
    r = c.generate(
        text="List some fruits: apple, apple, apple,",
        sampling_params={
            "temperature": 0,
            "max_new_tokens": 60,
            "frequency_penalty": 1.0,
            "presence_penalty": 0.5,
            "repetition_penalty": 1.1,
        },
    )
    assert r["status"] == 200 and r["json"]["output_ids"], r
    return repr(r["json"]["text"][:60])


def case_logit_bias(c: Client):
    base = c.generate(text="The opposite of hot is", sampling_params={"temperature": 0, "max_new_tokens": 1})
    assert base["status"] == 200, base
    token = base["json"]["output_ids"][0]
    r = c.generate(
        text="The opposite of hot is",
        sampling_params={"temperature": 0, "max_new_tokens": 8, "logit_bias": {str(token): -100}},
    )
    assert r["status"] == 200 and r["json"]["output_ids"], r
    assert token not in r["json"]["output_ids"], (token, r["json"]["output_ids"])
    return f"token {token} suppressed"


def case_ignore_eos(c: Client):
    r = c.generate(
        text="Say OK.", sampling_params={"temperature": 0, "max_new_tokens": 96, "ignore_eos": True}
    )
    assert r["status"] == 200, r
    assert len(r["json"]["output_ids"]) == 96, len(r["json"]["output_ids"])
    return "ignore_eos fills max_new_tokens"


def case_long_context(c: Client):
    text = "".join(LONG_WORDS.format(i=i) for i in range(1, 640))
    question = "\n\nWhich section lists the figures for region 317? Answer with the section number only."
    r = c.chat(
        user(text + question), temperature=0, max_tokens=200, chat_template_kwargs={"enable_thinking": False}
    )
    assert r["status"] == 200, r
    usage = r["json"]["usage"]
    assert usage["prompt_tokens"] > 12000, usage
    assert "317" in content(r), content(r)[-200:]
    return f"{usage['prompt_tokens']} prompt tokens (chunked prefill), {usage['completion_tokens']} generated"


def case_context_limit(c: Client):
    text = "".join(LONG_WORDS.format(i=i) for i in range(1, 1500))
    r = c.generate(text=text[:128000] + "\nSummary:", sampling_params={"temperature": 0, "max_new_tokens": 300})
    assert r["status"] == 200, r
    meta = r["json"]["meta_info"]
    assert meta["prompt_tokens"] > 28000, meta["prompt_tokens"]
    assert meta["completion_tokens"] > 0, meta
    return f"{meta['prompt_tokens']} prompt tokens, {meta['completion_tokens']} generated ({meta['finish_reason']})"


def case_batch_generate(c: Client):
    r = c.generate(
        text=["The capital of Italy is", "Two plus two equals", "The first US president was"],
        sampling_params={"temperature": 0, "max_new_tokens": 24},
    )
    assert r["status"] == 200, r
    outs = r["json"]
    assert len(outs) == 3 and "Rome" in outs[0]["text"] and "Washington" in outs[2]["text"], [o["text"] for o in outs]
    return "3 prompts in one request"


def case_n_choices(c: Client):
    r = c.chat(user("Give me a random color."), temperature=1.0, max_tokens=80, n=3)
    assert r["status"] == 200, r
    choices = r["json"]["choices"]
    assert len(choices) == 3, choices
    assert all(ch["message"].get("content") or ch["message"].get("reasoning_content") for ch in choices), choices
    return "n=3"


def case_abort(c: Client):
    chunks = c.stream_chat(user("Write a 2000 word essay about rivers."), stop_after=5, temperature=0, max_tokens=3000)
    assert len(chunks) == 5
    time.sleep(1.0)
    r = c.chat(user("Reply with the word pong."), temperature=0, max_tokens=200)
    assert "pong" in content(r).lower(), content(r)[-100:]
    return "aborted stream, server still serves"


def case_mixed_batch(c: Client):
    schema = {"type": "object", "properties": {"answer": {"type": "integer"}}, "required": ["answer"]}

    def greedy(i):
        return c.generate(text=f"{i} + {i} =", sampling_params={"temperature": 0, "max_new_tokens": 96})

    def sampled(i):
        return c.generate(text=f"A poem about {i}:", sampling_params={"temperature": 0.9, "max_new_tokens": 96})

    def grammar(i):
        return c.generate(
            text=f'What is {i} + 1? Reply as JSON like {{"answer": 0}}: ',
            sampling_params={"temperature": 0, "max_new_tokens": 48, "json_schema": json.dumps(schema)},
        )

    def logprob(i):
        return c.generate(
            text=f"The number after {i} is",
            sampling_params={"temperature": 0, "max_new_tokens": 48},
            return_logprob=True,
            top_logprobs_num=2,
        )

    jobs = [(f, i) for i in range(4) for f in (greedy, sampled, grammar, logprob)]
    with cf.ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda job: job[0](job[1]), jobs))
    bad = [r for r in replies if r["status"] != 200 or not r["json"]["output_ids"]]
    assert not bad, bad[:1]
    for (f, i), r in zip(jobs, replies):
        if f is grammar:
            assert json.loads(r["json"]["text"])["answer"] == i + 1, r["json"]["text"]
    return "greedy + sampled + grammar + logprob requests in shared batches"


def case_image(c: Client):
    from PIL import Image

    image = Image.new("RGB", (64, 64), (255, 0, 0))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": url}},
                {"type": "text", "text": "What color is this image? One word."},
            ],
        }
    ]
    r = c.chat(messages, temperature=0, max_tokens=200, chat_template_kwargs={"enable_thinking": False})
    if r["status"] == 200:
        assert IMAGE != "refused", "the server served an image request it was to refuse (--image refused)"
        text = content(r)
        assert "red" in text.lower(), text
        return f"image request served: {text[:40]!r}"
    message = json.dumps(r["json"])[:300]
    assert r["status"] in (400, 422), r
    assert IMAGE != "served", f"the server refused an image request it was to serve (--image served): {message}"
    return f"image request refused cleanly ({r['status']}): {message}"


def _top(reply: dict) -> dict:
    return {tok: lp for lp, tok, *_ in reply["json"]["meta_info"]["output_top_logprobs"][0]}


def case_prefix_cache(c: Client):
    """A second turn that extends the first turn's prompt and output: with the radix cache on, its prefill starts
    from the KV and linear-attention states the speculative rounds committed. The next-token distribution after
    the cached prefix must match the one a fresh prefill of the same text gives (REF_PORT: a server without
    speculation; else this server after a cache flush)."""
    prompt = (
        "Here is a story about a fox who learns to paint. Chapter one. The fox lived at the edge of a birch "
        "forest, and every morning"
    )
    # Long enough to cross the decode-time state checkpoints (--mamba-track-interval, 256 tokens by default).
    sampling = {"temperature": 0, "max_new_tokens": 700, "ignore_eos": True}
    first = c.generate(text=prompt, sampling_params=sampling)
    assert first["status"] == 200, first
    prompt_ids = _prompt_ids(prompt)
    cuts = (700, 640, 300, 41)
    probes = [
        dict(
            input_ids=prompt_ids + first["json"]["output_ids"][:cut],
            sampling_params={"temperature": 0, "max_new_tokens": 1},
            return_logprob=True,
            top_logprobs_num=5,
        )
        for cut in cuts
    ]
    # Every probe of the cached states first: a flush, and the fresh prefill after it, would put a prefill's
    # states where the speculative rounds' own were, and the later cuts would read those.
    cached_replies = [c.generate(**probe) for probe in probes]
    notes = []
    for cut, probe, cached in zip(cuts, probes, cached_replies):
        assert cached["status"] == 200, cached
        hit = cached["json"]["meta_info"].get("cached_tokens", 0)
        if REF is not None:
            ref = REF.generate(**probe)
        else:
            flush_cache(c.port)
            time.sleep(0.5)
            ref = c.generate(**probe)
        assert ref["status"] == 200, ref
        a, b = _top(cached), _top(ref)
        best = max(b, key=b.get)
        assert best in a, (cut, a, b)
        # Tighter than the bound of logprobs_long: both sides prefill the same ids, this one from cached states
        # where the radix cache is on.
        assert abs(a[best] - b[best]) < 0.35, (cut, hit, a, b)
        notes.append(f"cut {cut}: {hit} cached tokens, top-1 logprob {a[best]:.3f} vs {b[best]:.3f}")
    return "; ".join(notes)


REF: Client | None = None  # the server without speculation (--ref-port)
IMAGE = "either"  # --image: what the server must do with an image request
TOKENIZER_PATH = os.environ.get("MODEL", "")  # --tokenizer


def _prompt_ids(text: str) -> list[int]:
    from transformers import AutoTokenizer

    assert TOKENIZER_PATH, "prefix_cache needs the target's tokenizer: --tokenizer or $MODEL"
    return AutoTokenizer.from_pretrained(TOKENIZER_PATH).encode(text)


def case_multi_turn(c: Client):
    messages = user("My name is Lin and I keep three cats: Miso, Udon and Soba. Remember that.")
    kw = dict(temperature=0, max_tokens=300, chat_template_kwargs={"enable_thinking": False})
    first = c.chat(messages, **kw)
    assert first["status"] == 200, first
    messages = messages + [
        {"role": "assistant", "content": first["json"]["choices"][0]["message"]["content"]},
        {"role": "user", "content": "What are my cats called? List the three names."},
    ]
    second = c.chat(messages, **kw)
    text = content(second)
    assert all(name in text for name in ("Miso", "Udon", "Soba")), text
    cached = (second["json"]["usage"].get("prompt_tokens_details") or {}).get("cached_tokens")
    return f"second turn recalls the first ({cached} cached tokens)"


def case_after_everything(c: Client):
    r = c.generate(text="The capital of France is", sampling_params={"temperature": 0, "max_new_tokens": 16})
    assert r["status"] == 200 and "Paris" in r["json"]["text"], r
    return "server healthy"


CASES = [
    case_chat_greedy,
    case_chat_no_thinking,
    case_stream,
    case_sampling,
    case_temperature_one,
    case_logprobs,
    case_logprobs_long,
    case_json_schema,
    case_regex,
    case_stop_and_limits,
    case_penalties,
    case_logit_bias,
    case_ignore_eos,
    case_batch_generate,
    case_n_choices,
    case_mixed_batch,
    case_long_context,
    case_context_limit,
    case_image,
    case_multi_turn,
    case_prefix_cache,
    case_abort,
    case_after_everything,
]


def main() -> int:
    global IMAGE, REF, TOKENIZER_PATH
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--ref-port", type=int, default=None, help="a server without speculation")
    ap.add_argument("--tokenizer", default=TOKENIZER_PATH, help="the target's tokenizer directory (default: $MODEL)")
    ap.add_argument("--image", choices=("either", "served", "refused"), default="either",
                    help="what the server must do with an image request (default: either passes)")
    ap.add_argument("--only", nargs="+", metavar="CASE", help="run these cases alone (names as printed)")
    args = ap.parse_args()
    names = [case.__name__[len("case_"):] for case in CASES]
    unknown = [name for name in args.only or [] if name not in names]
    if unknown:
        ap.error(f"--only: no case named {', '.join(unknown)}; the cases are {', '.join(names)}")
    TOKENIZER_PATH = args.tokenizer
    IMAGE = args.image
    client = Client(args.port)
    if args.ref_port is not None:
        REF = Client(args.ref_port)
    ran = failed = 0
    for name, case in zip(names, CASES):
        if args.only and name not in args.only:
            continue
        ran += 1
        start = time.time()
        try:
            note = case(client)
            print(f"PASS {name:<22} {time.time() - start:6.1f}s  {note}", flush=True)
        except Exception as exc:  # noqa: BLE001 - report every case
            failed += 1
            # the line of the case that failed, not of the helper or the library it was in
            frames = traceback.extract_tb(exc.__traceback__)
            here = [f.lineno for f in frames if f.filename == __file__ and f.name == case.__name__]
            where = f" at line {here[-1]}" if here else ""
            print(f"FAIL {name:<22} {time.time() - start:6.1f}s  {type(exc).__name__}{where}: {str(exc)[:600]}", flush=True)
    print(f"\n{ran - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
