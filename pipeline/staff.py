"""Staff vs customer classification.

Grounded in what the footage actually shows (see DESIGN.md / memory):
  1. Staff wear DARK/BLACK uniform tops  -> dominant-torso-colour heuristic.
  2. Staff are the only people in the BACKROOM camera -> hard staff signal.
  3. Staff loiter on the staff side of the billing counter -> weak signal.

Evidence accumulates per global visitor across frames; a single dark frame does
not brand a customer as staff. An optional Claude-vision (VLM) tie-breaker can be
enabled for the ambiguous middle band — the prompt is in `VLM_STAFF_PROMPT` and
its use is documented/evaluated in DESIGN.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field

HSVPixel = tuple[float, float, float]


def fraction_in_hsv_ranges(pixels: list[HSVPixel], ranges: list[dict]) -> float:
    """Pure: fraction of HSV pixels falling inside any of the uniform ranges.
    H in [0,179], S/V in [0,255] (OpenCV convention)."""
    if not pixels:
        return 0.0
    hit = 0
    for h, s, v in pixels:
        for r in ranges:
            (h0, h1), (s0, s1), (v0, v1) = r["h"], r["s"], r["v"]
            if h0 <= h <= h1 and s0 <= s <= s1 and v0 <= v <= v1:
                hit += 1
                break
    return hit / len(pixels)


def torso_uniform_score(frame_bgr, bbox_norm, staff_cfg) -> float:
    """Real-frame wrapper: crop the torso region and measure uniform-colour
    fraction. Imports cv2/numpy lazily so importing this module is cheap."""
    import cv2
    import numpy as np

    h, w = frame_bgr.shape[:2]
    x1, y1, x2, y2 = bbox_norm
    bw, bh = (x2 - x1), (y2 - y1)
    fx0, fy0, fx1, fy1 = staff_cfg["uniform"].get("torso_box_fraction", [0.2, 0.15, 0.8, 0.55])
    tx1 = int((x1 + fx0 * bw) * w); ty1 = int((y1 + fy0 * bh) * h)
    tx2 = int((x1 + fx1 * bw) * w); ty2 = int((y1 + fy1 * bh) * h)
    tx1, tx2 = max(0, min(tx1, w - 1)), max(1, min(tx2, w))
    ty1, ty2 = max(0, min(ty1, h - 1)), max(1, min(ty2, h))
    if tx2 <= tx1 or ty2 <= ty1:
        return 0.0
    crop = frame_bgr[ty1:ty2, tx1:tx2]
    if crop.size == 0:
        return 0.0
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV).reshape(-1, 3)
    # subsample for speed
    if len(hsv) > 600:
        idx = np.linspace(0, len(hsv) - 1, 600).astype(int)
        hsv = hsv[idx]
    pixels = [(int(p[0]), int(p[1]), int(p[2])) for p in hsv]
    return fraction_in_hsv_ranges(pixels, staff_cfg["uniform"]["hsv_ranges"])


@dataclass
class StaffEvidence:
    uniform_hits: int = 0
    uniform_samples: int = 0
    backroom_seen: bool = False
    billing_dwell_s: float = 0.0
    vlm_says_staff: bool | None = None
    _scores: list[float] = field(default_factory=list)

    def add_uniform(self, score: float, threshold: float = 0.55):
        self.uniform_samples += 1
        self._scores.append(score)
        if score >= threshold:
            self.uniform_hits += 1

    @property
    def uniform_ratio(self) -> float:
        return self.uniform_hits / self.uniform_samples if self.uniform_samples else 0.0

    def is_staff(self) -> bool:
        # Hard signal: anyone seen in the backroom is staff.
        if self.backroom_seen:
            return True
        # VLM verdict wins in the ambiguous band if it was consulted.
        if self.vlm_says_staff is not None and 0.3 <= self.uniform_ratio <= 0.7:
            return self.vlm_says_staff
        # Wears the uniform in a clear majority of frames.
        if self.uniform_samples >= 3 and self.uniform_ratio >= 0.6:
            return True
        # Wears uniform AND parks behind the counter for a long time.
        if self.uniform_ratio >= 0.4 and self.billing_dwell_s >= 180:
            return True
        return False

    def is_ambiguous(self) -> bool:
        return (not self.backroom_seen) and 0.3 <= self.uniform_ratio <= 0.7


# Prompt used for the optional VLM tie-breaker (documented in DESIGN.md).
VLM_STAFF_PROMPT = (
    "You are looking at a cropped CCTV image of one person inside a cosmetics "
    "retail store. Store staff wear a BLACK uniform top and often stand behind "
    "the billing counter or carry a lanyard. Customers wear varied colours and "
    "browse shelves. Answer with a single JSON object: "
    '{\"is_staff\": true|false, \"confidence\": 0.0-1.0, \"reason\": \"...\"}. '
    "Only say is_staff=true if you are reasonably sure."
)


def classify_with_vlm(image_path: str):  # pragma: no cover - network/optional
    """Optional Claude-vision tie-breaker. Returns (is_staff, confidence) or None.
    Requires ANTHROPIC_API_KEY and `pip install anthropic`. Off by default."""
    import base64
    import json
    import os
    if not os.getenv("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
    except ImportError:
        return None
    client = anthropic.Anthropic()
    with open(image_path, "rb") as fh:
        b64 = base64.standard_b64encode(fh.read()).decode()
    msg = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=150,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64",
             "media_type": "image/jpeg", "data": b64}},
            {"type": "text", "text": VLM_STAFF_PROMPT},
        ]}],
    )
    try:
        text = msg.content[0].text
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
        return bool(data["is_staff"]), float(data.get("confidence", 0.5))
    except Exception:
        return None
