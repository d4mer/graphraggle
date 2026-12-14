# worker: make a rebuild of the gateway images safe (compose pins image, build is explicit) — repo change, docs + compose only

Context: ops-runner's deploy report (Thinkpad scratch/rerank-gpu/REPORT.md, deviation 4). In compose.yml, `gateway-api` and `ingest-worker` carry `build: {context: ., dockerfile: Containerfile}` with `image: local/rag-gateway:latest` and `pull_policy: never`. The Thinkpad working tree `.` is not a git checkout of master (its app/ lacks rerank_gate.py), so a plain `docker compose build` / `up --build` there silently produces a gateway WITHOUT the rerank gate (and prod now runs `local/rag-gateway:rerank-gpu-1`, pinned on the host).
Base: branch from current origin/master. Docs/compose/script only, no app code change.

Do:
1. compose.yml in the repo: make the image tag a variable (`image: local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}`) for both services and move the `build:` blocks into a separate override file (`compose.build.yml`) used only on purpose (`docker compose -f compose.yml -f compose.build.yml build`). Default `up`/`up --build` then cannot rebuild from a stale tree.
2. scripts/install_rag_stack.sh generates a compose with the same build blocks: keep it working (installer flow still builds on first install), and add a comment/note explaining the production rule. Do not change what existing installs get unless a test covers it; if unsure, leave the installer and document.
3. docs/ops (rerank-gpu-runbook section 5 + docs/ops/README.md + a change-log entry): "build images from a tagged clone/bundle, pin the tag in .env or compose `image:`, never `--build` in the working tree"; give the exact build command used by the deploy (docker build from the clone with the host Dockerfile, tag `local/rag-gateway:<tag>`).
4. Tests: keep the suite green (`.venv/bin/python -m pytest tests/ -q`); add a small test only if compose/docs drift tests exist for these files.
Hand back via queue handoff with the exact suite line. I merge and push; the HOST compose edit on the Thinkpad is a separate ops step after your merge (not yours).
