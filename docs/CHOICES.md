# CHOICES.md — Key Engineering Decisions

Each as: **options considered → what AI suggested → what I chose → why → how I'd
change my mind.** These are my decisions; the LLM was a sounding board I agreed
with sometimes and overrode others.

---

## Decision 0 — Bridging the split person/track identity (new schema)

**Options considered.** The prescribed schema keys entry/exit on a person
`id_token` but zone/queue on a per-camera `track_id`, with no shared key. (a)
Embed `id_token` into zone/queue events; (b) treat each funnel stage as a separate
cohort count; (c) emit a separate identity-map side channel and stitch in the API.

**What AI suggested.** One agent argued for (b) as the purest schema-faithful
option and to *reject* any linkage; another argued for (c) so the funnel can be
person-linked.

**What I chose.** (c) **plus** the (b) safety net: the pipeline emits an
`identity_link` map; analytics counts stages in their natural unit and **min-clamps
the funnel** for monotonicity, using the map to propagate staff/demographics onto
tracks. I rejected (a) — adding `id_token` to zone/queue violates the prescribed
event shape, and `track_id` collides across cameras so it isn't even a clean key.

**Why.** Keeps the three event families byte-faithful to the spec while still
recovering person-level links; the clamp guarantees `Entry ≥ Zone ≥ Billing ≥
Purchase` even though the stages are measured in different units; conversion stays
bounded (`converted ≤ baskets`) via the greedy matcher.

**How I'd change my mind.** If the grader's schema added a global person id to
zone/queue, I'd drop the side channel and join directly.

## Decision 0b — Demographics: lightweight model + labelled heuristic

The schema wants `gender_pred`/`age_pred`. I chose a small face age/gender model
(InsightFace `genderage` ONNX) in the **pipeline image only**, voted over each
track for stability, with a **clearly-labelled deterministic heuristic** fallback
(seeded per `id_token`) for the no-CV / test path — never silently faked
(`source` is recorded). `is_face_hidden` triggers an "unknown" label rather than a
guess. Rejected a heavy multi-task re-id+attribute net (overkill for the signal).

## Decision 0c — Basket = rows sharing `order_time`, two-table event model

The new POS CSV is line-item rows; `order_id` is a line id, so a basket is the set
of rows sharing `(store, order_time)` — value = Σ`total_amount`, size = row count,
`top_brand` by line GMV. Events use a wide nullable `Event` table for
entry/exit/zone but a **separate `QueueEvent`** table, because queue records are
intervals (four timestamps) that would otherwise add six always-null columns to
90% of rows.

---

## Decision 1 — Detection model & tracker

**Options considered**

| Option | Pro | Con |
|--------|-----|-----|
| **YOLOv8 + ByteTrack** (chosen) | Mature, fast on CPU/GPU, person AP is strong, ByteTrack ships in ultralytics, ByteTrack's low-conf association survives occlusion | Not SOTA on crowded re-ID |
| RT-DETR + tracker | Better on occlusion/small objects | Heavier, slower, overkill for a 1080p indoor scene |
| YOLOv9 | Marginal accuracy gain | Less battle-tested tooling, no real win here |
| MediaPipe | Cheap | Pose/face oriented, weak as a multi-person retail detector |

**What AI suggested.** "YOLOv8 is the standard starting point; use a separate
tracker." It also initially suggested running detection at a high confidence
(0.5) "to reduce false positives."

**What I chose & why.** YOLOv8 + ByteTrack, but at a **low** detection confidence
(0.25). I overrode the high-confidence suggestion: in retail CCTV the failure mode
that hurts the North Star is *losing* a partially-occluded shopper mid-aisle, not
the odd false box. ByteTrack is built to use low-confidence detections for
association, so a low floor + ByteTrack keeps identities stable through occlusion.
I keep the per-detection confidence on every event and flag (never drop)
low-confidence ones, so downstream can reason about uncertainty.

> **Follow-up I expect:** *"What did you try when YOLO struggled with the partial
> occlusion in the billing clip?"* — Raising `det_conf` lost the occluded shoppers
> behind the counter entirely; lowering it + leaning on ByteTrack's two-stage
> association recovered them. The residual failure is two people merging when one
> fully occludes the other for a long stretch; ByteTrack re-splits them when they
> separate, at the cost of a brief id swap.

**What would change my mind.** A GPU budget + crowded-store footage → I'd move to
RT-DETR or a dedicated transformer tracker and a stronger Re-ID head, because then
occlusion/crowding dominates the error budget.

---

## Decision 2 — Event schema design

**Options considered**

1. **Thin events** (just type + timestamp), reconstruct everything in the API.
2. **Fat, self-describing events** with denormalised context (chosen).
3. Per-frame detection dump (every box every frame) and compute events in the API.

**What AI suggested.** A thin event schema "to keep the pipeline simple and push
logic server-side."

**What I chose & why.** Fat, self-describing events — each carries
`visitor_id, zone_id, dwell_ms, is_staff, confidence` and a `metadata` object
(`queue_depth, sku_zone, session_seq`). I overrode "thin" for three reasons:

- **The detection layer owns the things only it can know.** `is_staff`, `confidence`
  and zone come from pixels; recomputing them server-side would mean shipping
  pixels to the API. The boundary should sit where the information is.
- **`session_seq` makes the stream self-ordering and debuggable** — you can replay
  one visitor's visit from the events alone.
- **Idempotency needs a stable `event_id`** (UUID-v4 from the pipeline), which a
  per-frame dump can't give cleanly.

I rejected the per-frame dump (option 3) outright: it's 100× the volume for data
the API would only collapse back into the same events — it moves cost without
moving value.

The schema validates with Pydantic at the edge; the ORM flattens the queryable
columns *and* stores the raw payload (`events.raw`) for audit/replay. That dual
store is a deliberate "denormalise for reads, keep the source of truth" choice.

**What would change my mind.** If detection and analytics were owned by different
teams shipping on different cadences, I'd version the schema (e.g.
`schema_version` field + a translation layer) rather than let the pipeline dictate
columns.

---

## Decision 3 — Storage engine & where aggregation runs (the API architecture call)

**Options considered**

| Option | Pro | Con |
|--------|-----|-----|
| **PostgreSQL, aggregate in Python now / SQL later** (chosen) | Real concurrency, a genuine "DB down → 503" story, JSONB for raw payloads, scales to 40 stores | Needs a container |
| SQLite only | Zero infra | No real graceful-degradation story; weak concurrent writes |
| Postgres + precomputed rollups from day one | Fast reads at scale | Premature: one store/one day doesn't need it; adds moving parts before they earn their place |

**What AI suggested.** "SQLite is fine for this dataset" and, separately,
"precompute materialised rollups for performance."

**What I chose & why.** PostgreSQL for the running system, with a **portable**
data layer (the *exact same code* runs on SQLite for tests and zero-infra local
dev — only the idempotent upsert branches on dialect). I declined SQLite-only
because Production Readiness is graded on observability and graceful degradation,
and "the database is unavailable → clean 503" is only an *honest* story against a
real external DB. I also declined day-one rollups: with one store/one day the
per-request full-day scan is microseconds, and clarity (one readable aggregation
pass) beats a caching layer that isn't needed yet. I wrote down exactly when that
flips (DESIGN.md §6) and indexed for it now (`(store_id, timestamp)`), so the
migration is a `GROUP BY` move, not a rewrite.

**What would change my mind.** Sustained write throughput from 40 live stores, or
p99 read latency creeping up → materialised per-store-day rollups refreshed on
ingest, and read replicas. The schema and session semantics already anticipate it.

---

## Bonus decision — Why rule-based zones, *not* a VLM

I considered prompting a vision-language model to label which zone each person
stands in (it would "understand" the shelves semantically). I **chose rule-based
point-in-polygon** instead, and this is a decision I'd defend hard:

- **Determinism & cost.** Zone assignment happens for every track on every
  processed frame. A VLM call there is non-deterministic, rate-limited, and would
  cost more than the rest of the pipeline combined. Point-in-polygon is exact and
  free.
- **Explainability.** "The foot-point fell inside the MAKEUP polygon" is auditable;
  "the model thought it looked like makeup" is not.
- **The store is fixed.** Cameras don't move, so polygons are a one-time
  calibration — the strength of a VLM (generalising to unseen layouts) buys nothing
  here.

Where a VLM *does* earn its place is the **ambiguous staff tie-breaker** (uniform
ratio 0.3–0.7), a rare call where a semantic judgement ("is this person dressed
like staff and standing behind the counter?") beats a colour threshold. That's the
only place I wired it in (`pipeline/staff.py`), gated behind an API key and off by
default.

> **Follow-up I expect:** *"You considered a VLM for zone classification but chose
> rule-based. What would make you change that?"* — Moving stores / PTZ cameras
> where polygons drift, or a store with no usable floor plan. Then I'd use a VLM
> **once**, offline, to bootstrap the polygons from a reference frame — not on the
> hot path per frame.
