"""Pure 2D geometry helpers — no CV dependencies, fully unit-tested.

All coordinates are NORMALISED to [0,1] (x, y) with origin at top-left, so the
same zone polygons in store_layout.json work regardless of frame resolution.
"""
from __future__ import annotations

Point = tuple[float, float]


def point_in_polygon(pt: Point, polygon: list[Point]) -> bool:
    """Ray-casting point-in-polygon test. Robust to non-convex zones."""
    x, y = pt
    inside = False
    n = len(polygon)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        intersects = ((yi > y) != (yj > y)) and \
            (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi)
        if intersects:
            inside = not inside
        j = i
    return inside


def side_of_line(pt: Point, a: Point, b: Point) -> float:
    """Signed area; >0 on one side of a->b, <0 the other, 0 on the line.
    The absolute sign is geometry-dependent, so callers compare against the sign
    of a known reference point rather than hard-coding left/right."""
    return (b[0] - a[0]) * (pt[1] - a[1]) - (b[1] - a[1]) * (pt[0] - a[0])


# backwards-compatible private alias
_side_of_line = side_of_line


def crossing_direction(prev: Point, curr: Point, line_a: Point, line_b: Point) -> int:
    """Return +1 if `side_of_line` increases across prev->curr, -1 if it
    decreases, 0 if no crossing this step (same side)."""
    s_prev = side_of_line(prev, line_a, line_b)
    s_curr = side_of_line(curr, line_a, line_b)
    if s_prev == 0 and s_curr == 0:
        return 0
    if (s_prev > 0) == (s_curr > 0):
        return 0  # same side, no crossing
    return 1 if s_curr > s_prev else -1


def foot_point(bbox: tuple[float, float, float, float]) -> Point:
    """Bottom-centre of a bbox (x1,y1,x2,y2) — the person's ground contact,
    the most reliable proxy for which floor zone they stand in."""
    x1, y1, x2, y2 = bbox
    return ((x1 + x2) / 2.0, y2)


def bbox_center(bbox: tuple[float, float, float, float]) -> Point:
    x1, y1, x2, y2 = bbox
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


def iou(a, b) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    denom = area_a + area_b - inter
    return inter / denom if denom > 0 else 0.0
