"""Read the burned-in wall-clock timestamp (top-right 'DD/MM/YYYY HH:MM:SS').

Why bother: it lets every event carry the TRUE store time, so POS correlation is
exact rather than guessed from a clip start offset. OCR is slow, so we only run it
every `ocr_interval` frames and interpolate the rest from frame deltas; if OCR
ever fails we fall back to (anchor + frame_idx / fps). The parser is tolerant of
the usual CCTV-overlay OCR noise (O->0, missing separators)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5.5))
_TS_RE = re.compile(r"(\d{1,2})\D+(\d{1,2})\D+(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D+(\d{1,2})")

_easyocr_reader = None


def _get_reader():  # pragma: no cover - heavy optional dep
    global _easyocr_reader
    if _easyocr_reader is None:
        import easyocr
        _easyocr_reader = easyocr.Reader(["en"], gpu=False, verbose=False)
    return _easyocr_reader


def parse_timestamp_text(text: str, tz=IST) -> datetime | None:
    """Pure parser: 'DD/MM/YYYY HH:MM:SS'-ish -> tz-aware datetime (UTC)."""
    cleaned = text.replace("O", "0").replace("o", "0").replace("l", "1")
    m = _TS_RE.search(cleaned)
    if not m:
        return None
    d, mo, y, hh, mm, ss = (int(x) for x in m.groups())
    try:
        local = datetime(y, mo, d, hh, mm, ss, tzinfo=tz)
    except ValueError:
        return None
    return local.astimezone(timezone.utc)


class TimestampReader:
    def __init__(self, cam_cfg, fps: float, anchor_utc: datetime,
                 ocr_interval_frames: int = 60):
        self.cam = cam_cfg
        self.fps = fps or 25.0
        self.anchor = anchor_utc                  # fallback origin (frame 0)
        self.ocr_interval = ocr_interval_frames
        self.overlay = (cam_cfg.timestamp_overlay or {})
        self._last_ocr_dt: datetime | None = None
        self._last_ocr_frame: int = 0

    def _crop_roi(self, frame):
        roi = self.overlay.get("roi")
        if not roi:
            return None
        h, w = frame.shape[:2]
        x0, y0, x1, y1 = roi
        return frame[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]

    def _ocr(self, frame) -> datetime | None:  # pragma: no cover - heavy dep
        if not self.overlay.get("present"):
            return None
        crop = self._crop_roi(frame)
        if crop is None or crop.size == 0:
            return None
        try:
            results = _get_reader().readtext(crop, detail=0)
            return parse_timestamp_text(" ".join(results))
        except Exception:
            return None

    def time_for_frame(self, frame, frame_idx: int) -> datetime:
        """Best wall-clock estimate for this frame."""
        if self.overlay.get("present") and (frame_idx - self._last_ocr_frame >= self.ocr_interval
                                             or self._last_ocr_dt is None):
            dt = self._ocr(frame)
            if dt is not None:
                self._last_ocr_dt = dt
                self._last_ocr_frame = frame_idx
        if self._last_ocr_dt is not None:
            delta = (frame_idx - self._last_ocr_frame) / self.fps
            return self._last_ocr_dt + timedelta(seconds=delta)
        # pure frame-offset fallback
        return self.anchor + timedelta(seconds=frame_idx / self.fps)
