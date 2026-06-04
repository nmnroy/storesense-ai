# 🛍️ Store Intelligence

**Raw CCTV → structured events → real-time offline-store analytics API + live dashboard.**

**Two** specialty-retail stores — `ST1008` (Brigade Road, with a real POS export)
and `ST2042` (Phoenix Mall) — each with its own cameras and floor layout. The
system detects and tracks shoppers, turns their behaviour into the **prescribed
event schema** (entry/exit, zone_entered/zone_exited, queue_completed/abandoned,
with demographics + groups), and serves the metrics a manager needs — anchored on
a **North Star: offline conversion rate** — plus demographics, group and queue
analytics.

```
 CCTV clips ─▶ YOLOv8 + ByteTrack ─▶ Re-ID (id_token) + age/gender + zones ─▶ Session
 state machine ─▶ 3 event families (+ identity map) ─▶ POST /events/ingest ─▶ DB ─▶
 /metrics /funnel /heatmap /anomalies /demographics /queue /health ─▶ live dashboard
```

📐 Architecture & rationale: [`docs/DESIGN.md`](docs/DESIGN.md) ·
🧠 Key decisions: [`docs/CHOICES.md`](docs/CHOICES.md)

---

## Quick start — one command

```bash
docker compose up --build
```

That brings up **Postgres + the API + a one-shot loader** (which seeds the POS
baskets and replays the per-store event streams through the real ingest API for
**both** stores). No manual steps. When it settles:

| URL | What |
|-----|------|
| http://localhost:8000/dashboard | **Enterprise web dashboard** — exec summary, KPIs, funnel, queue, heatmap, zone-opportunity, live event stream, feed/camera health, demographics, staff/re-entry, anomalies. Store switcher (ST1008/ST2042), auto-refreshes every 2s. Panels with no telemetry source say so honestly rather than faking values. |
| http://localhost:8000/docs | OpenAPI / Swagger UI |
| http://localhost:8000/stores/ST1008/metrics | Store 1 metrics (JSON) |
| http://localhost:8000/stores/ST2042/metrics | Store 2 metrics (JSON) |
| http://localhost:8000/health | Service + feed health |

> ✅ Verified: loader seeds 24 baskets + ~1.3k events across both stores;
> `/stores/ST1008/metrics` returns 82 visitors / ~29% conversion with
> demographics, queue and group analytics; conversion is bounded (`converted ≤
> baskets`); funnel is monotonic; idempotent ingest confirmed.

---

## Local setup (no Docker) — 5 commands

```bash
python -m venv .venv && source .venv/bin/activate     # 1
pip install -r requirements-dev.txt                   # 2
python scripts/generate_seed.py                       # 3  build both stores' event streams (Store 1 from the real POS)
python scripts/seed.py                                # 4  load POS + events into SQLite (zero infra)
uvicorn app.main:app --reload                         # 5  -> http://localhost:8000/dashboard
```

No database to install — it falls back to SQLite automatically.

### Watch it update in real time
```bash
# terminal A: API running (step 5 above, against a fresh DB)
# terminal B: replay the day, paced (≈5 min for the ~11h day)
python scripts/replay.py --api http://localhost:8000 --speed 120
# terminal C: a live dashboard
python dashboard/terminal.py --api http://localhost:8000     # or open /dashboard in a browser
```

---

## Run the detection pipeline on the real clips (Part A)

This is the CV stack (torch/opencv/easyocr), kept separate from the API image.

```bash
pip install -r pipeline/requirements.txt

# both stores (reads resources/Store 1 and resources/Store 2):
./pipeline/run.sh                                   # -> data/events_ST1008.jsonl, data/events_ST2042.jsonl (+ identity maps)
# one store, straight into a running API:
STORE=ST1008 API_URL=http://localhost:8000 CLIPS_DIR="../resources/Store 1" ./pipeline/run.sh

# fast smoke run (subsample frames):
python -m pipeline.run --store-code ST1008 --clips-dir "../resources/Store 1" \
    --stride 10 --max-frames 60
```

What it does, per the store's layout file: runs YOLOv8+ByteTrack on each camera,
assigns a cross-camera person `id_token` via Re-ID (handles overlap + re-entry),
reads any burned-in timestamp by OCR (falls back to a frame clock), classifies
staff (uniform + back-of-house), estimates **age/gender** per track (lightweight
model, with a labelled heuristic fallback), resolves zones by point-in-polygon, and
emits the three prescribed event families **plus a side-channel identity map**
(`(store, camera, track_id) → id_token`) that lets the API stitch the
track-keyed zone/queue events back to a person.

> **Why a seed path too?** The clips are short and Store 1's basket window barely
> overlaps them, so detection alone gives a near-empty conversion picture. The
> pipeline proves detection on real footage; `scripts/generate_seed.py` synthesises
> a full *day* for both stores — Store 1 **derived from the 24 real baskets** — to
> exercise the API/dashboard at scale. Demographics in the seed are a clearly
> labelled deterministic stand-in. Nothing is hard-coded. Full explanation: DESIGN.md.

---

## API

| Endpoint | Returns |
|----------|---------|
| `POST /events/ingest` | Batch ≤500 of any event family. Validates (discriminated union), dedupes, idempotent per-family key, partial success with structured errors. |
| `GET /stores/{id}/metrics` | Visitors, conversion (bounded ≤ baskets), avg dwell/zone, GMV, **+ demographics, queue stats, group stats, top brands**. Staff excluded. |
| `GET /stores/{id}/funnel` | Entry → Zone Visit → Billing Queue → Purchase, monotonic (min-clamped across identity units), drop-off %. |
| `GET /stores/{id}/heatmap` | Per-revenue-zone visits + dwell (zone_entered→exited delta), normalised 0–100. |
| `GET /stores/{id}/anomalies` | Queue spike / conversion drop / dead zone, with `severity` + `suggested_action`. |
| `GET /stores/{id}/demographics` | Gender + age-bucket distribution, face-hidden %, sample size. |
| `GET /stores/{id}/queue` | Avg/p90 wait, abandonment rate, avg position, live queue depth. |
| `GET /stores/{id}/events/recent` | The latest **real ingested** events (entry/zone/queue), newest-first — backs the live event-stream panel. |
| `GET /stores/{id}/cameras` | Per-camera event counts + last-seen from the layout (real); FPS returned `null` (`fps_telemetry_enabled:false`). |
| `GET /health` | DB status + per-store last-event lag + `STALE_FEED`. |
| `GET /metrics` `/funnel` `/heatmap` `/anomalies` `/demographics` `/queue` | Convenience aliases resolving the default store from `data/stores.json`; optional `?store_id=` (e.g. `ST2042`). Same compute path as the canonical routes. |

```bash
curl -s localhost:8000/stores/ST1008/metrics | python -m json.tool
curl -s "localhost:8000/metrics?store_id=ST2042" | python -m json.tool
# idempotency: POST the same payload twice -> second returns "duplicates"
```

---

## Tests

```bash
pip install -r requirements-dev.txt
pytest                                   # 47 tests
pytest --cov=app --cov-report=term-missing
```

Covers the edge cases the brief calls out plus the new schema: per-family ingest +
idempotency, store-code canonicalisation (`store_1076`→`ST1076`), empty store,
staff exclusion, dwell-from-delta, conversion bounded ≤ baskets, funnel monotonic
clamp, demographics + groups, queue stats, multi-store routing, the session state
machine emitting the three families + group assignment, and DB-down → structured
503. Each test file opens with the AI `# PROMPT:` / `# CHANGES MADE:` block.

---

## Repository layout

```
store-intelligence/
├── pipeline/            # Part A — detection
│   ├── detect.py        # YOLOv8 + ByteTrack per camera
│   ├── reid.py          # Re-ID gallery: cross-camera dedup + re-entry -> id_token
│   ├── staff.py         # uniform + back-of-house staff classifier (+ optional VLM)
│   ├── demographics.py  # per-track age/gender (model + labelled heuristic fallback)
│   ├── zones.py         # point-in-polygon zone resolver (full zone metadata)
│   ├── timestamp_ocr.py # reads the burned-in wall clock (frame-clock fallback)
│   ├── session.py       # state machine: detections -> 3 event families
│   ├── events_schema.py # builders for entry/exit · zone · queue
│   ├── identity_bridge.py # (store,camera,track_id) -> id_token side channel
│   ├── geometry.py      # pure geometry (tested)
│   └── run.py / run.sh  # per-store orchestrator + one-command entry
├── app/                 # Part B — Intelligence API (FastAPI + SQLAlchemy)
│   ├── main.py          # endpoints (multi-store) + graceful degradation
│   ├── models.py        # discriminated-union ingest + ORM (Event/QueueEvent/TrackIdentity)
│   ├── ingestion.py     # per-family idempotent, partial-success ingest
│   ├── analytics.py     # aggregation: dwell delta, queue, demographics, groups, conversion
│   ├── store_config.py  # multi-store registry + store-id canonicalisation
│   ├── metrics.py funnel.py heatmap.py anomalies.py health.py
│   └── logging_setup.py # structured JSON logs + trace_id
├── dashboard/           # Part E — web (served at /dashboard) + rich terminal
├── scripts/             # generate_seed.py, seed.py, replay.py
├── tests/               # 47 tests, prompt blocks
├── data/                # stores.json, store_{1,2}_layout.json, pos_transactions.csv,
│                        #   seed_events_store{1,2}.jsonl, store_{1,2}_identity_map.jsonl
├── docs/                # DESIGN.md, CHOICES.md
├── Dockerfile           # light API image
├── Dockerfile.pipeline  # heavy CV image
└── docker-compose.yml
```

## Configuration
All knobs are env-overridable (see `app/config.py`): `DATABASE_URL` (Postgres in
compose, SQLite locally), `TODAY_ANCHOR`, conversion window, anomaly thresholds,
stale-feed window. `data/stores.json` registers the stores; each
`data/store_N_layout.json` defines that store's cameras, roles, zone polygons (with
`zone_type` / `is_revenue_zone`), the entry threshold and the staff signal — adding
a store is a config change, not a code change.
