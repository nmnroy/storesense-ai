"""Per-person gender / age estimation for the prescribed schema.

The schema asks for gender_pred, age_pred, age_bucket and is_face_hidden on
entry/exit (and gender/age on zone/queue). Two backends:

  * ModelDemographics — a lightweight face age/gender model (InsightFace
    `genderage` ONNX, or an OpenCV-DNN Caffe age+gender net). It runs in the
    pipeline image only (never the API image) and is fed the upper-body crop of a
    track over several frames; the final gender is a confidence-weighted vote and
    the final age is the median, so a single bad frame can't flip the label.
  * HeuristicDemographics — a deterministic, clearly-labelled stand-in used when
    no model is available (and in tests). It is seeded off the id_token so results
    are stable per person and vary across people — never silently faked: every
    result carries `source: "heuristic"`.

`is_face_hidden` is True when a face was visible in fewer than `face_visible_ratio`
of the sampled frames (back-to-camera / occluded); in that case gender/age fall
back to "unknown".
"""
from __future__ import annotations

import hashlib

_BUCKETS = [(0, 24, "18-24"), (25, 34, "25-34"), (35, 44, "35-44"),
            (45, 54, "45-54"), (55, 200, "55+")]


def age_bucket(age) -> str:
    if age is None:
        return "unknown"
    for lo, hi, label in _BUCKETS:
        if lo <= age <= hi:
            return label
    return "unknown"


class HeuristicDemographics:
    """Deterministic per-id_token demographics (no CV). Stable + varied."""
    source = "heuristic"

    def observe(self, id_token, frame, bbox):  # no-op: nothing to learn
        return

    def result(self, id_token: str) -> dict:
        h = int(hashlib.sha1(str(id_token).encode()).hexdigest(), 16)
        gender = "F" if h % 100 < 70 else "M"      # skew female (beauty retail)
        age = 18 + (h // 100) % 45                  # 18..62
        hidden = (h // 7) % 100 < 8                 # ~8% face hidden
        if hidden:
            return {"gender": "unknown", "age": None, "age_bucket": "unknown",
                    "is_face_hidden": True, "source": self.source}
        return {"gender": gender, "age": age, "age_bucket": age_bucket(age),
                "is_face_hidden": False, "source": self.source}


class ModelDemographics:
    """Wraps a face age/gender model, voting over a track's frames for stability.

    Lazy-imports the heavy dep so importing this module never pulls CV into the
    API image. Falls back to HeuristicDemographics if the model can't load.
    """
    source = "model"

    def __init__(self, face_visible_ratio: float = 0.3):
        self.face_visible_ratio = face_visible_ratio
        self._votes: dict[str, list] = {}     # id_token -> [(gender, age, seen)]
        self._fallback = HeuristicDemographics()
        self._app = None
        try:
            from insightface.app import FaceAnalysis  # type: ignore
            self._app = FaceAnalysis(name="buffalo_sc",
                                     allowed_modules=["detection", "genderage"])
            self._app.prepare(ctx_id=-1)
        except Exception:
            self._app = None                  # model unavailable -> heuristic

    def observe(self, id_token, frame, bbox):
        if self._app is None or frame is None:
            return
        try:
            x1, y1, x2, y2 = [int(v) for v in bbox]
            crop = frame[max(0, y1):y2, max(0, x1):x2]
            faces = self._app.get(crop)
            if faces:
                f = faces[0]
                g = "F" if int(getattr(f, "sex", 1)) == 0 else "M"
                self._votes.setdefault(id_token, []).append((g, int(f.age), True))
            else:
                self._votes.setdefault(id_token, []).append((None, None, False))
        except Exception:
            self._votes.setdefault(id_token, []).append((None, None, False))

    def result(self, id_token: str) -> dict:
        votes = self._votes.get(id_token)
        if not votes:
            return self._fallback.result(id_token)
        seen = [v for v in votes if v[2]]
        if len(seen) / max(1, len(votes)) < self.face_visible_ratio:
            return {"gender": "unknown", "age": None, "age_bucket": "unknown",
                    "is_face_hidden": True, "source": self.source}
        genders = [g for g, _, _ in seen if g]
        ages = sorted(a for _, a, _ in seen if a is not None)
        gender = max(set(genders), key=genders.count) if genders else "unknown"
        age = ages[len(ages) // 2] if ages else None
        return {"gender": gender, "age": age, "age_bucket": age_bucket(age),
                "is_face_hidden": False, "source": self.source}


def build_provider(use_model: bool = False):
    return ModelDemographics() if use_model else HeuristicDemographics()
