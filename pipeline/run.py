#!/usr/bin/env python3
"""End-to-end detection pipeline: raw CCTV clips -> prescribed-schema events.

  clips ──> YOLOv8+ByteTrack (per cam) ──> Re-ID global id_token (cross-cam dedup
  + re-entry) ──> zone resolve + staff + demographics + timestamp ──>
  SessionManager ──> events.jsonl (+ identity map) / POST to the API.

Run a single store:
  python -m pipeline.run --store-code ST1008 --clips-dir "resources/Store 1"
Run both:
  python -m pipeline.run --store-code all

The pipeline reads camera roles, zones and the entry threshold entirely from the
store layout, so re-pointing it at a different store is a config change. Heavy CV
deps stay in Dockerfile.pipeline; this never runs in the API image.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline.config import load_config                  # noqa: E402
from pipeline.demographics import build_provider         # noqa: E402
from pipeline.emit import EventSink                       # noqa: E402
from pipeline.geometry import foot_point                  # noqa: E402
from pipeline.identity_bridge import IdentityBridge       # noqa: E402
from pipeline.reid import ReIDGallery, build_embedder     # noqa: E402
from pipeline.session import Detection, SessionManager    # noqa: E402
from pipeline.zones import ZoneResolver                   # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ANCHOR = datetime(2026, 4, 10, 20, 10, 0,
                          tzinfo=timezone(timedelta(hours=5.5))).astimezone(timezone.utc)


def collect_detections(cfg, clips_dir, *, demo_provider, max_frames=None,
                       only_cameras=None, embed_every=2, uniform_every=4,
                       demo_every=6, verbose=True):
    from pipeline.detect import PersonTracker
    from pipeline.reid import ColorHistogramEmbedder
    from pipeline.staff import torso_uniform_score
    from pipeline.timestamp_ocr import TimestampReader

    embedder = build_embedder()
    sim_threshold = 0.94 if isinstance(embedder, ColorHistogramEmbedder) else cfg.reid_similarity
    if verbose:
        print(f"  [reid] backend={type(embedder).__name__} cosine_threshold={sim_threshold}")
    gallery = ReIDGallery(similarity_threshold=sim_threshold, max_gap_s=cfg.reid_max_gap_s)
    detections: list[Detection] = []
    local_map: dict[tuple[str, int], str] = {}

    for cam in cfg.cameras:
        if only_cameras and cam.camera_id not in only_cameras:
            continue
        path = os.path.join(clips_dir, cam.source)
        if not os.path.exists(path):
            if verbose:
                print(f"  [skip] {cam.camera_id}: {path} not found", file=sys.stderr)
            continue
        if verbose:
            print(f"  [cam] {cam.camera_id} ({cam.role}) <- {cam.source}")
        resolver = ZoneResolver(cam)
        tsr = TimestampReader(cam, cam.fps, DEFAULT_ANCHOR)
        tracker = PersonTracker(cfg, path)
        n = 0
        for ft in tracker.stream(max_frames=max_frames):
            ts = tsr.time_for_frame(ft.frame, ft.frame_idx)
            for local_id, bbox, conf in ft.tracks:
                foot = foot_point(bbox)
                zone = resolver.resolve(foot)
                key = (cam.camera_id, local_id)
                emb = None
                if ft.frame_idx % embed_every == 0 or key not in local_map:
                    try:
                        emb = embedder(ft.frame, bbox)
                    except Exception:
                        emb = None
                if key not in local_map:
                    gid = gallery.upsert(None, emb or [0.0], ts.timestamp(), cam.camera_id)
                    local_map[key] = gid
                else:
                    gid = local_map[key]
                    if emb:
                        gallery.upsert(gid, emb, ts.timestamp(), cam.camera_id)
                if ft.frame_idx % demo_every == 0:
                    try:
                        demo_provider.observe(gid, ft.frame, bbox)
                    except Exception:
                        pass
                uscore = None
                if ft.frame_idx % uniform_every == 0 and cfg.staff:
                    try:
                        uscore = torso_uniform_score(ft.frame, bbox, cfg.staff)
                    except Exception:
                        uscore = None
                detections.append(Detection(
                    global_id=gid, track_id=local_id, camera_id=cam.camera_id,
                    role=cam.role, ts=ts, foot=foot, zone=zone, conf=conf,
                    uniform_score=uscore,
                    staff_only_cam=cam.staff_only or cam.role == "backroom"))
            n += 1
        if verbose:
            print(f"        processed {n} frames")
    detections.sort(key=lambda d: d.ts)
    return detections


def _normalize_threshold(t: dict | None) -> dict:
    """Accept either the line form ({line:[[x,y],[x,y]], inside_side}) OR the
    compact form ({axis:"x|y", value:v, inside_above|inside_left}) the layout uses,
    and return the line form the SessionManager expects."""
    if not t:
        return {}
    if t.get("line"):
        return t
    axis, v = t.get("axis", "y"), float(t.get("value", 0.5))
    if axis == "y":
        line = [[0.0, v], [1.0, v]]
        # image y grows downward; "inside_above" => store interior is smaller-y
        inside = (0.5, max(0.0, v - 0.2)) if t.get("inside_above", True) else (0.5, min(1.0, v + 0.2))
    else:
        line = [[v, 0.0], [v, 1.0]]
        inside = (max(0.0, v - 0.2), 0.5) if t.get("inside_left", True) else (min(1.0, v + 0.2), 0.5)
    return {"line": line, "inside_point": list(inside)}


def run_store(store_code, clips_dir, args):
    cfg = load_config(store_code=store_code)
    if args.stride:
        cfg.frame_stride = args.stride
    entries = cfg.entry_cameras()
    threshold = _normalize_threshold(entries[0].entry_threshold if entries else {})
    demo_provider = build_provider(use_model=args.demographics_model)

    print(f"[pipeline] store={cfg.store_id} model={cfg.model_name} "
          f"stride={cfg.frame_stride} clips={clips_dir}")
    detections = collect_detections(cfg, clips_dir, demo_provider=demo_provider,
                                    max_frames=args.max_frames, only_cameras=args.cameras)
    print(f"[pipeline] {len(detections)} detections across cameras")

    # identity bridge: (camera, track) -> id_token
    bridge = IdentityBridge(cfg.store_id)
    for d in detections:
        if d.role in ("zone", "floor", "billing"):
            bridge.record(d.camera_id, d.track_id, d.global_id, d.ts)

    sm = SessionManager(cfg.store_id, threshold, demo_provider=demo_provider,
                        low_conf=cfg.low_confidence_threshold,
                        reentry_min_gap_s=cfg.reentry_min_gap_s)
    events = sm.process(detections)
    events.extend(bridge.as_events())     # ship the identity map alongside events

    suffix = cfg.store_id
    out = args.out or os.path.join(HERE, "data", f"events_{suffix}.jsonl")
    sink = EventSink(out_path=out, api_url=args.api)
    sink.write(events)
    by_type: dict[str, int] = {}
    for e in events:
        by_type[e["event_type"]] = by_type.get(e["event_type"], 0) + 1
    visitors = {e["id_token"] for e in events
                if e["event_type"] in ("entry", "exit") and not e.get("is_staff")}
    print(f"[pipeline] emitted {len(events)} events for {len(visitors)} customers")
    print(f"[pipeline] by type: {by_type}")
    bridge.flush(os.path.join(HERE, "data", f"{suffix}_identity_map.jsonl"))
    if args.api:
        print(f"[pipeline] ingest result: {sink.post(events)}")
    sink.close()
    print(f"[pipeline] wrote {out}")


def main():
    ap = argparse.ArgumentParser(description="CCTV -> events detection pipeline")
    ap.add_argument("--store-code", default="ST1008",
                    help="ST1008 | ST2042 | all")
    ap.add_argument("--clips-dir", default=os.environ.get("CLIPS_DIR"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--api", default=os.environ.get("API_URL"))
    ap.add_argument("--max-frames", type=int, default=None)
    ap.add_argument("--stride", type=int, default=None)
    ap.add_argument("--cameras", nargs="*", default=None)
    ap.add_argument("--demographics-model", action="store_true",
                    help="Use the face age/gender model (else a labelled heuristic).")
    args = ap.parse_args()

    default_dirs = {"ST1008": "Store 1", "ST2042": "Store 2"}
    stores = ["ST1008", "ST2042"] if args.store_code == "all" else [args.store_code]
    for sc in stores:
        clips = args.clips_dir or os.path.join(HERE, "..", "resources", default_dirs.get(sc, ""))
        run_store(sc, clips, args)


if __name__ == "__main__":
    main()
