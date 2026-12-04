"""Orthogonal (Manhattan) connector routing.

Every relationship line is made of horizontal and vertical segments only, leaves and enters
nodes on a border anchor, and bends in the empty gap between layout layers. No diagonals,
no curves.
"""
from __future__ import annotations

EPS = 0.5


def anchor(n, toward, vertical: bool = True):
    """Border point of node `n` facing `toward`, plus the outward unit direction."""
    tx, ty = toward
    if vertical:
        if ty >= n.cy:
            return (n.cx, n.y + n.h), (0.0, 1.0)
        return (n.cx, n.y), (0.0, -1.0)
    if tx >= n.cx:
        return (n.x + n.w, n.cy), (1.0, 0.0)
    return (n.x, n.cy), (-1.0, 0.0)


def _clean(pts):
    """Drop repeated points and collinear middle points (keeps bends sharp and minimal)."""
    out: list[tuple[float, float]] = []
    for p in pts:
        if not out or abs(p[0] - out[-1][0]) > EPS or abs(p[1] - out[-1][1]) > EPS:
            out.append((round(p[0], 2), round(p[1], 2)))
    i = 1
    while i < len(out) - 1:
        a, b, c = out[i - 1], out[i], out[i + 1]
        same_x = abs(a[0] - b[0]) < EPS and abs(b[0] - c[0]) < EPS
        same_y = abs(a[1] - b[1]) < EPS and abs(b[1] - c[1]) < EPS
        if same_x or same_y:
            out.pop(i)
        else:
            i += 1
    return out


def orthogonal(points, vertical: bool = True) -> list[tuple[float, float]]:
    """Turn a point chain into axis-aligned segments, bending half-way between the points."""
    if len(points) < 2:
        return list(points)
    out = [points[0]]
    for p, q in zip(points, points[1:]):
        if abs(p[0] - q[0]) < EPS or abs(p[1] - q[1]) < EPS:
            out.append(q)
            continue
        if vertical:
            my = (p[1] + q[1]) / 2.0
            out += [(p[0], my), (q[0], my), q]
        else:
            mx = (p[0] + q[0]) / 2.0
            out += [(mx, p[1]), (mx, q[1]), q]
    return _clean(out)


def port(n, toward, vertical: bool = True, offset: float = 0.0):
    """Border anchor of `n` facing `toward`, slid `offset` px along that side (parallel lines stay apart)."""
    tx, ty = toward
    if vertical:
        down = ty >= n.cy
        x = min(max(n.cx + offset, n.x + 4), n.x + n.w - 4)
        return (x, n.y + n.h if down else n.y), (0.0, 1.0 if down else -1.0)
    right = tx >= n.cx
    y = min(max(n.cy + offset, n.y + 4), n.y + n.h - 4)
    return (n.x + n.w if right else n.x, y), (1.0 if right else -1.0, 0.0)


def side(n, toward, vertical: bool = True) -> str:
    """Which side of `n` faces `toward`: bottom|top in TB layout, right|left in LR layout."""
    return ("bottom" if toward[1] >= n.cy else "top") if vertical else ("right" if toward[0] >= n.cx else "left")


def wrap_label(text: str, width: int = 16) -> list[str]:
    """Break a long relationship label into short lines so it fits a narrow gap between nodes."""
    lines: list[str] = []
    cur = ""
    for w in str(text).split():
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur or not lines:
        lines.append(cur)
    return lines


def longest_segment(pts) -> tuple[tuple[float, float], tuple[float, float], bool]:
    """Longest segment of a routed edge, plus whether it is horizontal."""
    best, best_len = (pts[0], pts[1]), -1.0
    for p, q in zip(pts, pts[1:]):
        L = abs(q[0] - p[0]) + abs(q[1] - p[1])
        if L > best_len:
            best, best_len = (p, q), L
    p, q = best
    return p, q, abs(p[1] - q[1]) <= 0.6


def label_segment(pts):
    """Segment an edge label sits on: the longest horizontal run (labels read horizontally), else the
    longest run of any direction."""
    segs = list(zip(pts, pts[1:]))
    horiz = [s for s in segs if abs(s[0][1] - s[1][1]) <= 0.6]
    pool = horiz or segs
    best, best_len = pool[0], -1.0
    for p, q in pool:
        L = abs(q[0] - p[0]) + abs(q[1] - p[1])
        if L > best_len:
            best, best_len = (p, q), L
    p, q = best
    return p, q, abs(p[1] - q[1]) <= 0.6


def label_spot(pts) -> tuple[float, float, bool]:
    """Middle of the label segment of a routed edge, and whether that segment is horizontal."""
    p, q, horizontal = label_segment(pts)
    return (p[0] + q[0]) / 2, (p[1] + q[1]) / 2, horizontal


def route(nodes, vertical: bool = True, start=None, end=None) -> list[tuple[float, float]]:
    """Orthogonal polyline from nodes[0] to nodes[-1] through the waypoints in between."""
    if len(nodes) < 2:
        return []
    a, b = nodes[0], nodes[-1]
    p0, d0 = start if start else anchor(a, (nodes[1].cx, nodes[1].cy), vertical)
    p1, d1 = end if end else anchor(b, (nodes[-2].cx, nodes[-2].cy), vertical)
    raw = [p0] + [(n.cx, n.cy) for n in nodes[1:-1]] + [p1]
    return orthogonal(raw, vertical)
