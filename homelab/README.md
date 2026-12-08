# Strata on the homelab (`homelab/main`)

Fork of [Niko1221/Strata](https://github.com/Niko1221/Strata) for running Qwen3.8-Flash-Next on
**adell** (RTX 3090 24 GB, Ryzen 9 5950X, 128 GB DDR4, Fedora 43) as a candidate replacement for the
llama-server `qwen3.8:27b` backend in the homelab cluster (`clusters/homelab/llama-server/` in the
homelab repo). Upstream code is untouched; everything here lives in `homelab/`.

Branch convention: `main` tracks upstream, `homelab/main` = upstream + this directory. Rebase onto
`upstream/main` to update.

**2026-12-06:** Qwen4-35B-A3B trial against the llama.cpp `llama-server-qwen4` that now serves the
`fast`/`thinking` routes. See [Qwen4-35B-A3B trial](#qwen4-35b-a3b-trial-2026-12-06) below.

## What's here

| File | Purpose |
| --- | --- |
| `build-in-container.sh` | Builds the engine and `strata-vision` in a CUDA 13.0 Ubuntu container and stamps `engine/BUILD.json` so setup never compiles on the host |
| `strata-iq3_xxs.json` | The run config as tested on adell (paths under `/srv/strata`), `vision.max_tokens` raised to 4096 |

## Install on adell (as done 2026-10-04)

Data lives on a dedicated LV because `/` is ~90% full:
`vg1/strata` (200G, SATA SSD), xfs, mounted at `/srv/strata`. **Not in fstab** - remount after a reboot:
`sudo mount /dev/vg1/strata /srv/strata`.

```sh
cd /srv/strata && git clone -b homelab/main https://github.com/jhjaggars/Strata && cd Strata
# 1. first setup run: creates .venv and fetches llama.cpp, then fails on the host compile (expected)
./setup.sh --yes --family qwen --model IQ3_XXS --context 131072 --vision no \
  --data-dir /srv/strata/data --no-start --no-browser
# 2. build in a container instead
homelab/build-in-container.sh
# 3. setup again: skips the compile, downloads ~76 GB + MTP layer + vision encoder, writes the run files
./setup.sh --setup --yes --family qwen --model IQ3_XXS --context 131072 --vision gpu --vision-tokens 4096 \
  --data-dir /srv/strata/data --no-start --no-browser
# 4. add the sampling block (without it the server decodes greedy) - or copy homelab/strata-iq3_xxs.json
```

Re-run `homelab/build-in-container.sh` after every upstream update: `BUILD.json` records source hashes,
and a stale hash makes setup try (and fail) to recompile on the host.

## Run

The GPU is shared with llama-server, which must be held at 0 first (Flux reverts a bare `kubectl scale`):

```sh
kubectl annotate deploy/llama-server -n open-webui kustomize.toolkit.fluxcd.io/reconcile=disabled --overwrite
kubectl scale deploy/llama-server -n open-webui --replicas=0
ssh adell 'sudo systemd-run --unit=strata-trial --uid=jhjaggars --gid=jhjaggars -p LimitMEMLOCK=infinity -p CPUWeight=50 -p IOWeight=50 \
  -p WorkingDirectory=/srv/strata/Strata /bin/sh /srv/strata/Strata/run-iq3_xxs.sh'
```

`LimitMEMLOCK=infinity` is required: Strata pins ~40 GiB of experts and the default memlock limit is 8 MiB.
Ready in ~2-2.5 min (experts load at ~0.5 GiB/s off the SATA SSD). Serves `127.0.0.1:8080` only; reach it
with `ssh -L 18080:127.0.0.1:8080 adell`. Undo: `systemctl stop strata-trial`, scale llama-server to 1,
remove the annotation.

## Measured 2026-10-04 (IQ3_XXS, 128K context, KV streaming, 1 slot)

Against llama-server `qwen3.8:27b` UD-IQ4_XS @196608 on the same GPU:

| | llama-server 27B | Strata |
| --- | --- | --- |
| homelab agentic eval, 80 paired runs (medium effort) | 80/80 | 75/80 - all 5 fails are `harness_probed` runs (35/80 probed the fake kubectl; 27B: 0/80); clean 45/45 |
| reasoning chars / task (geo-mean ratio) | 1.00 | 1.04 (n.s.) |
| wall clock / task (geo-mean ratio) | 1.00 | **0.67** (95% CI 0.58-0.77) |
| cold prefill | ~500 tok/s at 130K | 1,750-2,270 tok/s up to 114K (**52 s TTFT at 114K**) |
| decode | - | ~97 tok/s short, 65 at 114K depth |
| paperless OCR, 25 docs, blind Sonnet judge | 85.3, 444 s | **90.7 @4096 img tokens, ~225 s**; 87.0 @1024, 141 s |

**Never serve OCR at the default 1,024 image tokens**: a full 1700x2200 page is downscaled to ~108 dpi, and
on a dense waiver it invented contract clauses (score 30 vs 98 at 4096). Vision on costs ~1.1K experts of
VRAM cache (10,468 -> 9,385).

Production load (7 days of llama-server metrics) is ~1.8% busy and single-request 96% of the time, so the
1-slot default is fine; an M/G/1 estimate puts the busiest-hour mean added wait at ~3.5 s.

Raw results are in the homelab repo: `evals/homelab/results/strata_iq3xxs_medium.json`,
`evals/ocr/strata_*`.

## Gotchas

- No server-side default reasoning effort: requests without one think at **high**, which spent 4,000
  tokens on a one-line question. Clients/gateway must send `reasoning_effort` (or
  `chat_template_kwargs.enable_thinking`).
- No `sampling` block in the config = greedy decoding.
- `/metrics` is the web UI's JSON, not Prometheus format.
- `response_format: json_schema` is prompted + validated (502 on a miss), not grammar-constrained.
- The stock chat template is used; the homelab llama-server's patched agentic template does not apply.
- With the default adaptive expert cache, seeded sampling is not reproducible run to run.

## Not yet tested

- `--conversation-cache-mib 8192 --conversation-cache-slots 4` in `args`: parks alternating
  conversations in RAM so two agents taking turns don't each re-read their history (default caches one).
- Real gateway traffic (point the `qwen3.8` route at Strata for a day).
- Running in-cluster (needs an image, a `/metrics` adapter, and a local volume for the 29 GB SSD table).

## Qwen4-35B-A3B trial (2026-12-06)

Strata 0.2.28 (engine `strata-q4-lite` 0.1.75.1, linux-x86_64 CUDA 13 release package: no container build
needed) on adell's RTX 3090 (250 W cap), against the production llama.cpp `llama-server-qwen4` (Unsloth UD-IQ3_S
+ vision, `-c 131072 -np 4 --kv-unified`, q8_0 KV, MTP depth 1). Window 14:54-16:03 EST: `llama-server-qwen4`
held from Flux (`reconcile=disabled`) and at 0 replicas; `fast`/`thinking` were down for 69 minutes.

### Install (this clone layout)

Upstream rewrote its history before 0.2.26 (no common ancestor with this fork's old `main`), so this branch is
`upstream/main` plus the `homelab/` commit. Installed next to the October clone, data on the same LV:

```sh
sudo mount /dev/vg1/strata /srv/strata          # not in fstab
cd /srv/strata && git clone --depth 1 -b trial/qwen4 https://github.com/jhjaggars/Strata Strata-q4 && cd Strata-q4
# Run with the GPU FREE: setup sizes MTP/pictures from free VRAM (with llama.cpp loaded it saw <6 GB and turned both off)
./setup.sh --yes --family qwen4-35b-a3b --model Balanced  --context 262144 --vision yes --mtp on \
  --data-dir /srv/strata/data-q4 --no-start --no-browser
./setup.sh --setup --yes --family qwen4-35b-a3b --model UD-IQ4_XS --context 262144 --vision yes --mtp on \
  --data-dir /srv/strata/data-q4 --no-start --no-browser
```

The engine lands in `~/.local/share/strata/components/` (root fs, ~0.9 GB); models in `/srv/strata/data-q4`
(Balanced 22.6 GB + PLE Q8_0 21.8 GB + vision + MTP; UD-IQ4_XS ~41 GB more). The LV is at 94% after both.
Then edit the run config (`terminal/strata-qwen4-35b-a3b-*.json`): `"drafting": "mtp"` (a first run with a busy
GPU writes `off`, and it sticks), `"effort": "off"` (our server default is thinking off), the sampling block
(Qwen4's thinking recommendation, as in `deployment-qwen4.yaml`), and `"parallel": 4` for the GGUF build.
The configs as measured: `strata-qwen4-balanced-512k.json`, `strata-qwen4-ud-iq4_xs-4slot.json` (that file has
`--max-context 524288` and `vision.max_tokens` 4096; the 262K numbers below are with 262144).

```sh
ssh adell 'sudo systemd-run --unit=strata-trial --uid=jhjaggars --gid=jhjaggars -p LimitMEMLOCK=infinity -p CPUWeight=50 -p IOWeight=50 \
  -E HOME=/home/jhjaggars -p WorkingDirectory=/srv/strata/Strata-q4/terminal \
  /bin/sh /srv/strata/Strata-q4/terminal/run-qwen4-35b-a3b-ud-iq4_xs.sh'
```

### Measured (one sample each unless noted; `qwen4_bench.py`, `qwen4_needle.py`, raw JSON in `results-2026-12-06/`)

Speeds are client-side from the stream (first to last token); llama.cpp was re-measured the same way the same
afternoon, before the window.

| | llama.cpp UD-IQ3_S, 4 slots | Strata Balanced, 1 slot | Strata Balanced, 4 slots | Strata UD-IQ4_XS, 4 slots |
| --- | ---: | ---: | ---: | ---: |
| VRAM after load / peak | 21,992 / 22,238 MiB (12-04) | 23,586 / 23,724 | 22,706 / 23,900 | 23,374 / 23,538 |
| experts on the card | all | 94% | 77% | all (GGUF build) |
| load time | ~70 s | ~1 min 45 s | ~2 min | ~1 min 40 s |
| decode, 1 stream, thinking off | 121 tok/s | 106 | 63 | **196** |
| 2 streams: total (each) | 153 (81) | - | 97 (51-55) | **211 (109-113)** |
| 4 streams: total (each) | 206 (54-57) | - | 123 (34) | **294 (77-83)** |
| cold prefill, ~21.2K tokens | 2,725 tok/s | 2,414 | 1,534 | **4,571-4,585** (2,006 on the first request after start) |
| 1536x1536 image | 2,341 tokens, 1.9 s (12-04) | 1,061 tokens, 17 s | 1,061 tokens, 62 s | 326 tokens / 1.5 s at the default 300; **2,341 tokens / 20 s** at 4096 (CPU reader) |
| hidden sentence, ~260-280K | (`-c 131072`) | found, 282K, 1,820 tok/s, 44 tok/s decode | - | found, 259K, 3,345 tok/s, 172 tok/s decode |
| hidden sentence, ~522K | - | found, 1,494 tok/s (350 s), 42 tok/s | - | found, 2,736 tok/s (192 s) |
| `evals/homelab`, 8 tasks x seeds 1000-1002, effort high | 19/24 (12-04) | 21/24 (512K, 1 slot) | - | **23/24** |

Eval detail (per task, Strata IQ4_XS / Balanced / llama.cpp): flux_stuck 3/3, 2/3, 1/3; config_trace_ctx 2/3, 1/3,
0/3; the other six 18/18 on all three. No bad tool-call JSON or truncation anywhere; 10 and 8 of 24 runs probed the
harness (llama.cpp: 9). llama.cpp's config_trace_ctx losses were its media-marker HTTP 400 and two harness crashes,
so the gap there is partly the server, not the model. Paired on runs both passed, Strata took **1.42x (IQ4_XS) /
1.46x (Balanced) the wall clock** and **1.51x / 1.45x the reasoning characters** of the llama.cpp run, despite the
faster decode: it thinks more at `reasoning_effort: high` than our patched template does. The llama.cpp arm is
UD-IQ3_S, so quant and server differ at once.

Tool loop (#8112, undeclared tool-call markup not retried for qwen4): a pi agent loop (read -> write -> bash,
thinking off and high, `PI_CODING_AGENT_DIR` pointing at a provider for the trial endpoint) worked on both builds,
and no eval run returned tool markup as text. The bug was not hit; it is still open upstream.

### What broke or surprised

- **Balanced is slower than our llama.cpp** on every speed number except long context, and 4 slots cost it a
  lot (experts spill to RAM: 94% -> 77% on the card). It is built for a 24 GB card with nothing else; the GGUF
  build is the one that fits a 3090 well.
- **Pictures are slow on Strata by default.** Setup writes the GGUF build's reader with `"gpu": false` (upstream's
  choice, docs/QWEN4_35B.md section 10): 20 s for a 1536x1536 image at 4096 tokens vs 1.9 s on llama.cpp. Balanced
  reads on the GPU but only 1,061 tokens and 17-62 s. The GGUF default of 300 image tokens is far too low for OCR
  (see the October finding above). **Fix: `"gpu": true`** (second window, below).
- **RAM.** The PLE table is locked in RAM (Q8_0, 20.3 GiB) plus pinned experts; with the qemu VM running, adell
  had 4-9 GB available during the trial. `--ple q4` halves the table (not tried).
- `setup` picks MTP and pictures from *free* VRAM: run it with the GPU free, or fix `drafting` by hand.
- `/health` reports `images: false` for Balanced although the engine loads the vision file and answers images.
- The thinking switches differ from our patched template: `enable_thinking:false + reasoning_effort:high` does
  not think on Strata (it does on llama.cpp's patched template).
- Stopping the service prints a `BrokenPipeError` traceback and exits 1 (harmless).

### Pictures on the GPU (second window, 16:32-16:35 EST)

`strata-qwen4-ud-iq4_xs-4slot-gpuvision.json`: the UD-IQ4_XS 4-slot 262K config with `vision.gpu` true and
`vision.max_tokens` 4096. The released `strata-vision` (0.1.75.1 package) is CUDA-linked and reads Qwen4's mmproj
on the GPU.

| | reader on CPU | reader on GPU |
| --- | ---: | ---: |
| 1536x1536 image (2,341 tokens) | 20 s | **1.9 s** first, 0.8 s second |
| VRAM of the reader | 0 | 1,516 MiB (peak 23,589 MiB total) |
| experts on the card | 10,240 (all) | 9,332 (91%) |
| decode, 1 stream | 196 tok/s | 191 |
| 4 streams total (each) | 294 (77-83) | 264 (72-80) |
| cold prefill 21.2K | 4,571-4,585 tok/s | 4,534 |

The GPU reader matches llama.cpp's picture time for ~2-10% less decode. If Strata is adopted, use it.

## 24-hour live test (2026-12-06 19:34 to 2026-12-07 19:41 EST): switched to Strata (user, Dec 7)

Strata served all real traffic for a day: `fast`, `thinking` and llama.jaggars.cc, through the
`llama-server-qwen4` Service. **Decision: switched to Strata (user, Dec 7).** It was not rolled back at the end,
and it still serves. The setup is temporary, though (see "What is still temporary" below).

### How it is wired today

- On adell, the transient systemd unit `strata-live`, started with
  `systemd-run --unit=strata-live ... -p LimitMEMLOCK=infinity -p CPUWeight=50 -p IOWeight=50 -p Restart=on-failure`.
  It runs `/srv/strata/Strata-q4/terminal/run-live.sh`: `serve/server.py --engine strata --config
  strata-qwen4-35b-a3b-ud-iq4_xs.json --host 10.42.1.1 --port 8090 --no-api-key`. It listens only on adell's
  pod-network address, which is the same exposure the old ClusterIP had.
- The config is `strata-qwen4-ud-iq4_xs-live.json`: UD-IQ4_XS, 262144 context, 4 slots, pictures on the GPU, plus
  `allowed_hosts` for the Service and ingress names. Without them Strata refuses the gateway's requests.
- In namespace open-webui: the Service `llama-server-qwen4` has no selector and points at a manual Endpoints object
  (10.42.1.1:8090). `deploy/llama-server-qwen4` is at 0 replicas, and both carry the Flux hold
  `kustomize.toolkit.fluxcd.io/reconcile: disabled`. The rollback steps are on adell in `/srv/strata/ROLLBACK-strata-live.md`.

### The day's numbers (Strata's `/metrics` totals and journal, adell RTX 3090)

| | |
| --- | ---: |
| requests (a handful were test requests at cutover) | 182 |
| finished `stop`, no cancels | 182 |
| errors, tracebacks, refused requests | 0, 0, 0 (6 refused at cutover were test requests, before the host fix) |
| restarts | 0 (unit active since 19:36:09 Dec 6) |
| tokens out / prompt tokens / reused from earlier turns | 44,307 / 2,888,844 / 2,063,541 (71%) |
| decode, all requests (output tokens / decode time) | 215 tok/s |
| decode, 79 answers of 100+ tokens | median 222, p10 184, p90 249, min 103, max 277 tok/s |
| prefill, fresh prompt tokens / prompt time | 3,867 tok/s |
| largest prompt | 51,967 tokens |
| MTP draft acceptance | 78% |
| VRAM | 23,573 MiB |

The log does not mark which requests asked for thinking, so there is no thinking / non-thinking split. Nearly all
traffic was short tool-calling turns from Honcho's deriver and dreamer, with prompts of 4K to 52K tokens.

Memory on adell over the day (Prometheus node-exporter, Dec 7 00:36Z to Dec 8 00:41Z):
- MemAvailable: median 44.8 GiB, lowest 16.3 GiB (15:03 Dec 7).
- Memory PSI: some and full both peaked at 0.005 (12:32 Dec 7). No minute went over 0.10.
- Swap use: 0.19 to 0.23 GiB.

Strata's engine process had 10.7 GiB locked and 47 GB resident, and its cgroup used 37 GB.

### Incidents

- **15:49 Dec 6, before the live test:** a Strata load during the trial lined up with a full memory stall on
  adell (PSI full 0.89 at 20:51Z, then a Prometheus scrape gap until 21:02Z). adell's API server dropped out at
  15:50:19, and 55 pods were evicted at 15:56:09, including csb-vm. The cause is a timing match only, because adell's
  logs from that window have rotated out. Since then, k3s has `MemoryMin=8G` (homelab #482), and Strata runs with
  `CPUWeight=50 IOWeight=50`. Strata was not reloaded during the live test.
- **Rejected tool calls, 05:02 and 05:03 Dec 7 (2 of 182):** both came from Honcho's dreamer
  (`honcho-deriver`, the deduction step). After about 20 `search_memory` calls, the model wrote a
  `create_observations_deductive` call that Strata did not read as a call of a declared tool. Strata returned it as
  text, and Honcho took that text as the step's final answer and moved on to the next step without a retry. Those
  two dream runs lost their deductions. This is not new with Strata: Honcho's log shows the same ending under
  llama.cpp twice on Dec 6 (03:46Z and 13:46Z). Deductions were saved in 3 of 5 dream runs on Strata, and in 3 of 9
  on llama.cpp. Whether Honcho leaves the tool out of that last request is not checked (I could not read its source in
  the pod).
- A caller sends `json_schema` response formats. Strata lacks the `jsonschema` package, so those answers are
  only checked to be one JSON object.

### What is still temporary

1. `strata-live` is a transient unit. It does not survive a reboot.
2. `/srv/strata` (LV `vg1/strata`, 200 GB XFS, 95% full) is not in fstab.
3. The Service has no selector and points at a hand-made Endpoints object. Flux is held off the Service and the
   Deployment, so their YAML in the homelab repo no longer matches what runs.
4. `deploy/llama-server-qwen4` (llama.cpp) is at 0 replicas, by hand.
5. `Restart=on-failure` reloads the model after a crash. A reload is the step that stalled adell on Dec 6.
6. The gateway still advertises llama.cpp's window: 122,880 input tokens (`fast`) and 114,688 (`thinking`).
   Strata allows 262,144. The PodMonitor for llama-server-qwen4 matches no pod.
