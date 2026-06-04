# 🛍️ Store Intelligence

**Raw CCTV → structured events → real-time offline-store analytics API + live dashboard.**

One specialty-retail store (`ST1008`, Brigade Road, Bangalore), five cameras, a
real POS export. The system detects and tracks shoppers, turns their behaviour
into a validated event stream, and serves the metrics a store manager actually
needs — anchored on a single **North Star: offline conversion rate**.

```
 CCTV clips ─▶ YOLOv8 + ByteTrack ─▶ Re-ID (cross-cam dedup + re-entry) ─▶ Session
 state machine ─▶ events ─▶ POST /events/ingest ─▶ PostgreSQL ─▶
 /metrics /funnel /heatmap /anomalies /health ─▶ live dashboard
```

📐 Architecture & rationale: [`docs/DESIGN.md`](docs/DESIGN.md) ·
🧠 Key decisions: [`docs/CHOICES.md`](docs/CHOICES.md)

---

## Quick start — one command

```bash
docker compose up --build
```

That brings up **Postgres + the API + a one-shot loader** (which seeds the POS
baskets and replays the event stream through the real ingest API). No manual steps.
When it settles:

| URL | What |
|-----|------|
| http://localhost:8000/dashboard | **Live web dashboard** (auto-refreshes every 2s) |
| http://localhost:8000/docs | OpenAPI / Swagger UI |
| http://localhost:8000/stores/ST1008/metrics | Today's metrics (JSON) |
| http://localhost:8000/health | Service + feed health |

> ✅ Verified: `docker compose up` → all containers healthy, loader loads 24
> baskets + 1094 events, `/metrics` returns 83 visitors / 22.9% conversion,
> idempotent ingest confirmed against Postgres.

---

## Local setup (no Docker) — 5 commands

```bash
python -m venv .venv && source .venv/bin/activate     # 1
pip install -r requirements-dev.txt                   # 2
python scripts/simulate.py                            # 3  build the day's event stream from the real POS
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

# point it at the folder containing CAM 1.mp4 … CAM 5.mp4
./pipeline/run.sh                                   # writes data/events.jsonl
# or feed straight into a running API:
API_URL=http://localhost:8000 CLIPS_DIR="../resources/CCTV Footage" ./pipeline/run.sh

# fast smoke run (subsample frames):
python -m pipeline.run --clips-dir "../resources/CCTV Footage" \
    --out data/events.jsonl --stride 10 --max-frames 60
```

What it does, per `data/store_layout.json`: runs YOLOv8+ByteTrack on each camera,
assigns a cross-camera global `visitor_id` via Re-ID (handles overlap + re-entry),
reads the burned-in timestamp by OCR, classifies staff (black uniform + back-room),
resolves zones by point-in-polygon, and emits the full event catalogue. A committed
real sample lives at `data/events_real_sample.jsonl`.

> **Why two data paths?** The clips are ~2.3 min and contain no POS basket in their
> window, so detection alone gives a near-empty conversion picture. The pipeline
> proves detection on real footage; `scripts/simulate.py` synthesises a full *day*
> of events **derived from the 24 real baskets** to exercise the API/dashboard at
> scale. Neither is hard-coded. Full explanation: DESIGN.md §7.

---

## API

| Endpoint | Returns |
|----------|---------|
| `POST /events/ingest` | Batch ≤500. Validates, dedupes, idempotent by `event_id`, partial success with structured errors. |
| `GET /stores/{id}/metrics` | Unique visitors, conversion rate, avg dwell/zone, queue depth, abandonment, GMV. Staff excluded. |
| `GET /stores/{id}/funnel` | Entry → Zone Visit → Billing Queue → Purchase, session-based (no double counting), drop-off %. |
| `GET /stores/{id}/heatmap` | Per-zone visits + dwell, normalised 0–100, `data_confidence` flag. |
| `GET /stores/{id}/anomalies` | Queue spike / conversion drop / dead zone, with `severity` + `suggested_action`. |
| `GET /health` | DB status + per-store last-event lag + `STALE_FEED`. |

```bash
curl -s localhost:8000/stores/ST1008/metrics | python -m json.tool
# idempotency: POST the same payload twice -> second returns "duplicates": 1
```

---

## Tests

```bash
pip install -r requirements-dev.txt
pytest                                   # 40 tests
pytest --cov=app --cov-report=term-missing   # ~96% statement coverage on app/
```

Covers the edge cases the brief calls out: empty store, all-staff clip, zero
purchases, re-entry in the funnel, group entry, ingest idempotency, partial-success
ingest, and DB-down → structured 503. Each test file opens with the AI `# PROMPT:` /
`# CHANGES MADE:` block (Part D).

---

## Repository layout

```
store-intelligence/
├── pipeline/            # Part A — detection
│   ├── detect.py        # YOLOv8 + ByteTrack per camera
│   ├── reid.py          # Re-ID gallery: cross-camera dedup + re-entry
│   ├── staff.py         # black-uniform + back-room staff classifier (+ optional VLM)
│   ├── zones.py         # point-in-polygon zone resolver
│   ├── timestamp_ocr.py # reads the burned-in wall clock
│   ├── session.py       # state machine: detections -> events
│   ├── geometry.py      # pure geometry (tested)
│   └── run.py / run.sh  # orchestrator + one-command entry
├── app/                 # Part B — Intelligence API (FastAPI + SQLAlchemy)
│   ├── main.py          # endpoints + graceful-degradation handlers
│   ├── models.py        # Pydantic event schema + ORM
│   ├── ingestion.py     # idempotent, partial-success ingest
│   ├── analytics.py     # session aggregation + POS conversion correlation
│   ├── metrics.py funnel.py heatmap.py anomalies.py health.py
│   └── logging_setup.py # structured JSON logs + trace_id
├── dashboard/           # Part E — web (served at /dashboard) + rich terminal
├── scripts/             # simulate.py, seed.py, replay.py
├── tests/               # 39 tests, prompt blocks, ~96% app coverage
├── data/                # store_layout.json, pos_transactions.csv, event streams
├── docs/                # DESIGN.md, CHOICES.md
├── Dockerfile           # light API image
├── Dockerfile.pipeline  # heavy CV image
└── docker-compose.yml
```

## Configuration
All knobs are env-overridable (see `.env.example` / `app/config.py`): `DATABASE_URL`
(Postgres in compose, SQLite locally), `TODAY_ANCHOR`, conversion window, anomaly
thresholds, stale-feed window. `data/store_layout.json` defines cameras, roles,
zone polygons, the entry threshold and the staff signal — re-pointing to another
store is a config change, not a code change.
