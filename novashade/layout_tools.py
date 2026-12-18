"""Pure layout-assist logic for NovaShade (alignment, lane distribution, drag snapping).

No Qt / Maya imports here so the module can be unit-tested with plain Python 3.7+.
Adapted from the ideas in ComfyUI-Smart-Guides (MIT): align edges, lane-aware
distribute, drag snapping with wire-flatten priority and hysteresis.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

TOL = 0.5
LANE_TOL = 20.0  # canvas units, same as Smart Guides
FLAT_TOL = 0.5


@dataclass
class Box:
    id: str
    x: float
    y: float
    w: float
    h: float


# ---------------------------------------------------------------------------
# Align / Distribute (selection toolbar + context menu)
# ---------------------------------------------------------------------------

ALIGN_ACTIONS = ("left", "hcenter", "right", "top", "vcenter", "bottom")
DISTRIBUTE_ACTIONS = ("distX", "distY")
ALL_ACTIONS = ("left", "hcenter", "right", "distX", "top", "vcenter", "bottom", "distY")


def _same(values: Sequence[float]) -> bool:
    return len(values) > 1 and (max(values) - min(values)) <= TOL


def _align_value(b: Box, action: str) -> float:
    if action == "left":
        return b.x
    if action == "hcenter":
        return b.x + b.w / 2.0
    if action == "right":
        return b.x + b.w
    if action == "top":
        return b.y
    if action == "vcenter":
        return b.y + b.h / 2.0
    if action == "bottom":
        return b.y + b.h
    raise ValueError("unknown align action: %s" % action)


def _align_target(boxes: Sequence[Box], action: str) -> float:
    vals = [_align_value(b, action) for b in boxes]
    if action in ("left", "top"):
        return min(vals)
    if action in ("right", "bottom"):
        return max(vals)
    if action == "hcenter":
        return (min(b.x for b in boxes) + max(b.x + b.w for b in boxes)) / 2.0
    return (min(b.y for b in boxes) + max(b.y + b.h for b in boxes)) / 2.0


def align_changes(boxes: Sequence[Box], action: str) -> Dict[str, Tuple[float, float]]:
    """Return {box_id: (new_x, new_y)} for one alignment action."""
    if len(boxes) < 2:
        return {}
    target = _align_target(boxes, action)
    out: Dict[str, Tuple[float, float]] = {}
    for b in boxes:
        val = _align_value(b, action)
        dx = target - val if action in ("left", "hcenter", "right") else 0.0
        dy = target - val if action in ("top", "vcenter", "bottom") else 0.0
        out[b.id] = (b.x + dx, b.y + dy)
    return out


# ---- lane-aware distribute (adapted from distribute.js) -------------------

def _len_of(axis: str) -> str:
    return "w" if axis == "x" else "h"


def _cross_of(axis: str) -> str:
    return "y" if axis == "x" else "x"


def _box_start(b: Box, axis: str) -> float:
    return b.x if axis == "x" else b.y


def _box_end(b: Box, axis: str) -> float:
    return _box_start(b, axis) + (b.w if axis == "x" else b.h)


def _same_lane(p: Box, q: Box, axis: str) -> bool:
    p0, p1 = _box_start(p, axis), _box_end(p, axis)
    q0, q1 = _box_start(q, axis), _box_end(q, axis)
    if abs(p0 - q0) <= LANE_TOL:
        return True
    if abs(p1 - q1) <= LANE_TOL or abs((p0 + p1) / 2.0 - (q0 + q1) / 2.0) <= LANE_TOL:
        return True
    return (p0 >= q0 - TOL and p1 <= q1 + TOL) or (q0 >= p0 - TOL and q1 <= p1 + TOL)


def lanes(boxes: Sequence[Box], axis: str) -> List[List[Box]]:
    """Group boxes into columns (axis 'x') or rows (axis 'y'); membership chains."""
    n = len(boxes)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            if _same_lane(boxes[i], boxes[j], axis):
                parent[find(i)] = find(j)
    groups: Dict[int, List[Box]] = {}
    for i, b in enumerate(boxes):
        groups.setdefault(find(i), []).append(b)
    return list(groups.values())


def _measure(lane: Sequence[Box], axis: str) -> Dict[str, float]:
    starts = [_box_start(b, axis) for b in lane]
    ends = [_box_end(b, axis) for b in lane]
    return {"S": min(starts), "end": max(ends), "start": min(starts)}


def _starts_forward(s0: float, lengths: Sequence[float], g: float) -> List[float]:
    starts = [s0]
    for lval in lengths:
        starts.append(starts[-1] + max(0.0, lval + g))
    return starts


def _total_span(lengths: Sequence[float], g: float) -> float:
    return sum(max(0.0, lv + g) for lv in lengths)


def _min_gap(lengths: Sequence[float]) -> float:
    return -max(lengths) if lengths else 0.0


def _solve_increasing(f, target: float, lo: float, hi: float) -> float:
    if f(lo) >= target:
        return lo
    while f(hi) < target:
        hi += max(1.0, abs(hi))
    for _ in range(80):
        mid = (lo + hi) / 2.0
        if f(mid) <= target:
            lo = mid
        else:
            hi = mid
    return lo


def distribute_plan(boxes: Sequence[Box], axis: str) -> Optional[Dict[str, Any]]:
    """Return {'lanes': [...], 'gap': g} or None when fewer than 3 lanes."""
    ls = lanes(boxes, axis)
    if len(ls) < 3:
        return None
    ms = [_measure(l, axis) for l in ls]
    order = sorted(range(len(ls)), key=lambda i: ms[i]["S"])
    ls = [ls[i] for i in order]
    ms = [ms[i] for i in order]
    # gap-free distance between consecutive lane starts:
    # (lane i extent measured from its own start) - (lane i+1 extent measured from its own start)
    lengths = [ms[i]["end"] - ms[i]["S"] - (ms[i + 1]["end"] - ms[i + 1]["S"]) for i in range(len(ms) - 1)]
    target = ms[-1]["S"] - ms[0]["S"]
    lo = _min_gap(lengths)
    if target <= 0:
        g = lo
    else:
        hi = max([abs(v) for v in lengths] + [target]) + 1.0
        g = _solve_increasing(lambda gg: _total_span(lengths, gg), target, lo, hi)
    return {"lanes": ls, "gap": g, "lengths": lengths, "measures": ms}


def distribute_changes(boxes: Sequence[Box], axis: str) -> Dict[str, Tuple[float, float]]:
    plan = distribute_plan(boxes, axis)
    if plan is None:
        return {}
    ms = plan["measures"]
    starts = _starts_forward(ms[0]["S"], plan["lengths"], plan["gap"])
    out: Dict[str, Tuple[float, float]] = {}
    for lane, s_new, m in zip(plan["lanes"], starts, ms):
        delta = s_new - m["S"]
        if abs(delta) < 1e-9:
            continue
        for b in lane:
            out[b.id] = (b.x + (delta if axis == "x" else 0.0), b.y + (delta if axis == "y" else 0.0))
    return out


def run_action(boxes: Sequence[Box], action: str) -> Dict[str, Tuple[float, float]]:
    """Apply one toolbar/menu action; returns {box_id: (new_x, new_y)}."""
    if action in ALIGN_ACTIONS:
        return align_changes(boxes, action)
    if action == "distX":
        return distribute_changes(boxes, "x")
    if action == "distY":
        return distribute_changes(boxes, "y")
    raise ValueError("unknown layout action: %s" % action)


def action_state(boxes: Sequence[Box], action: str) -> Tuple[str, Optional[str]]:
    """Return (state, reason) with state in {'ok', 'done', 'na'}."""
    if len(boxes) < 2:
        return "na", "needTwo"
    if action in ALIGN_ACTIONS:
        if _same([_align_value(b, action) for b in boxes]):
            return "done", "aligned"
        return "ok", None
    if action in DISTRIBUTE_ACTIONS:
        axis = "x" if action == "distX" else "y"
        plan = distribute_plan(boxes, axis)
        if plan is None:
            return "na", ("needColumns" if axis == "x" else "needRows")
        if not distribute_changes(boxes, axis):
            return "done", "distributed"
        return "ok", None
    raise ValueError("unknown layout action: %s" % action)


# ---------------------------------------------------------------------------
# Drag snapping (adapted from snap.js / guides.js)
# ---------------------------------------------------------------------------

def _gap_along(a: Box, b: Box, axis: str) -> float:
    """Empty space between two boxes projected onto *axis* (0 when overlapping)."""
    a0, a1 = _box_start(a, axis), _box_end(a, axis)
    b0, b1 = _box_start(b, axis), _box_end(b, axis)
    return max(b0 - a1, a0 - b1, 0.0)


def _group_box(boxes: Sequence[Box]) -> Box:
    x0 = min(b.x for b in boxes)
    y0 = min(b.y for b in boxes)
    x1 = max(b.x + b.w for b in boxes)
    y1 = max(b.y + b.h for b in boxes)
    return Box("__group__", x0, y0, x1 - x0, y1 - y0)


def _pick_candidate(
    cands: Sequence[Dict[str, Any]],
    current_key: Optional[str],
    scale: float,
    in_px: float,
    out_px: float,
) -> Optional[Dict[str, Any]]:
    """Nearest candidate inside enter radius; hysteresis while a key stays attached."""
    if not cands:
        return None

    def dist(c: Dict[str, Any]) -> float:
        return abs(float(c["adj"])) * scale

    def nearest(pool: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        best = None
        best_d = None
        for c in pool:
            d = dist(c)
            if d <= in_px and (best is None or d < best_d):
                best, best_d = c, d
        return best

    wire = nearest([c for c in cands if c["kind"] == "wire"])
    if current_key is not None:
        cur = next((c for c in cands if c["key"] == current_key), None)
        if cur is not None and dist(cur) <= out_px:
            if cur["kind"] != "wire" and wire is not None:
                return wire
            return cur
    return wire if wire is not None else nearest(cands)


def solve_drag_snap(
    moving: Sequence[Box],
    targets: Sequence[Box],
    wire_pairs: Sequence[Tuple[float, float]],
    scale: float,
    in_px: float = 8.0,
    out_px: float = 14.0,
    current: Optional[Dict[str, Optional[str]]] = None,
    snap_edges: bool = True,
    snap_wires: bool = True,
    scope: float = 0.0,
) -> Dict[str, Any]:
    """Compute the (dx, dy) adjustment to snap a dragged group of boxes.

    moving: raw boxes at the Qt-computed (un-snapped) positions.
    targets: stationary boxes (other nodes) to snap against.
    wire_pairs: [(moving_port_raw_y, fixed_port_y), ...] for boundary wires.
    Returns {'dx', 'dy', 'key_x', 'key_y', 'guides'}.
    """
    result: Dict[str, Any] = {"dx": 0.0, "dy": 0.0, "key_x": None, "key_y": None, "guides": []}
    if not moving:
        return result
    current = current or {}
    group = _group_box(moving)
    gx, gy, gw, gh = group.x, group.y, group.w, group.h

    xc: List[Dict[str, Any]] = []
    yc: List[Dict[str, Any]] = []
    if snap_edges:
        for t in targets:
            if scope > 0 and _gap_along(group, t, "y") > scope:
                pass
            else:
                xc.extend([
                    {"key": "left:%s" % t.id, "kind": "left", "adj": t.x - gx, "target": t, "line": t.x},
                    {"key": "right:%s" % t.id, "kind": "right", "adj": (t.x + t.w) - (gx + gw), "target": t, "line": t.x + t.w},
                    {"key": "rightOf:%s" % t.id, "kind": "rightOf", "adj": (t.x + t.w) - gx, "target": t, "line": t.x + t.w},
                    {"key": "leftOf:%s" % t.id, "kind": "leftOf", "adj": t.x - (gx + gw), "target": t, "line": t.x},
                ])
            if scope > 0 and _gap_along(group, t, "x") > scope:
                continue
            yc.extend([
                {"key": "top:%s" % t.id, "kind": "top", "adj": t.y - gy, "target": t, "line": t.y},
                {"key": "bottom:%s" % t.id, "kind": "bottom", "adj": (t.y + t.h) - (gy + gh), "target": t, "line": t.y + t.h},
                {"key": "above:%s" % t.id, "kind": "above", "adj": t.y - (gy + gh), "target": t, "line": t.y},
                {"key": "below:%s" % t.id, "kind": "below", "adj": (t.y + t.h) - gy, "target": t, "line": t.y + t.h},
            ])
    if snap_wires:
        for i, (mine_y, their_y) in enumerate(wire_pairs):
            if abs(their_y - mine_y) > FLAT_TOL:
                yc.append({"key": "wire:%d" % i, "kind": "wire", "adj": their_y - mine_y, "target": None, "line": their_y})

    sx = _pick_candidate(xc, current.get("x"), scale, in_px, out_px)
    sy = _pick_candidate(yc, current.get("y"), scale, in_px, out_px)
    dx = float(sx["adj"]) if sx is not None else 0.0
    dy = float(sy["adj"]) if sy is not None else 0.0
    result["dx"] = dx
    result["dy"] = dy
    result["key_x"] = sx["key"] if sx is not None else None
    result["key_y"] = sy["key"] if sy is not None else None
    if abs(dx) < 1e-9:
        dx = 0.0
    if abs(dy) < 1e-9:
        dy = 0.0
    result["dx"] = dx
    result["dy"] = dy

    # Build guides for every edge that coincides after snapping.
    fx, fy = gx + dx, gy + dy
    guides: List[Dict[str, Any]] = []
    vlines: Dict[float, List[float]] = {}
    hlines: Dict[float, List[float]] = {}
    moving_y0, moving_y1 = fy, fy + gh
    moving_x0, moving_x1 = fx, fx + gw
    if snap_edges:
        for t in targets:
            ty0, ty1 = t.y, t.y + t.h
            tx0, tx1 = t.x, t.x + t.w
            for mx in (moving_x0, moving_x1):
                for tx in (tx0, tx1):
                    if abs(mx - tx) <= TOL:
                        key = round(mx * 2) / 2.0
                        span = vlines.setdefault(key, [min(moving_y0, ty0), max(moving_y1, ty1)])
                        span[0] = min(span[0], min(moving_y0, ty0))
                        span[1] = max(span[1], max(moving_y1, ty1))
            for my in (moving_y0, moving_y1):
                for ty in (ty0, ty1):
                    if abs(my - ty) <= TOL:
                        key = round(my * 2) / 2.0
                        span = hlines.setdefault(key, [min(moving_x0, tx0), max(moving_x1, tx1)])
                        span[0] = min(span[0], min(moving_x0, tx0))
                        span[1] = max(span[1], max(moving_x1, tx1))
    for pos, span in vlines.items():
        guides.append({"orient": "v", "pos": pos, "start": span[0], "end": span[1]})
    for pos, span in hlines.items():
        guides.append({"orient": "h", "pos": pos, "start": span[0], "end": span[1]})
    result["guides"] = guides
    return result