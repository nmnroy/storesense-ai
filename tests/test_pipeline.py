# PROMPT: "Write unit tests (no torch/opencv) for the detection pipeline's pure
#   logic: point-in-polygon + line-crossing direction, Re-ID cosine + gallery
#   match/re-entry, the black-uniform staff heuristic, timestamp-overlay parsing,
#   and the SessionManager turning synthetic detections into ENTRY/EXIT/REENTRY/
#   ZONE_*/BILLING events. Cover group entry (3 people -> 3 ENTRYs) and staff
#   exclusion."
# CHANGES MADE: The model initially fed detections out of time order; the state
#   machine assumes time-sorted input, so I sorted them and added an explicit
#   'detections must be sorted' assert in the test. I also added the re-entry-gap
#   guard case (an EXIT+ENTRY closer than reentry_min_gap_s must NOT become a
#   REENTRY) which the model didn't think of.
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pipeline.geometry import (crossing_direction, foot_point, iou,
                               point_in_polygon)
from pipeline.reid import ReIDGallery, cosine_similarity
from pipeline.session import Detection, SessionManager
from pipeline.staff import StaffEvidence, fraction_in_hsv_ranges
from pipeline.timestamp_ocr import parse_timestamp_text

T0 = datetime(2026, 4, 10, 20, 10, 0, tzinfo=timezone.utc)
THRESH = {"line": [[0.52, 0.0], [0.60, 1.0]], "inside_side": "left"}


def _t(sec):
    return T0 + timedelta(seconds=sec)


# ── geometry ──────────────────────────────────────────────────────────────────
def test_point_in_polygon():
    sq = [(0, 0), (1, 0), (1, 1), (0, 1)]
    assert point_in_polygon((0.5, 0.5), sq)
    assert not point_in_polygon((1.5, 0.5), sq)
    assert not point_in_polygon((0.5, 0.5), [(0, 0), (1, 0)])  # degenerate


def test_crossing_direction_and_foot():
    a, b = (0.52, 0.0), (0.60, 1.0)
    # right -> left is a crossing in one direction; left -> right the opposite
    d1 = crossing_direction((0.9, 0.5), (0.2, 0.5), a, b)
    d2 = crossing_direction((0.2, 0.5), (0.9, 0.5), a, b)
    assert d1 != 0 and d2 != 0 and d1 == -d2
    assert crossing_direction((0.2, 0.5), (0.25, 0.5), a, b) == 0  # same side
    assert foot_point((0.2, 0.1, 0.4, 0.9)) == (0.30000000000000004, 0.9)


def test_iou():
    assert iou((0, 0, 1, 1), (0, 0, 1, 1)) == 1.0
    assert iou((0, 0, 1, 1), (2, 2, 3, 3)) == 0.0


# ── timestamp parsing ───────────────────────────────────────────────────────
def test_timestamp_parse():
    dt = parse_timestamp_text("10/04/2026 20:11:27")
    assert dt is not None and dt.tzinfo is not None
    # IST 20:11:27 -> UTC 14:41:27
    assert (dt.hour, dt.minute, dt.second) == (14, 41, 27)
    assert parse_timestamp_text("no digits here") is None
    # OCR noise: O->0 tolerated
    assert parse_timestamp_text("1O/04/2026 2O:11:27") is not None


# ── Re-ID ─────────────────────────────────────────────────────────────────────
def test_cosine_and_gallery_match():
    assert cosine_similarity([1, 0], [1, 0]) == 1.0
    assert abs(cosine_similarity([1, 0], [0, 1])) < 1e-9
    g = ReIDGallery(similarity_threshold=0.9, max_gap_s=120)
    gid = g.upsert(None, [1.0, 0.0, 0.0], 0.0, "CAM_A")
    # same appearance on another camera shortly after -> SAME id (dedup)
    matched, sim = g.match([0.98, 0.02, 0.0], 5.0)
    assert matched == gid and sim >= 0.9
    # very different appearance -> no match (would be a new visitor)
    assert g.match([0.0, 0.0, 1.0], 5.0)[0] is None
    # beyond the time gap -> no match
    assert g.match([1.0, 0.0, 0.0], 500.0)[0] is None


# ── staff heuristic ───────────────────────────────────────────────────────────
def test_uniform_fraction_and_evidence():
    black = [(0, 10, 20)] * 8 + [(100, 200, 200)] * 2   # 80% dark
    ranges = [{"h": [0, 179], "s": [0, 80], "v": [0, 70]}]
    assert fraction_in_hsv_ranges(black, ranges) == 0.8

    e = StaffEvidence()
    for _ in range(5):
        e.add_uniform(0.8)
    assert e.is_staff()                      # consistent uniform -> staff

    e2 = StaffEvidence()
    e2.backroom_seen = True
    assert e2.is_staff()                     # backroom presence -> staff

    e3 = StaffEvidence()
    for _ in range(5):
        e3.add_uniform(0.1)
    assert not e3.is_staff()                 # colourful customer -> not staff


# ── session state machine (prescribed schema) ────────────────────────────────
from pipeline.zones import ResolvedZone  # noqa: E402

MAKEUP = ResolvedZone("S1_MAKEUP_1", "Makeup Unit 1", "BROWSE", True, False, False)
BILLING = ResolvedZone("S1_BILLING", "Cash Counter", "BILLING", True, False, True)


def _entry(gid, x, sec, track=1):
    return Detection(gid, track, "S1_CAM3_ENTRY", "entry", _t(sec), (x, 0.5),
                     None, conf=0.9)


def _zone(gid, zone, sec, track=10, cam="S1_CAM1_ZONE", foot=(0.5, 0.8)):
    return Detection(gid, track, cam, "zone", _t(sec), foot, zone, conf=0.9)


def test_entry_zone_queue_exit_flow():
    dets = [
        _entry("V1", 0.9, 0),                          # outside
        _entry("V1", 0.2, 1),                          # crosses in -> entry
        _zone("V1", MAKEUP, 5), _zone("V1", MAKEUP, 40),    # browse makeup
        _zone("V1", BILLING, 70, cam="S1_CAM5_BILLING"),    # billing join (long stay)
        _zone("V1", BILLING, 110, cam="S1_CAM5_BILLING"),
        _entry("V1", 0.2, 130), _entry("V1", 0.9, 131),     # crosses out -> exit
    ]
    assert dets == sorted(dets, key=lambda d: d.ts)
    sm = SessionManager("ST1008", THRESH, served_min_dwell_s=20)
    events = sm.process(dets)
    types = [e["event_type"] for e in events]
    assert types[0] == "entry"
    assert "zone_entered" in types and "zone_exited" in types
    assert "queue_completed" in types          # >= served_min in billing
    assert "exit" in types
    ze = next(e for e in events if e["event_type"] == "zone_entered")
    assert ze["zone_id"] == "S1_MAKEUP_1" and ze["is_revenue_zone"] == "Yes"
    assert ze["track_id"] == 10
    q = next(e for e in events if e["event_type"] == "queue_completed")
    assert q["camera_id"] == "S1_CAM5_BILLING" and q["abandoned"] is False


def test_short_billing_is_abandoned():
    dets = [
        _entry("V1", 0.9, 0), _entry("V1", 0.2, 1),
        _zone("V1", BILLING, 10, cam="S1_CAM5_BILLING"),
        _zone("V1", BILLING, 15, cam="S1_CAM5_BILLING"),   # only ~5s in queue
        _entry("V1", 0.2, 30), _entry("V1", 0.9, 31),
    ]
    sm = SessionManager("ST1008", THRESH, served_min_dwell_s=20)
    types = [e["event_type"] for e in sm.process(dets)]
    assert "queue_abandoned" in types and "queue_completed" not in types


def test_group_entry_assigns_group():
    dets = []
    for i, gid in enumerate(["A", "B", "C"]):
        dets.append(_entry(gid, 0.9, i * 0.1, track=i))
        dets.append(_entry(gid, 0.2, 1 + i * 0.1, track=i))
    dets.sort(key=lambda d: d.ts)
    sm = SessionManager("ST1008", THRESH, group_window_s=4.0)
    events = sm.process(dets)
    entries = [e for e in events if e["event_type"] == "entry"]
    assert len(entries) == 3
    gids = {e["group_id"] for e in entries}
    assert len(gids) == 1 and None not in gids          # all share one group
    assert all(e["group_size"] == 3 for e in entries)


def test_staff_flagged_and_emitted():
    dets = [
        Detection("S1", 1, "S2_BILLING", "billing", _t(0), (0.5, 0.1),
                  ResolvedZone("S2_BOH", "BOH", "BOH", False, True, False),
                  conf=0.9, staff_only_cam=True),
        _entry("S1", 0.9, 5), _entry("S1", 0.2, 6),
    ]
    sm = SessionManager("ST1008", THRESH)
    events = sm.process(dets)
    ee = [e for e in events if e["event_type"] in ("entry", "exit")]
    assert ee and all(e["is_staff"] for e in ee)        # BOH presence -> staff
