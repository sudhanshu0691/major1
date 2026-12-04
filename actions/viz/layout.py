"""Layered (Sugiyama-style) layout: layers by longest path, dummy nodes for long edges,
barycentre ordering, coordinate assignment, border-clipped edge routing, and a lint pass."""
from __future__ import annotations

from collections import defaultdict

from actions.viz import router
from actions.viz.canvas import text_width
from actions.viz.model import Edge, Graph, Node

BASE = 13.0                # base font size (layout px)
PAD = 10.0
GAP_X = 60.0               # horizontal separation between nodes (rules: 60-100 px)
GAP_Y = 72.0               # vertical separation between layers (rules: 50-80 px)
MARGIN = 30.0              # canvas margin (rules: >= 30 px)
LINE_H = 18.0
_EPS = 0.6


def node_lines(n: Node) -> tuple[list[tuple[str, bool, bool]], list[list[tuple[str, bool]]]]:
    """(header lines [(text, bold, italic)], sections [[(text, mono)]])"""
    head: list[tuple[str, bool, bool]] = []
    if n.stereotype:
        head.append((f"«{n.stereotype}»", False, False))
    for ln in str(n.label).split("\n"):
        head.append((ln, True, False))
    sections = [[(t, True) for t in sec] for sec in n.sections]
    return head, sections


def measure(n: Node) -> None:
    head, sections = node_lines(n)
    k = n.kind
    if n.dummy:
        n.w = n.h = 1.0
        return
    wtxt = max([text_width(t, BASE, b) for t, b, _ in head] + [text_width(t, BASE - 1, False, True) for sec in sections for t, _ in sec] + [30.0])
    hh = len(head) * LINE_H + PAD
    if k in ("class", "entity"):
        h = hh + sum((max(1, len(sec)) * (LINE_H - 2) + PAD) for sec in sections) if sections else hh + PAD
        n.w, n.h = wtxt + 2 * PAD, max(h, 40.0)
        if k == "class" and len(sections) < 2:
            n.h += (LINE_H - 2 + PAD) * (2 - len(sections))
    elif k == "decision":
        n.w, n.h = (wtxt + 2 * PAD) * 1.9, max(76.0, hh * 2.3)
    elif k == "usecase":
        n.w, n.h = max(120.0, wtxt + 3 * PAD), max(60.0, len(head) * LINE_H + 2.2 * PAD)
    elif k == "state":
        n.w, n.h = max(110.0, wtxt + 2.6 * PAD), max(52.0, len(head) * LINE_H + 2 * PAD)
    elif k in ("initial", "final_activity", "final_flow"):
        n.w = n.h = 26.0
    elif k == "choice":
        n.w, n.h = 36.0, 32.0
    elif k == "bar":
        n.w, n.h = 150.0, 10.0
    elif k == "datastore":
        n.w, n.h = max(130.0, wtxt + 3 * PAD), max(44.0, hh + PAD)
    elif k == "process_circle":
        n.w, n.h = max(120.0, wtxt + 3 * PAD), max(120.0, len(head) * LINE_H + 2.4 * PAD)
    elif k == "entity_ext":
        n.w, n.h = max(120.0, wtxt + 2.4 * PAD), max(52.0, hh + PAD)
    elif k in ("terminator", "process", "predefined", "document", "io", "connector"):
        n.w, n.h = wtxt + 2.6 * PAD + (16 if k == "predefined" else 0), max(44.0, hh + PAD)
        if k == "connector":
            n.w = n.h = 36.0
    elif k == "package":
        n.w, n.h = max(wtxt + 2 * PAD, 110.0), hh + PAD + 18
    elif k == "db":
        n.w, n.h = wtxt + 2 * PAD, hh + 2 * PAD + 14
    elif k == "actor":
        n.w, n.h = max(wtxt, 40.0), hh + 56
    else:  # box / C4 container
        extra = sum(len(sec) * (LINE_H - 2) for sec in sections) + (PAD if sections else 0)
        n.w, n.h = wtxt + 2.5 * PAD, hh + extra + PAD


def _break_cycles(nodes: list[Node], edges: list[Edge]) -> set[int]:
    adj = defaultdict(list)
    for i, e in enumerate(edges):
        adj[e.src].append((e.dst, i))
    state: dict[str, int] = {}
    rev: set[int] = set()
    for root in [n.id for n in nodes]:
        if state.get(root):
            continue
        stack = [(root, iter(adj[root]))]
        state[root] = 1
        while stack:
            u, it = stack[-1]
            for v, i in it:
                if state.get(v) == 1:
                    rev.add(i)
                elif not state.get(v):
                    state[v] = 1
                    stack.append((v, iter(adj[v])))
                    break
            else:
                state[u] = 2
                stack.pop()
    return rev


def layout(g: Graph) -> tuple[float, float]:
    """Fills x,y,w,h on nodes and `points` on edges. Returns (width, height) of the content."""
    for n in g.nodes:
        measure(n)
    ids = {n.id: n for n in g.nodes}
    edges = [e for e in g.edges if e.src in ids and e.dst in ids and e.src != e.dst]
    used = {e.src for e in edges} | {e.dst for e in edges}
    iso = [n for n in g.nodes if n.id not in used] if len(used) >= 2 else []
    nodes = [n for n in g.nodes if n not in iso] if iso else list(g.nodes)
    rev = _break_cycles(nodes, edges)
    # effective (acyclic) direction of every edge
    eff = [(e.dst, e.src) if i in rev else (e.src, e.dst) for i, e in enumerate(edges)]

    # --- layering: longest path ---
    preds = defaultdict(list)
    for a, b in eff:
        preds[b].append(a)
    layer: dict[str, int] = {}

    def depth(u: str, seen=()) -> int:
        if u in layer:
            return layer[u]
        layer[u] = 0
        layer[u] = 1 + max((depth(p) for p in preds[u]), default=-1)
        return layer[u]
    for n in nodes:
        depth(n.id)
    for n in nodes:
        n.layer = layer[n.id]

    # --- dummy nodes for edges spanning > 1 layer ---
    chains: list[list[str]] = []
    allnodes = list(nodes)
    for i, (a, b) in enumerate(eff):
        la, lb = layer[a], layer[b]
        chain = [a]
        for k in range(la + 1, lb):
            d = Node(f"_d{i}_{k}", "", "box", dummy=True)
            d.layer = k
            d.w = d.h = 1.0
            allnodes.append(d)
            ids[d.id] = d
            chain.append(d.id)
        chain.append(b)
        chains.append(chain)

    layers: dict[int, list[Node]] = defaultdict(list)
    for n in allnodes:
        layers[n.layer].append(n)
    nbrs = defaultdict(list)
    for ch in chains:
        for u, v in zip(ch, ch[1:]):
            nbrs[u].append(v)
            nbrs[v].append(u)

    order = {n.id: i for L in layers.values() for i, n in enumerate(L)}
    top = max(layers) if layers else 0
    for _ in range(6):                                    # barycentre sweeps (down, then up)
        for rng in (range(1, top + 1), range(top - 1, -1, -1)):
            for li in rng:
                prev = li - 1 if rng.step == 1 else li + 1
                def bary(n: Node) -> float:
                    ns = [order[m] for m in nbrs[n.id] if ids[m].layer == prev]
                    return sum(ns) / len(ns) if ns else order[n.id]
                layers[li].sort(key=bary)
                for i, n in enumerate(layers[li]):
                    order[n.id] = i

    TB = g.direction == "TB"
    main_gap, cross_gap = (GAP_Y, GAP_X) if TB else (GAP_X * 1.6, GAP_Y * 0.85)
    # --- coordinates: stack layers along main axis, spread along cross axis ---
    sizes = {li: (max(((n.h if TB else n.w) for n in L), default=0)) for li, L in layers.items()}
    pos_main, acc = {}, 0.0
    for li in range(top + 1):
        pos_main[li] = acc
        acc += sizes.get(li, 0) + main_gap
    cross: dict[str, float] = {}
    for li in range(top + 1):
        x = 0.0
        for n in layers[li]:
            ext = (n.w if TB else n.h)
            cross[n.id] = x + ext / 2
            x += ext + (cross_gap if not n.dummy else cross_gap * 0.35)
    for _ in range(4):                                    # pull nodes toward neighbours, keep order + spacing
        for li in list(range(top + 1)) + list(range(top, -1, -1)):
            L = layers[li]
            want = {}
            for n in L:
                ns = [cross[m] for m in nbrs[n.id]]
                want[n.id] = sum(ns) / len(ns) if ns else cross[n.id]
            x_prev = -1e9
            for n in L:
                ext = (n.w if TB else n.h)
                gap = cross_gap if not n.dummy else cross_gap * 0.35
                lo = x_prev + gap + ext / 2 if x_prev > -1e8 else -1e9
                cross[n.id] = max(want[n.id], lo)
                x_prev = cross[n.id] + ext / 2
            if L:                                         # stop rightward drift: re-centre the layer on where it wanted to be
                shift = sum(want[n.id] - cross[n.id] for n in L) / len(L)
                for n in L:
                    cross[n.id] += shift
    # normalise so everything starts at margin
    lo_c = min(cross[n.id] - (n.w if TB else n.h) / 2 for n in allnodes)
    for n in allnodes:
        c = cross[n.id] - lo_c + MARGIN
        m = pos_main[n.layer] + (sizes[n.layer] - (n.h if TB else n.w)) / 2 + MARGIN
        if TB:
            n.x, n.y = c - n.w / 2, m
        else:
            n.x, n.y = m, c - n.h / 2

    # --- edge routing: orthogonal only, anchored on node borders, bends in the layer gaps ---
    # port slots: edges on the same node side are spread out, opposite flows get parallel lines
    slots: dict[tuple[str, str], list[int]] = defaultdict(list)
    ends: list[tuple[str, str]] = []
    for i, (e, ch) in enumerate(zip(edges, chains)):
        a, b = ids[e.src], ids[e.dst]
        sa = router.side(a, (ids[ch[1]].cx, ids[ch[1]].cy), TB)
        sb = router.side(b, (ids[ch[-2]].cx, ids[ch[-2]].cy), TB)
        ends.append((sa, sb))
        slots[(a.id, sa)].append(i)
        slots[(b.id, sb)].append(i)
    offsets: dict[int, float] = defaultdict(float)
    for (nid, s), idxs in slots.items():
        uniq = sorted(set(idxs))
        for k, i in enumerate(uniq):
            offsets[i] += (k - (len(uniq) - 1) / 2) * 16
    pairs: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, e in enumerate(edges):
        pairs[tuple(sorted((e.src, e.dst)))].append(i)
    for idxs in pairs.values():                                   # a->b and b->a never share a line
        if len(idxs) > 1:
            for k, i in enumerate(sorted(idxs)):
                offsets[i] += (k - (len(idxs) - 1) / 2) * 16
    for i, (e, ch, flip) in enumerate(zip(edges, chains, [i in rev for i in range(len(edges))])):
        chain = [ids[c] for c in ch]
        a, b = chain[0], chain[-1]
        off = offsets.get(i, 0.0)
        p0, d0 = router.port(a, (chain[1].cx, chain[1].cy), TB, off)
        p1, d1 = router.port(b, (chain[-2].cx, chain[-2].cy), TB, off)
        near = abs(p0[0] - p1[0]) <= 6.0 if TB else abs(p0[1] - p1[1]) <= 6.0
        if near:
            # nearly aligned ports: use one line instead of a 3 px zig-zag
            if TB:
                lo, hi = max(a.x + 4, b.x + 4), min(a.x + a.w - 4, b.x + b.w - 4)
                if lo <= hi:
                    x = min(max((p0[0] + p1[0]) / 2, lo), hi)
                    p0, p1 = (x, p0[1]), (x, p1[1])
            else:
                lo, hi = max(a.y + 4, b.y + 4), min(a.y + a.h - 4, b.y + b.h - 4)
                if lo <= hi:
                    y = min(max((p0[1] + p1[1]) / 2, lo), hi)
                    p0, p1 = (p0[0], y), (p1[0], y)
        pts = router.route(chain, vertical=TB, start=(p0, d0), end=(p1, d1))
        if flip:
            pts.reverse()
        e.points = pts
    W = max(n.x + n.w for n in allnodes) + MARGIN
    H = max(n.y + n.h for n in allnodes) + MARGIN
    if iso:                                               # unconnected nodes: a tidy grid under the diagram
        row_w = max(W, 900.0)
        x = MARGIN
        row_h = 0.0
        y = H + 10
        for n in sorted(iso, key=lambda n: n.label):
            if x + n.w > row_w and x > MARGIN:
                x, y, row_h = MARGIN, y + row_h + 40, 0.0
            n.x, n.y = x, y
            x += n.w + GAP_X
            row_h = max(row_h, n.h)
            W = max(W, x)
        H = y + row_h + MARGIN
    for grp in g.groups:                                  # labelled boundaries behind their members
        members = [ids[m] for m in grp.members if m in ids and not ids[m].dummy]
        if not members:
            continue
        x0 = min(n.x for n in members) - 26
        y0 = min(n.y for n in members) - 40
        x1 = max(n.x + n.w for n in members) + 26
        y1 = max(n.y + n.h for n in members) + 26
        grp.x, grp.y, grp.w, grp.h = x0, y0, x1 - x0, y1 - y0
        W, H = max(W, x1 + MARGIN), max(H, y1 + MARGIN)
    boxes = []                                            # edge labels: never on a node, always inside the canvas
    real = [n for n in g.nodes if not n.dummy]
    for e in g.edges:
        if not e.label or len(e.points) < 2:
            continue
        p, q, horizontal = router.label_segment(e.points)
        lines = router.wrap_label(e.label)
        e.label_w = max(text_width(ln, BASE - 2) for ln in lines) + 8
        e.label_h = 14 * len(lines) + 2
        chosen = None
        for t in (0.5, 0.3, 0.7, 0.15, 0.85):
            mx = p[0] + (q[0] - p[0]) * t
            my = p[1] + (q[1] - p[1]) * t
            box = _label_box(mx, my, horizontal, e.label_w, e.label_h)
            if not any(_box_hits_node(box, n) for n in real):
                chosen = (mx, my, horizontal)
                break
        if chosen is None:                                # no room on the line: lift the label clear of the boxes
            for lift in (0, 14, 28, 42, 60, 80):
                mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2 - lift
                if not any(_box_hits_node(_label_box(mx, my, True, e.label_w, e.label_h), n) for n in real):
                    chosen = (mx, my, True)
                    break
            if chosen is None:
                chosen = ((p[0] + q[0]) / 2, min(n.y for n in real) - 10, True)
        e.label_at = chosen
        boxes.append(_label_box(e.label_at[0], e.label_at[1], e.label_at[2], e.label_w, e.label_h))
    if boxes:
        lo_x = min(b[0] for b in boxes)
        lo_y = min(b[1] for b in boxes)
        hi_x = max(b[2] for b in boxes)
        hi_y = max(b[3] for b in boxes)
        dx = MARGIN - lo_x if lo_x < 0 else 0.0
        dy = MARGIN - lo_y if lo_y < 0 else 0.0
        if dx or dy:
            for n in g.nodes:
                n.x, n.y = n.x + dx, n.y + dy
            for e in g.edges:
                e.points = [(x + dx, y + dy) for x, y in e.points]
                if e.label_at:
                    e.label_at = (e.label_at[0] + dx, e.label_at[1] + dy, e.label_at[2])
            for grp in g.groups:
                grp.x, grp.y = grp.x + dx, grp.y + dy
            W, H = W + dx, H + dy
            hi_x, hi_y = hi_x + dx, hi_y + dy
        W, H = max(W, hi_x + 10), max(H, hi_y + 10)
    return W, H


def _label_box(x: float, y: float, horizontal: bool, w: float, h: float = 16.0) -> tuple[float, float, float, float]:
    return ((x - w / 2, y - 4 - h, x + w / 2, y - 4) if horizontal
            else (x + 5, y - h / 2, x + 5 + w, y + h / 2))


def _box_hits_node(box, n: Node, pad: float = 2.0) -> bool:
    return (box[0] < n.x + n.w + pad and n.x - pad < box[2]
            and box[1] < n.y + n.h + pad and n.y - pad < box[3])


def _on_border(p: tuple[float, float], n: Node, tol: float = 2.0) -> bool:
    """True when `p` sits on (or within `tol` of) n's rectangle border."""
    inside = (n.x - tol <= p[0] <= n.x + n.w + tol) and (n.y - tol <= p[1] <= n.y + n.h + tol)
    if not inside:
        return False
    return (min(abs(p[0] - n.x), abs(p[0] - (n.x + n.w))) <= tol
            or min(abs(p[1] - n.y), abs(p[1] - (n.y + n.h))) <= tol)


def _seg_hits_rect(p, q, n: Node, inset: float = 2.0) -> bool:
    """Does the axis-aligned segment p-q cross the interior of n (border contact is allowed)?"""
    x0, y0, x1, y1 = n.x + inset, n.y + inset, n.x + n.w - inset, n.y + n.h - inset
    if x1 <= x0 or y1 <= y0:
        return False
    if abs(p[1] - q[1]) <= _EPS:                          # horizontal
        if not (y0 < p[1] < y1):
            return False
        lo, hi = sorted((p[0], q[0]))
        return lo < x1 and hi > x0
    if abs(p[0] - q[0]) <= _EPS:                          # vertical
        if not (x0 < p[0] < x1):
            return False
        lo, hi = sorted((p[1], q[1]))
        return lo < y1 and hi > y0
    return False


def lint(g: Graph) -> list[str]:
    """Deterministic quality checks: overlaps, dangling edges, diagonals, connectors through nodes,
    detached connector ends."""
    issues: list[str] = []
    ns = [n for n in g.nodes if not n.dummy]
    for i, a in enumerate(ns):
        for b in ns[i + 1:]:
            if a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h:
                issues.append(f"overlap: {a.id} and {b.id}")
    ids = {n.id: n for n in ns}
    for e in g.edges:
        if e.src not in ids or e.dst not in ids:
            issues.append(f"dangling edge {e.src}->{e.dst}")
            continue
        pts = e.points
        if len(pts) < 2:
            issues.append(f"unrouted edge {e.src}->{e.dst}")
            continue
        if any(abs(p[0] - q[0]) > _EPS and abs(p[1] - q[1]) > _EPS for p, q in zip(pts, pts[1:])):
            issues.append(f"non-orthogonal segment on {e.src}->{e.dst}")
        a, b = ids[e.src], ids[e.dst]
        for n in ns:
            if n.id in (e.src, e.dst):
                continue
            if any(_seg_hits_rect(p, q, n) for p, q in zip(pts, pts[1:])):
                issues.append(f"connector {e.src}->{e.dst} crosses {n.id}")
        if e.label_at and any(_box_hits_node(_label_box(*e.label_at, e.label_w, e.label_h), n) for n in ns):
            issues.append(f"edge label over a node on {e.src}->{e.dst}")
        if not (_on_border(pts[0], a) or _on_border(pts[0], b)):
            issues.append(f"detached connector end on {e.src}->{e.dst}")
        if not (_on_border(pts[-1], a) or _on_border(pts[-1], b)):
            issues.append(f"detached arrowhead on {e.src}->{e.dst}")
    return issues
