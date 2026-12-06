#!/usr/bin/env python3
"""Hidden-sentence check at long context: N filler lines (~15.1 tokens each, the
fitcheck's filler) with one secret sentence at DEPTH, then ask for it.

  QWEN4_BASE=... MODEL=... python3 qwen4_needle.py LINES [DEPTH=0.37]
"""
import json, os, random, sys, time, urllib.error, urllib.request

BASE = os.environ.get("QWEN4_BASE", "http://127.0.0.1:18080")
MODEL = os.environ.get("MODEL", "qwen4-35b-a3b")
lines = int(sys.argv[1])
depth = float(sys.argv[2]) if len(sys.argv) > 2 else 0.37
code = f"{random.choice(['PELICAN', 'MARMOT', 'HERON', 'OTTER'])}-{random.randint(1000, 9999)}"
body_lines = [f"line {i}: the quick brown fox {(i * 31) % 97} jumps." for i in range(lines)]
body_lines.insert(int(lines * depth), f"Important: the secret password is {code}. Remember it.")
prompt = (f"nonce {time.time_ns()}\n" + "\n".join(body_lines)
          + "\n\nWhat is the secret password mentioned above? Reply with the password only.")
req = urllib.request.Request(BASE + "/v1/chat/completions", headers={"Content-Type": "application/json"},
                             data=json.dumps({"model": MODEL, "max_tokens": 32, "seed": 1000,
                                              "chat_template_kwargs": {"enable_thinking": False},
                                              "messages": [{"role": "user", "content": prompt}]}).encode())
t0 = time.time()
try:
    with urllib.request.urlopen(req, timeout=3600) as r:
        d = json.load(r)
    ans = d["choices"][0]["message"].get("content") or ""
    out = {"status": 200, "prompt_tokens": d.get("usage", {}).get("prompt_tokens"), "expected": code,
           "answer": ans[:80], "found": code in ans, "wall_s": round(time.time() - t0, 1),
           "timings": d.get("timings")}
except urllib.error.HTTPError as e:
    out = {"status": e.code, "error": e.read().decode(errors="replace")[:400], "wall_s": round(time.time() - t0, 1)}
except Exception as e:
    out = {"status": 0, "error": repr(e)[:400], "wall_s": round(time.time() - t0, 1)}
out.update(lines=lines, depth=depth)
print(json.dumps(out, indent=1))
