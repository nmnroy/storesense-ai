"""YOLOv8 + ByteTrack per-camera detector/tracker.

Yields, for each processed frame, the persistent ByteTrack track ids with their
normalised boxes and confidences. We deliberately run detection at a LOW
confidence floor (det_conf ~0.25): ByteTrack uses the weak boxes to keep a track
alive through partial occlusion instead of dropping it (this is the whole reason
we chose ByteTrack — see CHOICES.md). Heavy deps (ultralytics, cv2) are imported
lazily so the rest of the pipeline package stays importable without them.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class FrameTracks:
    frame_idx: int
    frame: object                       # numpy BGR array
    tracks: list[tuple[int, tuple[float, float, float, float], float]]  # (id, bbox_norm, conf)


class PersonTracker:
    def __init__(self, cfg, source_path: str):
        self.cfg = cfg
        self.source_path = source_path

    def stream(self, max_frames: int | None = None):
        import cv2
        from ultralytics import YOLO

        model = YOLO(self.cfg.model_name)
        cap = cv2.VideoCapture(self.source_path)
        if not cap.isOpened():
            raise FileNotFoundError(f"cannot open video: {self.source_path}")
        w = cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920
        h = cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080
        stride = max(1, self.cfg.frame_stride)
        idx = -1
        processed = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            idx += 1
            if idx % stride != 0:
                continue
            results = model.track(
                frame, persist=True, classes=[self.cfg.person_class_id],
                conf=self.cfg.det_conf, tracker=self.cfg.tracker_cfg, verbose=False)
            tracks = []
            r = results[0]
            if r.boxes is not None and r.boxes.id is not None:
                xyxy = r.boxes.xyxy.cpu().numpy()
                ids = r.boxes.id.cpu().numpy().astype(int)
                confs = r.boxes.conf.cpu().numpy()
                for box, tid, cf in zip(xyxy, ids, confs):
                    bbox_norm = (float(box[0] / w), float(box[1] / h),
                                 float(box[2] / w), float(box[3] / h))
                    tracks.append((int(tid), bbox_norm, float(cf)))
            yield FrameTracks(idx, frame, tracks)
            processed += 1
            if max_frames and processed >= max_frames:
                break
        cap.release()
