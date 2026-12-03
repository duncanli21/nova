#!/usr/bin/env python3
"""vLLM-compatible front for llama-server (Speakrail's LLM engine for AMD on Linux).

The harness speaks the vLLM /v1/completions dialect with token-id prompts (harness/llm_engine.py); the reference
semantics are engines/llm/mlx/server.py. This proxy re-implements them on llama-server's native /completion:
  * prompts go upstream as token-id arrays (llama.cpp's own tokenizer does not map "<unused0>" to id 6),
  * every request is pinned to a slot (id_slot) with a fixed adapter scale, so a slot's KV cache is never cleared by an
    adapter switch (llama.cpp clears it on any LoRA change); LoRA slots for "speakrail", base slots for "speakrail-base",
  * decisions: n_predict 1, greedy over logits + 1000 on allowed ids (Gemma softcaps logits at 30, so this is exactly
    argmax over the allowed set, as mlx/server.py), raw (pre-bias) top-20 logprobs plus the chosen id, like vLLM,
  * replies: streamed upstream with return_tokens; stop_token_ids and EOG handled here (stop_reason = the id),
    text decoded incrementally with the HF tokenizer (skip_special_tokens honoured),
  * vLLM sampling defaults (top_k off, top_p 1, min_p 0, no penalties) are always sent, the request's values on top.
"""
import argparse, asyncio, json, math, time
from pathlib import Path

import aiohttp
from aiohttp import web


def build_args():
    p = argparse.ArgumentParser()
    p.add_argument("--upstream", default="http://127.0.0.1:8002")
    p.add_argument("--tokenizer", required=True, help="HF tokenizer dir (Speakrail's, with the trained control tokens)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--lora-name", default="speakrail")
    p.add_argument("--base-name", default="speakrail-base")
    p.add_argument("--lora-slots", type=int, default=2)
    p.add_argument("--base-slots", type=int, default=0, help="0: base requests borrow a LoRA slot at scale 0 (clears its cache)")
    p.add_argument("--ctx-per-slot", type=int, default=49152)
    p.add_argument("--lora-id", type=int, default=0)
    p.add_argument("--eos", default="1,50,106", help="end-of-generation ids (config.json eos_token_id; llama.cpp's EOG set)")
    p.add_argument("--request-log", default="")
    p.add_argument("--self-test", type=int, default=1)
    return p.parse_args()


ARGS = build_args()
EOS = {int(x) for x in ARGS.eos.split(",") if x}
NEUTRAL = {"top_k": 0, "top_p": 1.0, "min_p": 0.0, "typical_p": 1.0, "repeat_penalty": 1.0, "presence_penalty": 0.0,
           "frequency_penalty": 0.0, "dry_multiplier": 0.0, "xtc_probability": 0.0, "mirostat": 0, "top_n_sigma": -1.0}
SELFTEST_PROMPT = [2, 105] + list(range(1000, 1062))
SELFTEST_ALLOWED = [106, 16, 17]


def lcp(a, b):
    n = min(len(a), len(b))
    for i in range(n):
        if a[i] != b[i]:
            return i
    return n


class Slot:
    def __init__(self, idx, lora):
        self.idx, self.lora, self.tokens, self.busy, self.used, self.salt, self.scale = idx, lora, [], 0, 0.0, None, None


class State:
    def __init__(self):
        self.slots = [Slot(i, True) for i in range(ARGS.lora_slots)] + [Slot(ARGS.lora_slots + i, False) for i in range(ARGS.base_slots)]
        self.cv = asyncio.Condition()
        self.http = None
        self.tok = None
        self.ready = False
        self.status = "starting"
        self.log = open(ARGS.request_log, "a", buffering=1) if ARGS.request_log else None
        self.counts = {}

    async def acquire(self, lora, prompt, salt):
        """free slot of the right kind with the longest shared prefix (then same salt, then least recently used);
        if all are busy, wait. Base requests without base slots borrow a LoRA slot."""
        kind = [s for s in self.slots if s.lora == lora] or self.slots
        async with self.cv:
            while True:
                free = [s for s in kind if not s.busy]
                if free:
                    s = max(free, key=lambda s: (lcp(s.tokens, prompt), s.salt == salt and salt is not None, -s.used))
                    s.busy += 1; s.used = time.monotonic(); s.salt = salt or s.salt
                    return s
                await self.cv.wait()

    async def release(self, s, tokens):
        async with self.cv:
            s.busy -= 1; s.used = time.monotonic()
            if tokens is not None:
                s.tokens = tokens
            self.cv.notify_all()


S = State()


def err(status, msg):
    cls = {400: web.HTTPBadRequest, 404: web.HTTPNotFound, 503: web.HTTPServiceUnavailable, 500: web.HTTPInternalServerError}[status]
    raise cls(text=json.dumps({"error": {"message": msg, "code": status}}), content_type="application/json")


def which_model(name):
    if name == ARGS.lora_name:
        return True
    if name == ARGS.base_name or name is None:
        return False
    err(404, f"unknown model {name!r}")


def decode(ids, skip_special):
    return S.tok.decode(ids, skip_special_tokens=skip_special, clean_up_tokenization_spaces=False)


def upstream_body(b, prompt, slot, lora, n_predict, allowed=None):
    scale = 1.0 if lora else 0.0
    body = {"prompt": prompt, "n_predict": n_predict, "id_slot": slot.idx, "cache_prompt": True, "return_tokens": True,
            "lora": [{"id": ARGS.lora_id, "scale": scale}], "stream": True, **NEUTRAL}
    temp = float(b.get("temperature") if b.get("temperature") is not None else 1.0)
    body["temperature"] = temp
    if temp > 0:
        for k in ("top_p", "top_k", "min_p", "seed", "presence_penalty", "frequency_penalty"):
            if b.get(k) is not None:
                body[k] = b[k]
        if body["top_k"] is not None and int(body["top_k"]) < 0:
            body["top_k"] = 0
        if b.get("repetition_penalty") is not None:
            body["repeat_penalty"] = b["repetition_penalty"]
    bias = {int(k): float(v) for k, v in (b.get("logit_bias") or {}).items()}
    if allowed:
        bias = {a: 1000.0 + bias.get(a, 0.0) for a in allowed}
    if bias:
        body["logit_bias"] = [[k, v] for k, v in bias.items()]
    if b.get("ignore_eos"):
        body["ignore_eos"] = True                 # llama.cpp bans EOG ids; only conformance/bench send it (the harness never does)
    if b.get("logprobs"):
        body["n_probs"] = max(int(b["logprobs"]) if not isinstance(b["logprobs"], bool) else 1, 1)
        body["post_sampling_probs"] = False       # raw (pre-bias, pre-sampler) probabilities, as vLLM's default
    return body


async def run(b, prompt, lora, max_tokens, stops, skip_special, on_delta=None, allowed=None):
    """drive one upstream /completion; returns dict(gen, finish, stop_reason, first_probs, timings, slot, ...)"""
    slot = await S.acquire(lora, prompt, b.get("cache_salt"))
    t0 = time.monotonic()
    if slot.lora != lora and slot.scale is not None and slot.scale != (1.0 if lora else 0.0):
        slot.tokens = []                          # llama.cpp clears the slot's cache on an adapter change
    slot.scale = 1.0 if lora else 0.0
    shared = lcp(slot.tokens, prompt)              # the most llama.cpp could reuse; cache_n below is what it did reuse
    rewind = len(slot.tokens) - shared             # cached tokens past the shared prefix (a rewind with SWA needs a checkpoint)
    body = upstream_body(b, prompt, slot, lora, max_tokens, allowed)
    gen, first_probs, finish, stop_reason, timings, cached, ttft = [], None, None, None, {}, None, None
    emitted, prefix = 0, 0
    resp = None
    ok = False
    try:
        resp = await S.http.post(ARGS.upstream + "/completion", json=body)
        if resp.status != 200:
            txt = (await resp.text())[:400]
            code = 400 if resp.status == 400 else 503
            err(code, f"upstream {resp.status}: {txt}")
        # Read through to llama-server's own final chunk (stop:true; n_predict caps the length, EOG ends it upstream).
        # Only a stop_token_ids hit ends early: then the connection is dropped, which cancels the upstream task.
        buf = b""
        upstream_done = early = False
        async for chunk in resp.content.iter_any():
            buf += chunk
            while b"\n" in buf and not (upstream_done or early):
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                j = json.loads(line[5:])
                if "error" in j:
                    err(500, f"upstream: {str(j['error'])[:300]}")
                probs = j.get("completion_probabilities") or []
                if probs and first_probs is None:
                    first_probs = probs[0]
                for t in j.get("tokens") or []:
                    if ttft is None:
                        ttft = time.monotonic() - t0
                    if finish is not None:            # after an EOG we only wait for the final chunk
                        continue
                    if t in stops:
                        finish, stop_reason, early = "stop", t, True
                        if allowed:
                            gen.append(t)
                        break
                    if t in EOS and not b.get("ignore_eos"):
                        finish, stop_reason = "stop", None
                        if allowed:                   # a decision's token is its answer, also when it is an EOG id
                            gen.append(t)
                        continue
                    gen.append(t)
                    if on_delta is not None:
                        s = decode(gen[prefix:], skip_special)
                        if not s.endswith("\ufffd"):
                            new = s[emitted:]; emitted = len(s)
                            if len(gen) - prefix > 32:
                                prefix, emitted = len(gen), 0
                            if new:
                                await on_delta(new)
                if j.get("stop"):
                    timings = j.get("timings") or {}
                    cached = j.get("tokens_cached")
                    if finish is None:
                        finish = "length" if j.get("stop_type") == "limit" or len(gen) >= max_tokens else "stop"
                    upstream_done = True
            if upstream_done or early:
                break
        if finish is None:
            finish = "length" if len(gen) >= max_tokens else "stop"
        ok = True
    finally:
        if resp is not None:
            resp.close()                          # connections are never reused (force_close); closing mid-stream cancels upstream
        await S.release(slot, (prompt + gen) if ok else None)
        total = time.monotonic() - t0
        if S.log:
            S.log.write(json.dumps({"t": time.time(), "slot": slot.idx, "model": "lora" if lora else "base", "kind": "decide" if allowed else ("reply" if max_tokens > 1 else "warm"),
                                    "n_prompt": len(prompt), "lcp": shared, "rewind": rewind,
                                    "cache_n": timings.get("cache_n"), "prompt_n": timings.get("prompt_n"),
                                    "prompt_ms": round(timings.get("prompt_ms", 0), 1) if timings else None, "n_gen": len(gen),
                                    "ttft_ms": round(ttft * 1000, 1) if ttft else None, "total_ms": round(total * 1000, 1), "ok": ok, "finish": finish}) + "\n")
    return {"gen": gen, "finish": finish, "stop_reason": stop_reason, "first_probs": first_probs, "timings": timings, "slot": slot.idx}


def vllm_logprobs(first_probs, chosen):
    """vLLM shape: tokens ["token_id:N"], token_logprobs [lp], top_logprobs [{token_id:N: lp}] (top-k raw + the chosen id)"""
    top = {}
    lp_chosen = None
    if first_probs:
        for p in first_probs.get("top_logprobs") or []:
            top[f"token_id:{p['id']}"] = float(p["logprob"])
        if first_probs.get("id") == chosen:
            lp_chosen = float(first_probs.get("logprob"))
    if chosen is not None and lp_chosen is not None and f"token_id:{chosen}" not in top:
        top[f"token_id:{chosen}"] = lp_chosen
    return {"tokens": [f"token_id:{chosen}"] if chosen is not None else [], "token_logprobs": [lp_chosen], "top_logprobs": [top]}


def parse_common(b):
    prompt = b.get("prompt")
    if isinstance(prompt, list) and prompt and isinstance(prompt[0], list) and len(prompt) == 1:
        prompt = prompt[0]
    if not (isinstance(prompt, list) and prompt and all(isinstance(x, int) for x in prompt)):
        err(400, "prompt must be a list of token ids")
    lora = which_model(b.get("model"))
    max_tokens = int(b.get("max_tokens") or 16)
    if len(prompt) + max_tokens > ARGS.ctx_per_slot:
        err(400, f"This model's maximum context length is {ARGS.ctx_per_slot} tokens. However, you requested "
                 f"{len(prompt) + max_tokens} tokens ({len(prompt)} in the messages, {max_tokens} in the completion).")
    return prompt, lora, max_tokens


async def completions(request):
    if not S.ready:
        err(503, S.status)
    b = await request.json()
    prompt, lora, max_tokens = parse_common(b)
    allowed = [int(x) for x in (b.get("allowed_token_ids") or [])] or None
    stops = {int(x) for x in (b.get("stop_token_ids") or [])}
    skip_special = bool(b.get("skip_special_tokens", True))
    stream = bool(b.get("stream"))
    cid = f"cmpl-{time.time_ns():x}"
    S.counts["completions"] = S.counts.get("completions", 0) + 1
    if not stream:
        r = await run(b, prompt, lora, max_tokens, stops, skip_special, allowed=allowed)
        gen = r["gen"]
        choice = {"index": 0, "text": decode([t for t in gen if t not in stops], skip_special), "finish_reason": r["finish"], "stop_reason": r["stop_reason"]}
        if b.get("logprobs"):
            choice["logprobs"] = vllm_logprobs(r["first_probs"], gen[0] if gen else (r["first_probs"] or {}).get("id"))
        return web.json_response({"id": cid, "object": "text_completion", "model": b.get("model"), "choices": [choice],
                                  "usage": {"prompt_tokens": len(prompt), "completion_tokens": len(gen), "total_tokens": len(prompt) + len(gen)}})
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
    await resp.prepare(request)
    sse = lambda o: ("data: " + json.dumps(o) + "\n\n").encode()

    async def on_delta(text):
        await resp.write(sse({"id": cid, "object": "text_completion", "model": b.get("model"),
                              "choices": [{"index": 0, "text": text, "finish_reason": None, "stop_reason": None}]}))
    try:
        r = await run(b, prompt, lora, max_tokens, stops, skip_special, on_delta=on_delta, allowed=allowed)
        await resp.write(sse({"id": cid, "object": "text_completion", "model": b.get("model"),
                              "choices": [{"index": 0, "text": "", "finish_reason": r["finish"], "stop_reason": r["stop_reason"]}]}))
        if (b.get("stream_options") or {}).get("include_usage"):
            n = len(r["gen"])
            await resp.write(sse({"id": cid, "object": "text_completion", "model": b.get("model"), "choices": [],
                                  "usage": {"prompt_tokens": len(prompt), "completion_tokens": n, "total_tokens": len(prompt) + n}}))
        await resp.write(b"data: [DONE]\n\n")
        await resp.write_eof()
    except (ConnectionResetError, asyncio.CancelledError):
        raise
    except web.HTTPException as e:
        try:
            await resp.write(sse({"error": {"message": e.text}}))
        except ConnectionResetError:
            pass
    return resp


async def chat(request):
    """notes (E4B config): the HF chat template exactly as mlx/server.py renders it, then a token-id completion"""
    if not S.ready:
        err(503, S.status)
    b = await request.json()
    kw = b.get("chat_template_kwargs") or {}
    msgs = [{**m, "content": [{"type": "text", "text": m["content"]}]} if isinstance(m.get("content"), str) else m for m in b["messages"]]
    ids = S.tok.apply_chat_template(msgs, tokenize=True, add_generation_prompt=True, **kw)
    if isinstance(ids, dict) or hasattr(ids, "input_ids"):
        ids = ids["input_ids"]
    ids = list(ids)
    lora = which_model(b.get("model"))
    max_tokens = int(b.get("max_tokens") or b.get("max_completion_tokens") or 256)
    if len(ids) + max_tokens > ARGS.ctx_per_slot:
        err(400, f"This model's maximum context length is {ARGS.ctx_per_slot} tokens; the chat needs {len(ids) + max_tokens}.")
    stops = {int(x) for x in (b.get("stop_token_ids") or [])}
    r = await run(b, ids, lora, max_tokens, stops, True)
    return web.json_response({"id": f"chat-{time.time_ns():x}", "object": "chat.completion", "model": b.get("model"),
                              "choices": [{"index": 0, "message": {"role": "assistant", "content": decode(r["gen"], True)},
                                           "finish_reason": r["finish"], "stop_reason": r["stop_reason"]}],
                              "usage": {"prompt_tokens": len(ids), "completion_tokens": len(r["gen"]), "total_tokens": len(ids) + len(r["gen"])}})


async def health(request):
    if not S.ready:
        return web.json_response({"ok": False, "status": S.status}, status=503)
    try:
        async with S.http.get(ARGS.upstream + "/health", timeout=aiohttp.ClientTimeout(total=5)) as r:
            up = r.status == 200
    except Exception:
        up = False
    return web.json_response({"ok": up, "status": S.status}, status=200 if up else 503)


async def models(request):
    return web.json_response({"object": "list", "data": [{"id": ARGS.base_name, "object": "model"}, {"id": ARGS.lora_name, "object": "model"}]})


async def metrics(request):
    return web.json_response({"slots": [{"idx": s.idx, "lora": s.lora, "tokens": len(s.tokens), "busy": s.busy} for s in S.slots],
                              "requests": S.counts, "status": S.status})


async def self_test():
    """decide(base) -> decide(LoRA) -> decide(base): base logprobs identical (adapter really off), LoRA different (really on)"""
    out = []
    for model in (ARGS.base_name, ARGS.lora_name, ARGS.base_name):
        b = {"model": model, "max_tokens": 1, "temperature": 0, "logprobs": 20, "allowed_token_ids": SELFTEST_ALLOWED}
        r = await run(b, SELFTEST_PROMPT, model == ARGS.lora_name, 1, set(), True, allowed=SELFTEST_ALLOWED)
        out.append(vllm_logprobs(r["first_probs"], r["gen"][0] if r["gen"] else None)["top_logprobs"][0])
    # On the GPU a cold batched prefill and a cached re-evaluation use different kernels, so a repeated base decision is not
    # bit-identical (bit-identical only on the CPU; E4B on Vulkan measured max diff 0.085 vs a LoRA effect of 5.4). "Same" = same top-1,
    # every shared logprob within 0.25, and the LoRA's effect at least 10x that noise (a leaked adapter would show at the LoRA's scale).
    def maxdiff(x, y):
        ks = set(x) & set(y)
        return max((abs(x[k] - y[k]) for k in ks), default=float("inf"))
    d_base, d_lora = maxdiff(out[0], out[2]), maxdiff(out[0], out[1])
    same = max(out[0], key=out[0].get) == max(out[2], key=out[2].get) and d_base < 0.25
    differs = d_lora > max(0.1, 10 * d_base)
    print(f"adapter self-test: base-vs-base max diff {d_base:.2e}, base-vs-lora {d_lora:.3f}", flush=True)
    return same, differs, out


async def startup(app):
    from transformers import AutoTokenizer
    S.tok = AutoTokenizer.from_pretrained(ARGS.tokenizer)
    S.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=5),
                                   connector=aiohttp.TCPConnector(limit=0, force_close=True))

    async def wait_ready():
        while True:
            try:
                async with S.http.get(ARGS.upstream + "/health") as r:
                    if r.status == 200:
                        break
            except Exception:
                pass
            await asyncio.sleep(0.5)
        async with S.http.get(ARGS.upstream + "/lora-adapters") as r:
            lst = await r.json()
        if not any(a.get("id") == ARGS.lora_id for a in lst):
            S.status = f"LoRA id {ARGS.lora_id} not loaded upstream: {lst}"
            print(S.status, flush=True)
            return
        if ARGS.self_test:
            same, differs, out = await self_test()
            print(f"adapter self-test: base repeatable={same} lora differs={differs}", flush=True)
            if not (same and differs):
                S.status = f"adapter self-test failed: base repeatable={same}, lora differs={differs}: {json.dumps(out)[:600]}"
                print(S.status, flush=True)
                return
        S.status = "ready"; S.ready = True
        print("proxy ready", flush=True)
    app["waiter"] = asyncio.create_task(wait_ready())


async def cleanup(app):
    if S.http:
        await S.http.close()


def main():
    app = web.Application(client_max_size=1 << 28)
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    app.router.add_post("/v1/completions", completions)
    app.router.add_post("/v1/chat/completions", chat)
    app.router.add_get("/health", health)
    app.router.add_get("/v1/models", models)
    app.router.add_get("/metrics", metrics)
    web.run_app(app, host=ARGS.host, port=ARGS.port, print=None, access_log=None, handle_signals=True, handler_cancellation=True)


if __name__ == "__main__":
    main()
