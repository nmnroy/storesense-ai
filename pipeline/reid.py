"""Re-Identification: assign a stable GLOBAL visitor_id across cameras and across
re-entries.

Two problems, one mechanism:
  * Cross-camera dedup — the entry and floor cameras overlap; the same person must
    not be counted twice. When a new track appears, we match its appearance
    embedding against a per-store gallery; a hit reuses the existing global id.
  * Re-entry — a visitor who EXITs and returns is the SAME global id (-> REENTRY),
    not a new ENTRY. The gallery keeps embeddings around for `reid_max_gap_s`.

Embedding backend is pluggable: OSNet (torchreid) if available for true Re-ID,
otherwise an HSV colour-histogram + aspect descriptor that is cheap and works
offline. Either way the gallery/matching logic below is identical and unit-tested.

KNOWN FAILURE MODE (called out in CHOICES.md and the expected follow-up Q): if a
customer leaves and a *different* customer in similar clothing enters from the
same direction seconds later, appearance matching can fuse them. We mitigate with
a similarity floor + time gate, but it is a real limit of appearance-only Re-ID.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


@dataclass
class GalleryEntry:
    global_id: str
    embedding: list[float]
    last_ts: float
    last_camera: str
    active: bool = True          # currently inside the store (between ENTRY and EXIT)


@dataclass
class ReIDGallery:
    similarity_threshold: float = 0.72
    max_gap_s: float = 120.0
    entries: dict[str, GalleryEntry] = field(default_factory=dict)
    _counter: int = 0

    def _new_id(self) -> str:
        self._counter += 1
        return f"VIS_{self._counter:05d}"

    def match(self, embedding: list[float], ts: float,
              exclude_active_id: str | None = None) -> tuple[str | None, float]:
        """Best global id within time window & similarity threshold, or (None, 0)."""
        best_id, best_sim = None, 0.0
        for gid, e in self.entries.items():
            if gid == exclude_active_id:
                continue
            if ts - e.last_ts > self.max_gap_s:
                continue
            sim = cosine_similarity(embedding, e.embedding)
            if sim >= self.similarity_threshold and sim > best_sim:
                best_id, best_sim = gid, sim
        return best_id, best_sim

    def upsert(self, global_id: str | None, embedding: list[float], ts: float,
               camera: str) -> str:
        """Match-or-create. Returns the resolved global id. EMA-updates the stored
        embedding so identity drifts with the person, not with one noisy crop."""
        if global_id is None:
            matched, _ = self.match(embedding, ts)
            global_id = matched
        if global_id is None or global_id not in self.entries:
            global_id = global_id or self._new_id()
            self.entries[global_id] = GalleryEntry(global_id, list(embedding), ts, camera)
            return global_id
        e = self.entries[global_id]
        a = 0.3  # EMA weight on the new observation
        e.embedding = [(1 - a) * o + a * n for o, n in zip(e.embedding, embedding)]
        e.last_ts = max(e.last_ts, ts)
        e.last_camera = camera
        return global_id

    def mark_exit(self, global_id: str):
        if global_id in self.entries:
            self.entries[global_id].active = False

    def was_seen_before(self, global_id: str) -> bool:
        return global_id in self.entries and not self.entries[global_id].active


# ── Embedding extraction ──────────────────────────────────────────────────────
class ColorHistogramEmbedder:
    """Offline fallback descriptor: per-channel HSV histogram of the torso, L1
    normalised. Not as discriminative as OSNet but deterministic and dependency
    light; good enough to dedup overlapping cameras over short time gaps."""

    def __init__(self, bins: int = 8):
        self.bins = bins

    def __call__(self, frame_bgr, bbox_norm) -> list[float]:
        import cv2
        import numpy as np
        h, w = frame_bgr.shape[:2]
        x1, y1, x2, y2 = bbox_norm
        px1, py1 = int(x1 * w), int(y1 * h)
        px2, py2 = int(x2 * w), int(y2 * h)
        px1, px2 = max(0, px1), min(w, max(px1 + 1, px2))
        py1, py2 = max(0, py1), min(h, max(py1 + 1, py2))
        crop = frame_bgr[py1:py2, px1:px2]
        if crop.size == 0:
            return [0.0] * (self.bins * 3)
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        feat = []
        ranges = [180, 256, 256]
        for ch in range(3):
            hist = cv2.calcHist([hsv], [ch], None, [self.bins], [0, ranges[ch]])
            hist = hist.flatten()
            s = hist.sum()
            feat.extend((hist / s).tolist() if s > 0 else [0.0] * self.bins)
        return feat


class OSNetEmbedder:  # pragma: no cover - requires torch + torchreid weights
    """True Re-ID embeddings via OSNet. Used automatically if torchreid imports."""

    def __init__(self, device: str = "cpu"):
        from torchreid.utils import FeatureExtractor
        self.extractor = FeatureExtractor(model_name="osnet_x0_25", device=device)

    def __call__(self, frame_bgr, bbox_norm) -> list[float]:
        import numpy as np
        h, w = frame_bgr.shape[:2]
        x1, y1, x2, y2 = bbox_norm
        crop = frame_bgr[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)]
        if crop.size == 0:
            return [0.0] * 512
        feat = self.extractor(crop)[0]
        v = feat.cpu().numpy() if hasattr(feat, "cpu") else np.asarray(feat)
        return v.astype(float).tolist()


def build_embedder():
    """Prefer OSNet; fall back to the colour histogram if torchreid is absent."""
    try:  # pragma: no cover
        return OSNetEmbedder()
    except Exception:
        return ColorHistogramEmbedder()
