"""Map a person's normalised foot-point to a named zone on a given camera.

Rule-based point-in-polygon against the store layout. Deterministic, free, and
explainable — see CHOICES.md for why we did NOT use a VLM for this. Returns a
ResolvedZone carrying the full prescribed-schema zone metadata (id, name, type,
is_revenue_zone) so the event emitter needs no second lookup.
"""
from __future__ import annotations

from dataclasses import dataclass

from pipeline.config import CameraConfig
from pipeline.geometry import Point, point_in_polygon


@dataclass
class ResolvedZone:
    zone_id: str
    zone_name: str
    zone_type: str
    is_revenue_zone: bool
    excluded: bool
    billing: bool


class ZoneResolver:
    def __init__(self, cam: CameraConfig):
        self.cam = cam
        self.zones = cam.zones

    def resolve(self, foot: Point) -> ResolvedZone | None:
        for z in self.zones:
            poly = [tuple(p) for p in z.get("polygon", [])]
            if point_in_polygon(foot, poly):
                ztype = (z.get("zone_type") or "").upper()
                return ResolvedZone(
                    zone_id=z["zone_id"],
                    zone_name=z.get("zone_name", z["zone_id"]),
                    zone_type=ztype or ("BILLING" if z.get("is_billing") else "ZONE"),
                    is_revenue_zone=bool(z.get("is_revenue_zone")),
                    excluded=bool(z.get("exclude_from_metrics") or z.get("staff_only")
                                  or ztype in ("EXCLUDED", "BOH")),
                    billing=bool(z.get("is_billing") or ztype == "BILLING"),
                )
        return None
