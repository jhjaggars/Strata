#!/usr/bin/env python3
"""Qwen4 trial bench for a Strata server, mirroring the homelab repo's
experiments/qwen4-window/fitcheck.py (same prompts) so the numbers compare with the
llama.cpp fitcheck of 2026-12-04.

Speeds are measured client-side from the stream (first token -> last token), and the
server's own `timings` are kept when it sends them. Prints JSON to stdout.

  QWEN4_BASE=http://127.0.0.1:18080 MODEL=qwen4-35b-a3b python3 qwen4_bench.py [sections]

sections (default all): vision thinking tools prefill decode1 decode2 decode4
"""
import base64, concurrent.futures as cf, json, os, struct, sys, time, urllib.error, urllib.request, zlib

BASE = os.environ.get("QWEN4_BASE", "http://127.0.0.1:18080")
MODEL = os.environ.get("MODEL", "qwen4-35b-a3b")
OFF = {"chat_template_kwargs": {"enable_thinking": False}}
SAMPLING = json.loads(os.environ.get("SAMPLING", "{}"))


def post(body, timeout=1800):
    req = urllib.request.Request(BASE + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode(errors="replace")[:400]}, time.time() - t0
    except Exception as e:
        return 0, {"error": repr(e)[:400]}, time.time() - t0


def stream(msgs, max_tokens, extra=None):
    """One streamed request: TTFT, decode tok/s from first to last token, usage, server timings."""
    body = {"model": MODEL, "messages": msgs, "max_tokens": max_tokens, "seed": 1000, "stream": True,
            "stream_options": {"include_usage": True}, **SAMPLING, **(extra or {})}
    req = urllib.request.Request(BASE + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    first = last = None
    n_chunks, usage, timings, finish, text = 0, None, None, None, []
    try:
        with urllib.request.urlopen(req, timeout=1800) as r:
            for raw in r:
                line = raw.decode(errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                ev = json.loads(data)
                usage = ev.get("usage") or usage
                timings = ev.get("timings") or timings
                for ch in ev.get("choices") or []:
                    d = ch.get("delta") or {}
                    piece = (d.get("content") or "") + (d.get("reasoning_content") or d.get("reasoning") or "")
                    if piece:
                        now = time.time()
                        first = first or now
                        last = now
                        n_chunks += 1
                        text.append(d.get("content") or "")
                    finish = ch.get("finish_reason") or finish
    except urllib.error.HTTPError as e:
        return {"status": e.code, "error": e.read().decode(errors="replace")[:400]}
    except Exception as e:
        return {"status": 0, "error": repr(e)[:400]}
    end = time.time()
    ct = (usage or {}).get("completion_tokens") or n_chunks
    out = {"status": 200, "ttft_s": round((first or end) - t0, 3), "wall_s": round(end - t0, 2),
           "completion_tokens": ct, "prompt_tokens": (usage or {}).get("prompt_tokens"), "chunks": n_chunks,
           "finish": finish, "answer": "".join(text)[:80]}
    if first and last and last > first and ct > 1:
        out["decode_tok_s"] = round((ct - 1) / (last - first), 1)
    if out["prompt_tokens"] and first:
        out["prefill_tok_s_client"] = round(out["prompt_tokens"] / (first - t0), 0)
    if timings:
        out["timings"] = timings
    return out


def chat(msgs, extra=None, **kw):
    body = {"model": MODEL, "messages": msgs, "max_tokens": kw.pop("max_tokens", 2048), "seed": 1000,
            **SAMPLING, **(extra or {}), **kw}
    return post(body)


def png(w, h, px):
    raw = b"".join(b"\x00" + bytes(c for x in range(w) for c in px(x, y)) for y in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(data).decode()


def sec_vision():
    vis = []
    for label, url in [("red 64x64", png(64, 64, lambda x, y: (220, 20, 20))),
                       ("gradient 1536x1536", png(1536, 1536, lambda x, y: (x % 256, y % 256, (x ^ y) % 256)))]:
        st, r, dt = chat([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": url}},
            {"type": "text", "text": "What is the main colour in this image? One word."}]}], OFF, max_tokens=16)
        m = (r.get("choices") or [{}])[0].get("message", {})
        vis.append({"image": label, "status": st, "answer": (m.get("content") or "")[:40],
                    "prompt_tokens": (r.get("usage") or {}).get("prompt_tokens"), "s": round(dt, 1),
                    "error": r.get("error")})
    return vis


def sec_thinking():
    q = [{"role": "user", "content": "What is 17 * 23? Answer with just the number."}]
    rows = []
    for extra in [None, {"chat_template_kwargs": {"enable_thinking": True}}, OFF,
                  {"reasoning_effort": "off"}, {"reasoning_effort": "high"}, {"reasoning_effort": "low"},
                  {"chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "high"},
                  {"chat_template_kwargs": {"enable_thinking": True}, "reasoning_effort": "off"}]:
        st, r, dt = chat(q, extra)
        m = (r.get("choices") or [{}])[0].get("message", {})
        rows.append({"extra": extra, "status": st,
                     "thinking_chars": len(m.get("reasoning_content") or m.get("reasoning") or ""),
                     "answer": (m.get("content") or "")[:40], "s": round(dt, 1), "error": r.get("error")})
    return rows


def sec_tools():
    tools = [{"type": "function", "function": {"name": "bash", "description": "Run a shell command.",
              "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}]
    tq = [{"role": "system", "content": "You have a bash tool. Use it."},
          {"role": "user", "content": "How many files are in /etc? Use the bash tool to find out."}]
    tc = []
    for extra in [OFF, {"reasoning_effort": "high"}]:
        st, r, dt = chat(tq, extra, tools=tools, max_tokens=4096)
        m = (r.get("choices") or [{}])[0].get("message", {})
        calls = m.get("tool_calls") or []
        parsed = []
        for c in calls:
            try:
                parsed.append(json.loads(c["function"]["arguments"]))
            except Exception as e:
                parsed.append({"MALFORMED": str(e), "raw": c["function"].get("arguments")})
        tc.append({"extra": extra, "status": st, "n_calls": len(calls),
                   "names": [c["function"]["name"] for c in calls], "args": parsed,
                   "finish": (r.get("choices") or [{}])[0].get("finish_reason"), "s": round(dt, 1),
                   "content": (m.get("content") or "")[:200], "error": r.get("error")})
    return tc


def sec_prefill():
    # the fitcheck's ~21K-token cold prompt (unique nonce defeats any prompt cache)
    filler = " ".join(f"line {i}: the quick brown fox {time.time_ns() % 97} jumps." for i in range(1400))
    return stream([{"role": "user", "content": f"nonce {time.time_ns()}\n{filler}\nHow many lines are above? Answer briefly."}],
                  32, OFF)


def sec_decode1():
    return stream([{"role": "user", "content": "Write a 400-word explanation of how a hash table works."}], 600, OFF)


def concurrent(n):
    def one(i):
        return stream([{"role": "user", "content": f"Write a 300-word story about a lighthouse keeper named K{i}."}], 450, OFF)
    t0 = time.time()
    with cf.ThreadPoolExecutor(n) as ex:
        res = list(ex.map(one, range(n)))
    wall = time.time() - t0
    toks = sum(r.get("completion_tokens", 0) for r in res)
    return {"statuses": [r["status"] for r in res], "completion_tokens": toks, "wall_s": round(wall, 1),
            "aggregate_tok_s": round(toks / wall, 1), "per_stream_tok_s": [r.get("decode_tok_s") for r in res],
            "ttft_s": [r.get("ttft_s") for r in res], "errors": [r.get("error") for r in res if r.get("error")]}


SECTIONS = {"vision": sec_vision, "thinking": sec_thinking, "tools": sec_tools, "prefill": sec_prefill,
            "decode1": sec_decode1, "decode2": lambda: concurrent(2), "decode4": lambda: concurrent(4)}

if __name__ == "__main__":
    want = sys.argv[1:] or list(SECTIONS)
    out = {"base": BASE, "model": MODEL, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    for s in want:
        t = time.time()
        try:
            out[s] = SECTIONS[s]()
        except Exception as e:
            out[s] = {"error": repr(e)}
        print(f"[{s}] {round(time.time() - t, 1)} s", file=sys.stderr)
    json.dump(out, sys.stdout, indent=1)
