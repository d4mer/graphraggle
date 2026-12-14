# ops-runner: pin the gateway image on the Thinkpad host and drop the build blocks (QUEUE ONLY AFTER the embedding deploy has reported; operator GO 2026-12-14 "queue the host compose sync after the embedding deploy")

Why: the host compose.yml builds gateway-api/ingest-worker from the Thinkpad working tree (no rerank_gate.py there). A plain `docker compose build` / `up --build` would silently produce a gateway WITHOUT the rerank gate. Repo master (2ccea4b, worker/compose-pin) now has the safe form: `image: local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}`, no `build:`, and `compose.build.yml` for explicit builds. See docs/ops/rerank-gpu-runbook.md section 5.
Role-file rules apply (script-file steps, backups first, no secrets printed, stop and ask on any deviation). No container is recreated by this brief unless Part C says so.

## A: read-only comparison
A1. The host compose.yml is host-managed and differs from the repo file (profile overlay `env_file`, other host edits). Do NOT overwrite it with the repo file. By script, produce a masked diff host vs repo compose.yml and list every difference in the two gateway services and elsewhere (names only, no values of secrets).
A2. Record running images/ids for lightrag-server, rag-gateway-api, rag-ingest-worker, and the images still present for rollback.

## B: the change (backup first: compose.yml and .env, mode 600, cmp, off-host copy as before)
B1. In the host compose.yml change ONLY the two gateway services: `image: local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}` for both, and REMOVE their `build:` blocks (keep `pull_policy: never`, env_file, everything else). Assert by script that exactly those lines changed.
B2. Add `compose.build.yml` from the repo (tag 2ccea4b or later; get it from the existing bundle clone or a new bundle, verify sha256) next to the host compose.yml, unused by default.
B3. `.env`: add `GATEWAY_IMAGE_TAG=rerank-gpu-1` (the tag production runs now). One key only.
B4. Pre-flight: `docker compose config | grep image:` must show `local/rag-gateway:rerank-gpu-1` for both gateway services, and no `build:` in the rendered document. Also `docker compose config` must show the same env_file lists and volumes as before (compare with the backup rendering).

## C: no recreate needed, but PROVE it is a no-op
C1. `docker compose up -d --dry-run` (or `docker compose config --hash "*"`) for the three services: the config hash of gateway-api and ingest-worker must be unchanged vs before (the image string resolves to the same tag), so a later `up -d` does not recreate anything. If the hash changes, STOP and report; do not recreate on your own.
C2. Health 200/200, store counts unchanged, container ids unchanged.

## Rollback
Restore compose.yml and .env from the backups (cmp). Nothing was recreated, nothing to re-verify except health.

## Deliverable
~/rag-project/scratch/compose-pin/REPORT.md on the Thinkpad (STATUS line 1: APPLIED / ROLLED BACK / STOPPED) + pointer in your hand-back note.
