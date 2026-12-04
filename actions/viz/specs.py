"""Spec-driven diagram types on the shared engine: UML use case, UML activity, UML state machine and
Yourdon-DeMarco data flow diagrams (context level 0 and level 1).

Every builder returns the neutral `Graph` model, so layout, orthogonal routing, palette, validation and
export are exactly the same as for the project diagrams.
"""
from __future__ import annotations

from actions.viz.model import Edge, Graph, Group, Node


def _wrap(t: str, width: int = 22, max_lines: int = 6) -> str:
    out: list[str] = []
    line = ""
    for w in str(t).split():
        if len(line) + len(w) + 1 > width and line:
            out.append(line)
            line = w
        else:
            line = f"{line} {w}".strip()
    out.append(line)
    return "\n".join(out[:max_lines])


def _items(spec: dict, *keys) -> list:
    for k in keys:
        v = spec.get(k)
        if v:
            return v
    return []


def _name(item, default: str) -> str:
    if isinstance(item, dict):
        return str(item.get("name") or item.get("text") or default)
    return str(item)


# ----------------------------------------------------------------------------- use case
_UC_LINKS = {"assoc": ("link", ""), "association": ("link", ""), "link": ("link", ""),
             "include": ("dependency", "«include»"), "extend": ("dependency", "«extend»"),
             "generalize": ("inherit", ""), "generalise": ("inherit", ""),
             "generalization": ("inherit", ""), "inherit": ("inherit", "")}


def use_case_from_spec(spec: dict) -> Graph:
    g = Graph(str(spec.get("title") or "Use case diagram"),
              "UML 2.5 (ISO/IEC 19505) - Use case diagram", direction="LR")
    g.legend = [("actor", "actor"), ("usecase", "use case"), ("link", "association"),
                ("dependency", "«include» / «extend»"), ("inherit", "generalisation")]
    ids: set[str] = set()
    for a in _items(spec, "actors"):
        name = _name(a, "").strip()
        if not name:
            continue
        aid = "actor:" + name
        if aid in ids:
            continue
        ids.add(aid)
        g.nodes.append(Node(aid, _wrap(name, 14), "actor"))
    inside: list[str] = []
    for i, uc in enumerate(_items(spec, "use_cases", "usecases", "cases")):
        uid = str((uc.get("id") if isinstance(uc, dict) else "") or f"uc{i + 1}")
        if uid in ids:
            continue
        ids.add(uid)
        inside.append(uid)
        g.nodes.append(Node(uid, _wrap(_name(uc, uid)), "usecase"))
    if not inside:
        raise ValueError("use_case spec needs at least one use case")
    if spec.get("system"):
        g.groups.append(Group(str(spec["system"]), inside))
    for raw in _items(spec, "links", "relations", "associations"):
        a = _endpoint(str(raw.get("from", "")), ids)
        b = _endpoint(str(raw.get("to", "")), ids)
        kind_name = str(raw.get("kind", raw.get("type", "assoc"))).lower()
        if kind_name not in _UC_LINKS:
            raise ValueError(f"unknown use case link kind '{kind_name}'")
        kind, label = _UC_LINKS[kind_name]
        g.edges.append(Edge(a, b, kind, label))
    return g


def _endpoint(raw: str, ids: set[str]) -> str:
    raw = raw.strip()
    if raw in ids:
        return raw
    if "actor:" + raw in ids:
        return "actor:" + raw
    raise ValueError(f"unknown diagram element '{raw}'")


# ----------------------------------------------------------------------------- activity
_ACTIVITY_TYPES = {"start": "initial", "initial": "initial", "action": "process", "activity": "process",
                   "process": "process", "decision": "decision", "merge": "decision", "fork": "bar",
                   "join": "bar", "end": "final_activity", "final": "final_activity",
                   "flowfinal": "final_flow", "flow_final": "final_flow"}
_ACTIVITY_LEGEND = [("initial", "initial node"), ("process", "action"), ("decision", "decision / merge"),
                    ("bar", "fork / join"), ("final_activity", "activity final"), ("flow", "control flow")]


def activity_from_spec(spec: dict) -> Graph:
    g = Graph(str(spec.get("title") or "Activity diagram"),
              "UML 2.5 (ISO/IEC 19505) - Activity diagram", legend=_ACTIVITY_LEGEND)
    _node_list(g, spec, _ACTIVITY_TYPES, default="process")
    if not g.nodes:
        raise ValueError("activity spec needs at least one node")
    _flows(g, spec)
    if not any(n.kind == "initial" for n in g.nodes):
        raise ValueError("activity spec needs a start node")
    return g


# ----------------------------------------------------------------------------- state machine
_STATE_TYPES = {"start": "initial", "initial": "initial", "state": "state", "simple": "state",
                "choice": "choice", "end": "final_activity", "final": "final_activity"}
_STATE_LEGEND = [("initial", "initial state"), ("state", "state"), ("choice", "choice"),
                 ("final_activity", "final state"), ("flow", "transition")]


def state_from_spec(spec: dict) -> Graph:
    g = Graph(str(spec.get("title") or "State machine diagram"),
              "UML 2.5 (ISO/IEC 19505) - State machine diagram", legend=_STATE_LEGEND)
    _node_list(g, spec, _STATE_TYPES, default="state")
    if not g.nodes:
        raise ValueError("state spec needs at least one state")
    _flows(g, spec)
    if not any(n.kind == "initial" for n in g.nodes):
        raise ValueError("state spec needs a start node")
    return g


# ----------------------------------------------------------------------------- data flow
_DFD_LEGEND = [("entity_ext", "external entity"), ("process_circle", "process"), ("process", "process"),
               ("datastore", "data store"), ("flow", "data flow")]


def dfd_from_spec(spec: dict) -> Graph:
    try:
        level = int(spec.get("level", 1))
    except (TypeError, ValueError):
        raise ValueError("dfd level must be 0 or 1") from None
    if level not in (0, 1):
        raise ValueError("dfd level must be 0 or 1")
    g = Graph(str(spec.get("title") or f"Data flow diagram - level {level}"),
              f"Yourdon-DeMarco - Data flow diagram level {level}", direction="LR", legend=_DFD_LEGEND)
    for i, e in enumerate(_items(spec, "entities", "external_entities")):
        eid = str((e.get("id") if isinstance(e, dict) else "") or f"E{i + 1}")
        g.nodes.append(Node(eid, _wrap(_name(e, eid), 18), "entity_ext", stereotype="external entity"))
    for i, p in enumerate(_items(spec, "processes", "process")):
        pid = str((p.get("id") if isinstance(p, dict) else "") or f"P{i + 1}")
        number = str((p.get("number") if isinstance(p, dict) else "") or ("0" if level == 0 else f"{i + 1}.0"))
        label = _name(p, pid)
        text = label if level == 0 or label.startswith(number) else f"{number} {label}"
        g.nodes.append(Node(pid, _wrap(text, 20), "process_circle" if level == 0 else "process",
                            stereotype="" if level == 0 else "process"))
    if level == 1:
        for i, s in enumerate(_items(spec, "stores", "data_stores")):
            sid = str((s.get("id") if isinstance(s, dict) else "") or f"D{i + 1}")
            g.nodes.append(Node(sid, _wrap(_name(s, sid), 20), "datastore"))
    if not g.nodes:
        raise ValueError("dfd spec needs at least one process or external entity")
    kinds = {n.id: n.kind for n in g.nodes}
    for f in _items(spec, "flows", "edges"):
        a, b = str(f.get("from", "")), str(f.get("to", ""))
        if a not in kinds or b not in kinds:
            raise ValueError(f"data flow {a} -> {b} names an unknown element")
        ca, cb = _dfd_class(kinds[a]), _dfd_class(kinds[b])
        if ca == cb and ca != "process":                      # rule: data must pass through a process
            raise ValueError(f"data flow {a} -> {b}: {ca} cannot talk to {ca} directly; route it through a process")
        g.edges.append(Edge(a, b, "flow", str(f.get("label") or f.get("name") or "")))
    return g


def _dfd_class(kind: str) -> str:
    return {"entity_ext": "external entity", "datastore": "data store"}.get(kind, "process")


# ----------------------------------------------------------------------------- shared
def _node_list(g: Graph, spec: dict, types: dict, default: str) -> None:
    for i, raw in enumerate(_items(spec, "nodes", "states", "steps")):
        nid = str((raw.get("id") if isinstance(raw, dict) else "") or f"n{i + 1}")
        kind_name = str((raw.get("type") if isinstance(raw, dict) else "") or default).lower().replace(" ", "_")
        if kind_name not in types:
            raise ValueError(f"unknown node type '{kind_name}'")
        label = "" if types[kind_name] in ("initial", "final_activity", "final_flow") else _wrap(_name(raw, nid))
        g.nodes.append(Node(nid, label, types[kind_name]))


def _flows(g: Graph, spec: dict) -> None:
    ids = {n.id for n in g.nodes}
    for f in _items(spec, "edges", "transitions", "flows"):
        a, b = str(f.get("from", "")), str(f.get("to", ""))
        if a not in ids or b not in ids:
            raise ValueError(f"transition {a} -> {b} names an unknown node")
        g.edges.append(Edge(a, b, "flow", str(f.get("label") or f.get("text") or "")))


_BUILDERS = {"usecase": use_case_from_spec, "use_case": use_case_from_spec, "activity": activity_from_spec,
             "state": state_from_spec, "statemachine": state_from_spec, "state_machine": state_from_spec,
             "dfd": dfd_from_spec}


def from_spec(kind: str, spec: dict) -> Graph:
    """Build one of the spec-driven diagram types."""
    key = str(kind).lower().replace("-", "_").strip()
    fn = _BUILDERS.get(key)
    if fn is None:
        raise ValueError(f"unknown spec diagram '{kind}' (use usecase | activity | state | dfd)")
    return fn(spec)
