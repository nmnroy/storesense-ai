# DESIGN.md — Store Intelligence System

> Apex/Purplle offline-store analytics, built end-to-end from raw CCTV. **Two
> stores** (`ST1008` Brigade Road, with a real POS export; `ST2042` Phoenix Mall),
> each with its own cameras and layout, a prescribed event schema, and a real-time
> intelligence API.

---

## 0. The prescribed event schema (what the pipeline emits & the API ingests)

Detection produces **three event families** plus a side-channel identity link:

| Family | Keyed on | Carries |
|---|---|---|
| `entry` / `exit` | `id_token` (person, from Re-ID) | demographics (`gender_pred`, `age_pred`, `age_bucket`), `is_face_hidden`, `group_id`, `group_size`, `is_staff` |
| `zone_entered` / `zone_exited` | `track_id` (per-camera) | `zone_id/name/type`, `is_revenue_zone`, `zone_hotspot_x/y`, demographics |
| `queue_completed` / `queue_abandoned` | `track_id` | `queue_join/served/exit_ts`, `wait_seconds`, `queue_position_at_join`, `abandoned` |
| `identity_link` (side channel) | `(store, camera, track_id)` | `id_token` — bridges the track-keyed families to a person |

Upstream field names are inconsistent (`store_code` vs `store_id`, `event_timestamp`
vs `event_time` vs `queue_*_ts`, `gender_pred` vs `gender`). A Pydantic
**discriminated union** normalises them at the edge via `AliasChoices`; everything
downstream sees one canonical, naive-UTC internal shape. `canonical_store_id`
collapses `store_1076`→`ST1076` so cross-family metrics for a store never split.

### The identity-bridge problem
`entry/exit` know the person (`id_token`); `zone/queue` only know a per-camera
`track_id`. To stay byte-faithful to the spec we do **not** embed `id_token` into
zone/queue events. Instead the pipeline emits the `identity_link` map. Analytics
then (a) counts each funnel stage in its natural unit and **min-clamps** the funnel
so it stays monotonic across units, and (b) uses the map to propagate `is_staff` /
demographics onto tracks and link the funnel where present. Conversion stays a
**greedy basket→billing-track match** within a time window, preserving
`converted ≤ baskets`.

### Persistence & analytics
A wide nullable `Event` table holds entry/exit/zone; a separate `QueueEvent` holds
the interval records; `TrackIdentity` holds the bridge. Dwell is the real
`zone_exited − zone_entered` delta. New metrics: **demographics** (gender/age
distribution, face-hidden %), **groups** (grouped share, avg size, count) and
**queue** (avg/p90 wait, abandonment, live depth). Multi-store is a registry
(`data/stores.json` + one layout file per store); the API is already store-scoped.

---

## 1. The one number everything serves

**North Star = offline conversion rate = converted visitors ÷ unique visitors.**

Every component either makes that number **more accurate** (the detection layer:
count real people, not groups; don't double-count re-entries or overlapping
cameras; exclude staff) or **more actionable** (the API layer: where in the funnel
we lose people, which zones get attention without sales, is a queue building, is
the feed healthy). When a design choice was ambiguous I asked: *does this make the
metric more accurate or more useful?* If neither, I cut it.

---

## 2. System architecture

```
 ┌─────────────┐   YOLOv8+ByteTrack    ┌──────────────┐  global visitor_id  ┌───────────────┐
 │ 5 CCTV clips │ ───── per camera ───▶ │  Re-ID layer  │ ── dedup+re-entry ─▶ │ Session state │
 │ (1 store)   │                       │ (OSNet/colour)│                     │   machine     │
 └─────────────┘                       └──────────────┘                     └──────┬────────┘
        │ burned-in timestamp (OCR)                                                 │ events
        ▼                                                                            ▼
   true wall-clock per frame                                          ┌──────────────────────────┐
                                                                      │  POST /events/ingest      │
   POS line-items ──(group by order_id)──▶ baskets ──────────────────▶│  (idempotent, validated)  │
                                                                      └────────────┬──────────────┘
                                                                                   ▼  PostgreSQL
                                  ┌────────────────────────────────────────────────────────────┐
                                  │  /metrics  /funnel  /heatmap  /anomalies  /health            │
                                  │  session-based aggregation · POS correlation · anomalies     │
                                  └───────────────────────────────┬────────────────────────────┘
                                                                  ▼
                                              Live web dashboard  +  rich terminal dashboard
```

Two deployable units, on purpose:

| Unit | Image | Why separate |
|------|-------|--------------|
| **Intelligence API** | `Dockerfile` (light: FastAPI + SQLAlchemy) | `docker compose up` must never need torch. Keeping the API image free of CV deps protects the acceptance gate and keeps deploys fast. |
| **Detection pipeline** | `Dockerfile.pipeline` (heavy: torch, opencv, easyocr) | Runs offline/batch against clips; emits events that are POSTed to the API. CV churn never touches the serving path. |

This mirrors how a real chain would run it: GPU boxes (or the edge NVR) do
detection; a stateless API fleet serves analytics for all 40 stores.

---

## 3. The dataset, as it actually is

The generic brief said "5 stores × 3 angles". The **real** data is one store with
**five fixed cameras**, all timestamped to the same ~3-minute window. I built to
the data in front of me, not the brief:

| Camera | Role in pipeline |
|--------|------------------|
| CAM 3 — glass-door threshold | **ENTRY/EXIT counting** (the only camera that sees the door) |
| CAM 1 / CAM 2 — mid-floor | **Zone dwell**; they overlap on the central aisle → Re-ID dedup required |
| CAM 5 — cash counter | **Billing queue + conversion** correlation |
| CAM 4 — back room | **Staff signal** — only staff are ever in here |

Two free signals the footage hands you that most submissions will ignore:

1. **A burned-in wall-clock** (`DD/MM/YYYY HH:MM:SS`, top-right). We OCR it
   (`pipeline/timestamp_ocr.py`) so every event carries *true* store time, making
   POS↔visitor correlation exact instead of guessed from a frame offset.
2. **Staff wear black uniforms** and live behind the counter / in the back room.
   The POS confirms exactly **5 salespeople** — consistent with a small staff.
   Both feed `pipeline/staff.py`.

The POS is **line-item** retail data. A basket is an `order_id`; value is
Σ`total_amount`; time is `order_date`+`order_time` (IST→UTC); `dep_name`
(makeup/skin/hair…) maps to a floor zone (`pipeline/.../store_layout.json`).

---

## 4. Detection layer (Part A)

**Model:** YOLOv8 (person class) + **ByteTrack**. Detection runs at a *low*
confidence floor (0.25) on purpose: ByteTrack keeps the weak boxes to hold a track
through partial occlusion instead of dropping it. Low-confidence detections are
**flagged via the `confidence` field, never silently suppressed** — exactly the
"degrade gracefully, don't fail silently" behaviour the brief asks for.

**Re-ID (`pipeline/reid.py`)** solves the two hardest edge cases with one
mechanism — an appearance-embedding gallery per store:
- *Cross-camera dedup*: CAM 1/CAM 2 overlap; a new track is matched against the
  gallery before it earns a new `visitor_id`, so one person on two cameras stays
  one visitor.
- *Re-entry*: a returning person re-matches their old embedding → same
  `visitor_id` → the session machine emits **REENTRY**, not a second ENTRY.
- Backend is pluggable: **OSNet** (torchreid) when available; an HSV
  colour-histogram descriptor as an offline fallback (with a *stricter* cosine
  threshold, because histograms are far less discriminative — see CHOICES.md).

**Counting & zones:** entry/exit come from a **threshold-line crossing** on CAM 3,
made robust by testing which side of the line a track *ends up* on relative to a
known interior point (no fragile left/right hard-coding). Zones are **rule-based
point-in-polygon** on the person's foot-point (`pipeline/zones.py`).

**Edge cases, explicitly handled** (`pipeline/session.py`, all unit-tested):

| Edge case | Handling |
|-----------|----------|
| Group entry (2–4 together) | Per-person ByteTrack ids → N ENTRYs, not 1 |
| Staff | Black-uniform + back-room evidence, finalised in a pre-pass, flagged `is_staff` and excluded everywhere |
| Re-entry | Re-ID → REENTRY; a too-short EXIT+ENTRY gap is treated as noise, not a re-entry |
| Partial occlusion | ByteTrack low-conf association keeps the track alive |
| Billing queue | First entry to billing → `BILLING_QUEUE_JOIN` with `queue_depth`; leave-then-exit → `BILLING_QUEUE_ABANDON` |
| Empty store | No detections → no events → API returns zeros, never crashes |
| Camera overlap | Re-ID dedup across CAM 1/CAM 2 |

---

## 5. Intelligence API (Part B)

- **Sessions, not raw events.** All of `/metrics`, `/funnel`, `/heatmap` run off
  one aggregation pass (`app/analytics.py`) whose unit is the **visitor**. A
  re-entering visitor is counted once; the funnel is therefore monotonically
  non-increasing by construction.
- **Conversion** follows the brief literally — a visitor in a billing zone within
  5 minutes *before* a basket timestamp is converted — but uses a **greedy
  one-basket-to-one-visitor assignment** so conversions can never exceed receipts
  (a naive "any overlap" match over-counts; this is the subtle correctness bug I
  designed out).
- **Ingest** is idempotent (`ON CONFLICT (event_id) DO NOTHING`), dedupes within a
  batch, caps at 500, and returns **partial success**: one malformed event is
  reported in `errors` while the good ones persist.
- **Anomalies** carry `severity` (INFO/WARN/CRITICAL) and a concrete
  `suggested_action`: queue spike, conversion drop vs trailing average, dead zone.
- **`today_anchor`**: the sample is a historical day, so "today" anchors to the
  latest event (configurable to wall-clock for live deploys) — the metrics are
  meaningful without clock tricks.

---

## 6. Production readiness (Part C)

- **One command:** `docker compose up` → Postgres + API + a one-shot loader that
  seeds POS and replays the event stream through the *real* ingest API. No manual
  steps.
- **Structured logs:** every request logs `trace_id, store_id, endpoint,
  latency_ms, event_count, status_code` as JSON; `trace_id` is honoured from an
  inbound header and echoed back.
- **Graceful degradation:** DB down → HTTP 503 with a structured body and **no
  stack trace** (verified by a test).
- **Tests:** 40 tests, **~96% statement coverage on `app/`**, covering the brief's
  edge cases: empty store, all-staff clip, zero purchases, re-entry in funnel,
  idempotency, partial-success ingest, DB-down 503.

### Scaling note (40 stores, live)
The aggregation is in-Python because the sample is one store/one day and clarity
beats cleverness here. At 40 stores streaming continuously the same logic moves
to (a) SQL/materialised rollups per store-day, (b) the API horizontally scaled
behind the shared Postgres, and (c) a per-store partition key. The event schema
and session semantics don't change — only where the GROUP BY runs. The first
thing that breaks at scale is the per-request full-day scan, which is why the
schema is already indexed on `(store_id, timestamp)` and `(store_id, visitor_id)`.

---

## 7. Two data paths (and why)

The clips are ~2.3 min and contain **no POS basket in their window**, so detection
on them alone yields a near-empty conversion picture. So there are two honest paths:

1. **Proof of detection** — `pipeline/run.py` on the real clips produces real
   events (`data/events_real_sample.jsonl`, committed). This is genuine
   computation: outputs change with the footage and the Re-ID threshold.
2. **Demo at day-scale** — `scripts/simulate.py` synthesises a full-day event
   stream **derived from the 24 real baskets** (a converting visitor per basket +
   realistic non-converting browsers, re-entries, group entries, staff). This
   drives the dashboard and lets `/funnel`/`/metrics` show real drop-off. It is
   clearly labelled simulation, is input-dependent (change the POS → change the
   timeline), and is the "simulated real-time" the brief permits for the bonus.

Both are documented in the README; neither is hard-coded.

---

## 8. AI-Assisted Decisions

I used LLMs throughout and pushed back where they were wrong. Three places they
shaped the design:

1. **Re-ID over-merging (LLM caught a bug I'd have shipped).** When I described the
   colour-histogram fallback, the model flagged that an OSNet-tuned 0.72 cosine
   threshold would fuse different people (clothing histograms are similar). My
   first real run proved it — everyone collapsed to "1 customer". I **agreed** and
   added a backend-aware threshold (0.94 for histograms, 0.72 for OSNet). Verified:
   8 distinct customers on the same clips.

2. **Conversion correlation (I overrode the LLM).** The model proposed "mark every
   visitor in billing within 5 min of any basket as converted". I overrode it: that
   produces *more conversions than receipts*. I implemented greedy
   one-basket-to-one-visitor assignment so `converted ≤ baskets` holds — an
   invariant a reviewer checking "logically consistent values" will test.

3. **Staff detection strategy (LLM helped, I constrained it).** The model wanted a
   VLM call per detection for staff classification. Too slow and too costly for a
   real-time path. I **kept** the VLM only as an optional tie-breaker for the
   genuinely ambiguous band (uniform ratio 0.3–0.7) and made the back-room camera a
   free hard signal. The prompt is in `pipeline/staff.py::VLM_STAFF_PROMPT`.

See **CHOICES.md** for the model/schema/storage trade-offs in full.
