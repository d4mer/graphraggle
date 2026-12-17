# Image reader + Gemma vision model on sigma (IMG-10)

Audience: whoever has to start, stop, or debug the two units that make the ingest path able to
read an image, and whoever wires production to them in IMG-12.

Status: **running on sigma since 2026-12-17** (queue `qitem-20261217073503-960e89af6b2fff82`,
Plane GRAG-101; report `agents/ops/scratch-image-reader-deploy/REPORT.md`). **Nothing in
production talks to them yet** — the gateway and the ingest worker are unchanged and
`IMAGE_INGEST_ENABLED` is still false. That connection is IMG-12 and needs its own GO.

Code is dev-worker's `services/image_reader/` at commit `a6ed267`, staged with `git archive`
into `~/rag-vision/reader/src` (so the running tree is reproducible, not an edited copy):
`server.py` sha `75d9db49…`, `engines.py` `f279ca0e…`, `requirements.txt` `ad831db2…`.

---

## 1. What is running

| unit | port | what it is | key file (0600, value never printed) |
|---|---|---|---|
| `rag-image-reader` | 8087 (0.0.0.0) | FastAPI CPU OCR: RapidOCR 1.4.4 primary, tesseract 5.5.5 fallback (`OCR_MIN_STRINGS=3` decides the switch). One uvicorn worker = one OCR at a time. | `~/rag-vision/reader/.key_reader_8087` (sha `c808f1cb…`) |
| `rag-image-vlm` | 8085 (0.0.0.0) | `/usr/bin/llama-server` (system CUDA build, sm_75) serving gemma-3-4b-it-Q4_K_M + `mmproj-gemma-3-4b-f16`, `-c 4608 -np 1`, OpenAI-compatible `/v1/chat/completions` | `~/rag-rerank/.key_image_vlm_8085` (sha `f6a0b5fb…`) |

Both are **systemd user units** (`~/.config/systemd/user/`), enabled, with
`Restart=always RestartSec=<5|10> Nice=10` — the same shape as `rag-rerank-bge` and
`rag-embed-bge`. `loginctl show-user maverick --property=Linger` is `yes`, so they come up at
boot; that has **not** been proven by an actual reboot (see §6).

Layout on sigma: `~/rag-vision/reader/{src,venv}` (venv 592 MB, `/usr/bin/python3.12`, CPU
`onnxruntime` — deliberately **not** `onnxruntime-gpu`), `~/rag-vision/vlm/vram_guard.sh`,
`~/rag-vision/logs/`, models in `~/rag-vision/models/` (`sha256sum -c SHA256SUMS` both OK at
deploy: 2,489,757,856 B + 851,251,104 B).

The VLM's GPU pin is the production pattern, learned the hard way in the rerank deploy: this
llama-server build rejects `--device <UUID>`, so enumeration is pinned by
`Environment=CUDA_VISIBLE_DEVICES=GPU-a319e42a-fa4c-fb3f-a6d2-876997139902` and `--device CUDA0`
takes whichever CUDA label that leaves. The 2060 SUPER is shared with **production rerank :8083
and embeddings :8084**; the 5060 Ti and the 4060 Ti belong to other workloads and are never
targets here.

## 2. Commands

`systemctl --user` over ssh needs the bus address, exactly like every other user unit on this
host:

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus

systemctl --user status rag-image-reader rag-image-vlm     # state + NRestarts
systemctl --user restart rag-image-reader                  # after rotating its key
systemctl --user stop rag-image-vlm                        # frees ~3.7 GB of the 2060
systemctl --user start rag-image-vlm                       # runs the guard first (see §3)
journalctl --user -u rag-image-vlm -n 50 --no-pager
curl -s localhost:8087/health                               # {"status":"ok","engines":[…]}
curl -s localhost:8085/health                               # llama-server, open
```

An OCR by hand (the key never has to appear in a shell history line this way — prefer a file):

```bash
curl -s -H "Authorization: Bearer $(cat ~/rag-vision/reader/.key_reader_8087)" \
     -F file=@some.png localhost:8087/ocr | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["engine"], len(d["lines"]), d["elapsed_ms"], "ms")'
```

Disable both (rollback, also stops them coming back at boot):

```bash
systemctl --user disable --now rag-image-vlm rag-image-reader
```

Production is untouched by that: rerank/embed are separate units and were never restarted.

## 3. The VRAM guard (why the VLM cannot starve production)

`~/rag-vision/vlm/vram_guard.sh` is `ExecStartPre` of `rag-image-vlm`, so it runs before every
start **including the automatic restart after a crash** — a crash-loop cannot stack a second
model onto the card. It refuses (non-zero exit, so systemd does not start the service) when:

* the 2060 already uses more than `VLM_BASELINE_MIB + VLM_HEADROOM_MIB` = **1637 + 1800 =
  3437 MiB**, i.e. something other than rerank+embed is loaded; or
* `rag-rerank-bge` or `rag-embed-bge` is inactive, has `NRestarts != 0`, or fails `/health`.

Every run appends to `~/rag-vision/logs/vram_guard.log`. **If the production models change
(a different quant, a second embedding model), `VLM_BASELINE_MIB` is stale** — measure
`nvidia-smi --query-gpu=memory.used -i 0` with only the two production units running and set it
in the unit file (`Environment=VLM_BASELINE_MIB=…`).

Measured headroom with all four units up: card total **5395 MiB at load, 5503 MiB after a
30-image soak**, VLM process 3758 MiB, 2297 MiB still free. The deploy used a hard stop of
**7200 MiB** in the start-and-watch script (`scripts/c2_vlm_unit.sh` stops the unit on the spot);
it is not a permanent runtime watchdog — if you want a watchdog that runs *during* inference, that
is a new piece of work, not something these units have.

## 4. Keys

Both endpoints need `Authorization: Bearer <key>`; `/health` is open on all four services.
Reader reads its file **per request**, so rotating it is just editing the file (mode 600) — no
restart. llama-server reads it at start, so rotate + `systemctl --user restart rag-image-vlm`.
Neither value has ever been printed into a log, comment, or report; they are identified by path
and sha256 prefix only.

## 5. What it costs, measured (30 synthetic images, one at a time)

| | reader (`/ocr`) | VLM (`/v1/chat/completions`) | production |
|---|---|---|---|
| ground-truth recall | 420/456 = **92.1%** (feasibility rapidocr 1.2.3: 87.5%) | 419/456 = **91.9%** with reader hints (feasibility gemma+hints: 85.5%) | unchanged |
| latency | mean 1130 ms, max 4534 ms in the soak (VLM loaded and warm); the earlier stand-alone pass, which was the first one after the venv was built, was slower: mean 1680 ms, max 6480 ms | mean **3.06 s**, p50 2.68 s, max 5.79 s | rerank 0.32 s → 0.07 s, embed 0.31 s → 0.05 s before/after the soak |
| quality caveat | flow-diagram recall **60.0%** vs 93.3% on rapidocr 1.2.3 (screenshots/charts/slides/scans all improved; scanned pages 15.0 → 75.0) | **48 fabricated digit groups** across 30 images vs 29 in the feasibility run | :8083 and :8084 answered 200 at all 30 iterations, `NRestarts` 0 throughout |

Read that as: OCR hints got better, the VLM invents more numbers with them, and diagrams are
worse than the old engine. IMG-11 (Hermes judging real images) decides whether anything changes;
this deploy changed no pins, no `OCR_MIN_STRINGS`, no engine order.

## 6. Not proven / not done here

* **Reboot**: units are enabled and lingering is on, but nobody has rebooted sigma to watch them
  come up. If a boot-time start is refused, read `~/rag-vision/logs/vram_guard.log` first — the
  most likely cause is the guard seeing production units not-yet-healthy rather than a broken unit.
* **`IMAGE_INGEST_ENABLED` is still false** and the gateway/worker know nothing about :8085/:8087.
* The reader is reachable on 0.0.0.0 like the production units (so the Thinkpad can use it in
  IMG-12); if the operator wants sigma's LAN surface smaller, that is a bind-address decision for
  all four units, not just these.
* `--path` is deliberately **not** set on the VLM (the feasibility run served `~/rag-vision` as
  static files; a unit should not).

## 6b. The quality escape hatch: deltahome Basalt (documented, not deployed here)

The GRAG-101 brief asks for the fallback to be documented, and the §5 numbers say when you will
want it — the local VLM fabricates numbers (48 digit groups over 30 images) and the reader is now
weak on flow diagrams (60.0%). The feasibility run measured the alternative
(`~/rag-vision/REPORT.md` §"Fallback: deltahome Basalt", `~/rag-vision/data/basalt_results.json`):

| | local gemma-3-4b on the 2060 | deltahome Basalt (`qwen3.8-flash-next`, `--vision`, 262k ctx) |
|---|---|---|
| recall (3 shared samples) | 43/45 on a00 in C3 | **100%** on all 3 samples, **0 fabrications**; correctly answered `NO TEXT` on the logo image |
| latency | 2–6 s/img | **11.8–106.8 s/img** |
| where it runs | sigma's 2060 (shared with production rerank/embed) | deltahome, off sigma; reached by `ssh -N -L 12345:127.0.0.1:1234 deltahome`, server config already allows sigma's tunnel host `100.64.0.2`, key `~/freetoken/api-key` on deltahome |

Use it for the **hard tail** (diagrams, charts, low-confidence OCR), never the bulk: the feasibility
estimate was 10–20% of a ~130-image first pass = 13–26 min off-sigma. Choosing *when* to fall back
is a gateway/ingest-side decision (`services`→ client in IMG-07/IMG-12), not a property of these
two units — nothing here calls Basalt, and this deploy started, stopped or reconfigured nothing on
deltahome.

## 7. Failure playbook

* **`rag-image-vlm` will not start** → `journalctl --user -u rag-image-vlm -n 50`; if the guard
  lines show `ABORT`, fix what it complained about (usually VRAM above 3437 MiB, or a production
  unit that restarted) rather than disabling the guard.
* **`/ocr` 500 `{"error":"engine_error"}`** → both engines failed; `journalctl --user -u
  rag-image-reader`. RapidOCR model files live inside the venv
  (`venv/lib/python3.12/site-packages/rapidocr_onnxruntime/models/`).
* **OCR suddenly slow** → check whether the VLM is busy: both are CPU-hungry and the reader is
  Nice=10; the numbers above already include that contention.
* **Production rerank/embed slow or restarting** → `systemctl --user stop rag-image-vlm` (one
  command, frees ~3.7 GB), verify :8083/:8084, then investigate.
* Answers did not change for anyone: no consumer is wired to these yet.

Artifacts: `agents/ops/scratch-image-reader-deploy/` (this task's scripts, `logs/`, `out/` with
`pip_freeze.txt` and the two eval JSONs) on the sigma repo mirror.
