"""Standard symbols drawn on a canvas: UML class/package, C4 box, ERD entity, ISO 5807 flowchart symbols,
and the line-end decorations (hollow triangle, open arrow, crow's foot...).

Flat academic style only: white sheet, very light blue node fill, thin dark grey border, black text,
black orthogonal connectors, no gradients or shadows.
"""
from __future__ import annotations

import math

from actions.viz import router
from actions.viz.canvas import text_width
from actions.viz.layout import BASE, LINE_H, PAD, node_lines
from actions.viz.model import Edge, Graph, Node

INK = "#1a1a1a"            # text and connectors
BORDER = "#344454"         # node border
NODE_FILL = "#EDF4F8"      # primary node fill
CARD_FILL = "#FFFFFF"      # secondary node fill
HEAD_FILL = "#E4EEF6"      # class / entity header
LW = 1.1                   # node border thickness
CW = 1.0                   # connector thickness
_WHITE_FILL = {"class", "entity", "db", "actor"}


def _fill(n: Node) -> str:
    return n.fill or (CARD_FILL if n.kind in _WHITE_FILL else NODE_FILL)


def draw_node(cv, n: Node) -> None:
    if n.dummy:
        return
    k = n.kind
    fill = _fill(n)
    tc = INK
    head, sections = node_lines(n)
    x, y, w, h = n.x, n.y, n.w, n.h

    def header(top: float) -> float:
        yy = top + PAD / 2 + LINE_H / 2
        for t, bold, ital in head:
            cv.text(x + w / 2, yy, t, BASE if bold else BASE - 1, tc, "middle", bold=bold, italic=not bold)
            yy += LINE_H
        return yy - LINE_H / 2 + PAD / 2

    if k in ("class", "entity"):
        hh = len(head) * LINE_H + PAD
        cv.rect(x, y, w, h, CARD_FILL, BORDER, LW)
        cv.rect(x, y, w, hh, HEAD_FILL, BORDER, LW)
        header(y)
        yy = y + hh
        secs = sections or [[]]
        for si, sec in enumerate(secs):
            sh = h - (yy - y) if si == len(secs) - 1 else max(1, len(sec)) * (LINE_H - 2) + PAD
            cv.line((x, yy), (x + w, yy), BORDER, LW)
            ty = yy + PAD / 2 + (LINE_H - 2) / 2
            for t, mono in sec:
                cv.text(x + PAD, ty, t, BASE - 1, INK, "start", mono=True)
                ty += LINE_H - 2
            yy += sh
    elif k == "package":
        tab_w = min(w * 0.5, 80)
        cv.rect(x, y, tab_w, 16, fill, BORDER, LW)
        cv.rect(x, y + 16, w, h - 16, fill, BORDER, LW)
        yy = y + 16 + (h - 16) / 2 - (len(head) - 1) * LINE_H / 2
        for t, bold, ital in head:
            cv.text(x + w / 2, yy, t, BASE if bold else BASE - 1, INK, "middle", bold=bold)
            yy += LINE_H
    elif k == "terminator":
        cv.rect(x, y, w, h, fill, BORDER, LW, radius=h / 2)
        _center_text(cv, n, head, tc)
    elif k == "process":
        cv.rect(x, y, w, h, fill, BORDER, LW)
        _center_text(cv, n, head, tc)
    elif k == "predefined":
        cv.rect(x, y, w, h, fill, BORDER, LW)
        cv.line((x + 8, y), (x + 8, y + h), BORDER, LW)
        cv.line((x + w - 8, y), (x + w - 8, y + h), BORDER, LW)
        _center_text(cv, n, head, tc)
    elif k == "decision":
        cv.polygon([(x + w / 2, y), (x + w, y + h / 2), (x + w / 2, y + h), (x, y + h / 2)], fill, BORDER, LW)
        _center_text(cv, n, head, tc)
    elif k == "io":
        sk = 14
        cv.polygon([(x + sk, y), (x + w, y), (x + w - sk, y + h), (x, y + h)], fill, BORDER, LW)
        _center_text(cv, n, head, tc)
    elif k == "document":
        pts = [(x, y), (x + w, y), (x + w, y + h - 8)]
        for i in range(0, 21):
            t = i / 20
            pts.append((x + w - t * w, y + h - 8 + 8 * math.sin(t * 2 * math.pi)))
        cv.polygon(pts, fill, BORDER, LW)
        _center_text(cv, n, head, tc, dy=-3)
    elif k == "connector":
        cv.ellipse(n.cx, n.cy, w / 2, h / 2, fill, BORDER, LW)
        _center_text(cv, n, head, tc)
    elif k == "usecase":
        cv.ellipse(n.cx, n.cy, w / 2, h / 2, fill, BORDER, LW)
        _center_text(cv, n, head, tc)
    elif k == "process_circle":
        cv.ellipse(n.cx, n.cy, w / 2, h / 2, fill, BORDER, LW)
        _center_text(cv, n, head, tc)
    elif k == "state":
        cv.rect(x, y, w, h, fill, BORDER, LW, radius=12)
        _center_text(cv, n, head, tc)
    elif k == "entity_ext":
        cv.rect(x, y, w, h, fill, BORDER, LW)
        _center_text(cv, n, head, tc)
    elif k == "initial":
        cv.ellipse(n.cx, n.cy, w / 2, h / 2, INK, INK, LW)
    elif k == "final_activity":
        cv.ellipse(n.cx, n.cy, w / 2, h / 2, "#ffffff", BORDER, LW)
        cv.ellipse(n.cx, n.cy, w / 2 - 5, h / 2 - 5, INK, INK, LW)
    elif k == "final_flow":
        cv.ellipse(n.cx, n.cy, w / 2, h / 2, "#ffffff", BORDER, LW)
        cv.line((n.cx - 7, n.cy - 7), (n.cx + 7, n.cy + 7), BORDER, LW)
        cv.line((n.cx - 7, n.cy + 7), (n.cx + 7, n.cy - 7), BORDER, LW)
    elif k == "choice":
        cv.polygon([(n.cx, y), (x + w, n.cy), (n.cx, y + h), (x, n.cy)], "#ffffff", BORDER, LW)
    elif k == "bar":
        cv.rect(x, y, w, h, INK, INK, 0)
    elif k == "datastore":
        cv.line((x, y), (x + w, y), BORDER, LW)
        cv.line((x, y + h), (x + w, y + h), BORDER, LW)
        cv.line((x + w, y), (x + w, y + h), BORDER, LW)
        ty = n.cy - (len(head) - 1) * LINE_H / 2
        for t, _b, _i in head:
            cv.text(x + 10, ty, t, BASE - 1, INK, "start")
            ty += LINE_H
    elif k == "db":
        ry = 9
        cv.rect(x, y + ry, w, h - 2 * ry, fill, BORDER, LW)
        cv.ellipse(x + w / 2, y + ry, w / 2, ry, fill, BORDER, LW)
        cv.ellipse(x + w / 2, y + h - ry, w / 2, ry, fill, BORDER, LW)
        cv.rect(x + 1, y + ry, w - 2, h - 2 * ry, fill, "none", 0)
        _center_text(cv, n, head, tc)
    elif k == "actor":
        cx = n.cx
        cv.ellipse(cx, y + 9, 8, 8, "#ffffff", BORDER, LW)
        cv.line((cx, y + 17), (cx, y + 38), BORDER, LW)
        cv.line((cx - 14, y + 24), (cx + 14, y + 24), BORDER, LW)
        cv.line((cx, y + 38), (cx - 12, y + 54), BORDER, LW)
        cv.line((cx, y + 38), (cx + 12, y + 54), BORDER, LW)
        yy = y + 62
        for t, bold, _ in head:
            cv.text(cx, yy, t, BASE, INK, "middle", bold=bold)
            yy += LINE_H
    else:                                                   # C4 box / container
        cv.rect(x, y, w, h, fill, BORDER, LW, radius=4)
        yy = y + PAD / 2 + LINE_H / 2
        for t, bold, ital in head:
            cv.text(x + w / 2, yy, t, BASE if bold else BASE - 1, tc, "middle", bold=bold)
            yy += LINE_H
        for sec in sections:
            for t, _ in sec:
                cv.text(x + w / 2, yy, t, BASE - 2, tc, "middle")
                yy += LINE_H - 2


def _center_text(cv, n: Node, head, color, dy: float = 0.0) -> None:
    total = len(head) * LINE_H
    yy = n.cy - total / 2 + LINE_H / 2 + dy
    for t, bold, ital in head:
        cv.text(n.cx, yy, t, BASE if bold else BASE - 1, color, "middle", bold=bold)
        yy += LINE_H


# ------------------------------------------------------------------------ edges
def _dir(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy) or 1.0
    return dx / L, dy / L


def _decor(cv, kind: str, tip, toward, color=INK) -> None:
    """Line-end decoration at `tip`; `toward` = the next point along the line (away from the tip)."""
    ux, uy = _dir(tip, toward)                  # unit vector pointing along the line, away from the tip
    px, py = -uy, ux
    if kind in ("arrow_open", "assoc", "dependency"):
        a = 11.0
        cv.polyline([(tip[0] + ux * a + px * 5, tip[1] + uy * a + py * 5), tip, (tip[0] + ux * a - px * 5, tip[1] + uy * a - py * 5)], color, CW)
    elif kind in ("arrow_filled", "flow"):
        a = 12.0
        cv.polygon([tip, (tip[0] + ux * a + px * 5, tip[1] + uy * a + py * 5), (tip[0] + ux * a - px * 5, tip[1] + uy * a - py * 5)], color, color, CW)
    elif kind in ("triangle_hollow", "inherit", "realize"):
        a = 14.0
        cv.polygon([tip, (tip[0] + ux * a + px * 7, tip[1] + uy * a + py * 7), (tip[0] + ux * a - px * 7, tip[1] + uy * a - py * 7)], "#ffffff", color, CW)
    elif kind == "diamond_filled" or kind == "compose":
        a = 18.0
        cv.polygon([tip, (tip[0] + ux * a / 2 + px * 5, tip[1] + uy * a / 2 + py * 5), (tip[0] + ux * a, tip[1] + uy * a),
                    (tip[0] + ux * a / 2 - px * 5, tip[1] + uy * a / 2 - py * 5)], color, color, LW)
    elif kind == "diamond_hollow" or kind == "aggregate":
        a = 18.0
        cv.polygon([tip, (tip[0] + ux * a / 2 + px * 5, tip[1] + uy * a / 2 + py * 5), (tip[0] + ux * a, tip[1] + uy * a),
                    (tip[0] + ux * a / 2 - px * 5, tip[1] + uy * a / 2 - py * 5)], "#ffffff", color, LW)
    elif kind in ("many", "zero_many"):               # crow's foot
        a = 13.0
        base = (tip[0] + ux * a, tip[1] + uy * a)
        cv.line(base, (tip[0] + px * 7, tip[1] + py * 7), color, CW)
        cv.line(base, (tip[0] - px * 7, tip[1] - py * 7), color, CW)
        cv.line(base, tip, color, CW)
        if kind == "zero_many":
            c = (tip[0] + ux * (a + 7), tip[1] + uy * (a + 7))
            cv.ellipse(c[0], c[1], 4.5, 4.5, "#ffffff", color, CW)
    elif kind in ("one", "zero_one"):
        for d in (9.0, 14.0) if kind == "one" else (9.0,):
            c = (tip[0] + ux * d, tip[1] + uy * d)
            cv.line((c[0] + px * 6, c[1] + py * 6), (c[0] - px * 6, c[1] - py * 6), color, CW)
        if kind == "zero_one":
            c = (tip[0] + ux * 17, tip[1] + uy * 17)
            cv.ellipse(c[0], c[1], 4.5, 4.5, "#ffffff", color, CW)


_STYLE = {            # kind -> (dash, dst decoration)
    "dependency": ((7, 5), "arrow_open"), "inherit": (None, "inherit"), "realize": ((7, 5), "inherit"),
    "assoc": (None, "arrow_open"), "flow": (None, "flow"), "fk": (None, ""), "compose": (None, ""),
    "aggregate": (None, ""), "link": (None, ""),
}


def draw_edge(cv, e: Edge, label: bool = True) -> None:
    pts = e.points
    if len(pts) < 2:
        return
    dash, dec = _STYLE.get(e.kind, (None, "arrow_open"))
    cv.polyline(pts, INK, CW, dash)
    if e.kind in ("compose", "aggregate"):
        _decor(cv, e.kind, pts[0], pts[1])
    if e.dst_end:
        _decor(cv, e.dst_end, pts[-1], pts[-2])
    elif dec:
        _decor(cv, dec, pts[-1], pts[-2])
    if e.src_end:
        _decor(cv, e.src_end, pts[0], pts[1])
    if label and e.label:
        draw_edge_label(cv, e)


def draw_edge_label(cv, e: Edge) -> None:
    """Labels go on top of nodes and lines (white backing), so a short segment can never hide them."""
    pts = e.points
    if len(pts) < 2 or not e.label:
        return
    mx, my, horizontal = e.label_at or router.label_spot(pts)
    lines = router.wrap_label(e.label)
    w = e.label_w or max(text_width(ln, BASE - 2) for ln in lines) + 8
    h = e.label_h or 14 * len(lines) + 2
    if horizontal:                       # stacked above the line, never on it
        cv.rect(mx - w / 2, my - 4 - h, w, h, "#ffffff", "none", 0)
        yy = my - 6 - (len(lines) - 1) * 14
        for ln in lines:
            cv.text(mx, yy, ln, BASE - 2, INK, "middle")
            yy += 14
    else:                                # stacked to the right of a vertical run
        cv.rect(mx + 5, my - h / 2, w, h, "#ffffff", "none", 0)
        yy = my - (len(lines) - 1) * 7
        for ln in lines:
            cv.text(mx + 8, yy, ln, BASE - 2, INK, "start")
            yy += 14


def draw_group(cv, grp) -> None:
    """System boundary: a plain thin rectangle with its name in the top-left corner."""
    if grp.w <= 0 or grp.h <= 0:
        return
    cv.rect(grp.x, grp.y, grp.w, grp.h, "none", BORDER, LW)
    if grp.label:
        cv.text(grp.x + 12, grp.y + 15, grp.label, BASE, INK, "start", bold=True)


def draw_graph(cv, g: Graph) -> None:
    for grp in getattr(g, "groups", []):
        draw_group(cv, grp)
    for e in g.edges:
        draw_edge(cv, e, label=False)
    for n in g.nodes:
        draw_node(cv, n)
    for e in g.edges:
        draw_edge_label(cv, e)
