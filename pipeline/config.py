"""Pipeline configuration — reads store_layout.json and exposes per-camera setup
plus all detection/tracking/Re-ID thresholds in one place."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")
DEFAULT_LAYOUT = os.path.join(DATA, "store_1_layout.json")
REGISTRY = os.path.join(DATA, "stores.json")


@dataclass
class CameraConfig:
    camera_id: str
    source: str
    fps: float
    role: str
    zones: list[dict]
    width: int = 1920
    height: int = 1080
    entry_threshold: dict | None = None
    timestamp_overlay: dict | None = None
    staff_only: bool = False
    overlaps_with: list[str] = field(default_factory=list)


@dataclass
class PipelineConfig:
    store_id: str
    store_name: str
    timezone: str
    cameras: list[CameraConfig]
    staff: dict
    dep_name_to_zone: dict

    # ── detection / tracking ──────────────────────────────────────────────
    model_name: str = os.getenv("YOLO_MODEL", "yolov8m.pt")
    person_class_id: int = 0          # COCO 'person'
    det_conf: float = float(os.getenv("DET_CONF", "0.25"))   # low -> ByteTrack keeps weak boxes
    tracker_cfg: str = os.getenv("TRACKER", "bytetrack.yaml")
    frame_stride: int = int(os.getenv("FRAME_STRIDE", "3"))  # process every Nth frame
    low_confidence_threshold: float = 0.45

    # ── Re-ID (cross-camera dedup + re-entry) ─────────────────────────────
    reid_similarity: float = float(os.getenv("REID_SIM", "0.72"))  # cosine
    reid_max_gap_s: float = float(os.getenv("REID_MAX_GAP_S", "120"))
    reentry_min_gap_s: float = 20.0   # below this an EXIT+ENTRY is noise, not a real re-entry

    # ── zones / dwell ──────────────────────────────────────────────────────
    dwell_emit_interval_s: int = 30
    zone_min_frames: int = 3          # debounce flicker before a ZONE_ENTER

    brand_to_zone: dict = field(default_factory=dict)
    layout_path: str = DEFAULT_LAYOUT

    def camera(self, camera_id: str) -> CameraConfig:
        return next(c for c in self.cameras if c.camera_id == camera_id)

    def entry_cameras(self) -> list[CameraConfig]:
        # new role vocab "entry"; accept legacy "entrance" too
        return [c for c in self.cameras if c.role in ("entry", "entrance")]


def _layout_for_store(store_code: str) -> str:
    """Resolve a layout file path from data/stores.json by store id."""
    with open(REGISTRY) as fh:
        reg = json.load(fh)
    want = store_code.strip().upper()
    for s in reg.get("stores", []):
        if str(s.get("store_id", "")).upper() == want:
            layout = s["layout"]
            return layout if os.path.isabs(layout) else os.path.join(DATA, layout)
    raise KeyError(f"store {store_code} not in registry {REGISTRY}")


def load_config(layout_path: str | None = None, *, store_code: str | None = None) -> PipelineConfig:
    if store_code:
        path = _layout_for_store(store_code)
    else:
        path = layout_path or DEFAULT_LAYOUT
    with open(path) as fh:
        raw = json.load(fh)
    cams = [
        CameraConfig(
            camera_id=c["camera_id"], source=c["source"], fps=c.get("fps", 25.0),
            role=c.get("role", "zone"), zones=c.get("zones", []),
            width=c.get("width", 1920), height=c.get("height", 1080),
            entry_threshold=c.get("entry_threshold"),
            timestamp_overlay=c.get("timestamp_overlay"),
            staff_only=c.get("staff_only", False),
            overlaps_with=c.get("overlaps_with", []),
        )
        for c in raw.get("cameras", [])
    ]
    return PipelineConfig(
        store_id=raw.get("store_id", "ST1008"),
        store_name=raw.get("store_name", "Store"),
        timezone=raw.get("timezone", "Asia/Kolkata"),
        cameras=cams,
        staff=raw.get("staff", {}),
        dep_name_to_zone=raw.get("dep_name_to_zone", {}),
        brand_to_zone=raw.get("brand_to_zone", {}),
        layout_path=path,
    )
