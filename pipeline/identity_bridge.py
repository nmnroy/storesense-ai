"""Side-channel identity map: (store_id, camera_id, track_id) -> id_token.

The prescribed zone/queue events are keyed on a per-camera `track_id`, while
entry/exit are keyed on a person `id_token`. To keep the three event families
byte-faithful to the spec we do NOT embed id_token into them; instead the
pipeline emits this separate map so the API can stitch a track back to a person
(and thereby propagate is_staff / demographics, and link the funnel).

`track_id` is only unique per camera, so the key is always (store, camera, track).
"""
from __future__ import annotations

import json
from datetime import datetime


class IdentityBridge:
    def __init__(self, store_id: str):
        self.store_id = store_id
        self._rec: dict[tuple, dict] = {}

    def record(self, camera_id: str, track_id: int, id_token: str, ts: datetime):
        key = (camera_id, track_id)
        r = self._rec.get(key)
        if r is None:
            self._rec[key] = {"store_id": self.store_id, "camera_id": camera_id,
                              "track_id": track_id, "id_token": id_token,
                              "first_seen": ts, "last_seen": ts}
        else:
            r["last_seen"] = ts

    def as_events(self) -> list[dict]:
        """Identity links as ingestible `identity_link` events."""
        out = []
        for r in self._rec.values():
            out.append({
                "event_type": "identity_link", "store_id": r["store_id"],
                "camera_id": r["camera_id"], "track_id": r["track_id"],
                "id_token": r["id_token"],
                "first_seen": r["first_seen"].isoformat(),
                "last_seen": r["last_seen"].isoformat(),
            })
        return out

    def flush(self, path: str):
        with open(path, "w") as fh:
            for e in self.as_events():
                fh.write(json.dumps(e) + "\n")
        return len(self._rec)
