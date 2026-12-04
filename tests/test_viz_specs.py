"""viz specs: UML use case, activity, state machine and Yourdon-DeMarco DFD on the shared engine."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pytest  # noqa: E402

pytest.importorskip("PIL")
from actions.viz import api, specs  # noqa: E402
from actions.viz.layout import layout  # noqa: E402

USE_CASE = {
    "title": "Library system",
    "system": "Library System",
    "actors": ["Member", "Librarian"],
    "use_cases": [{"id": "borrow", "name": "Borrow book"}, {"id": "pay", "name": "Pay fine"},
                  {"id": "login", "name": "Log in"}],
    "links": [{"from": "Member", "to": "borrow"}, {"from": "Member", "to": "pay"},
              {"from": "Librarian", "to": "login"},
              {"from": "borrow", "to": "login", "kind": "include"}],
}

ACTIVITY = {
    "title": "Place order",
    "nodes": [{"id": "s", "type": "start"}, {"id": "check", "type": "action", "text": "Check stock"},
              {"id": "d", "type": "decision", "text": "In stock?"},
              {"id": "ok", "type": "action", "text": "Reserve item"},
              {"id": "no", "type": "action", "text": "Back order"},
              {"id": "f1", "type": "fork"}, {"id": "pay", "type": "action", "text": "Take payment"},
              {"id": "ship", "type": "action", "text": "Arrange delivery"}, {"id": "j1", "type": "join"},
              {"id": "e", "type": "end"}],
    "edges": [{"from": "s", "to": "check"}, {"from": "check", "to": "d"},
              {"from": "d", "to": "ok", "label": "[yes]"}, {"from": "d", "to": "no", "label": "[no]"},
              {"from": "ok", "to": "f1"}, {"from": "no", "to": "f1"},
              {"from": "f1", "to": "pay"}, {"from": "f1", "to": "ship"},
              {"from": "pay", "to": "j1"}, {"from": "ship", "to": "j1"}, {"from": "j1", "to": "e"}],
}

STATE = {
    "title": "Order lifecycle",
    "nodes": [{"id": "s", "type": "start"}, {"id": "new", "type": "state", "text": "New"},
              {"id": "paid", "type": "state", "text": "Paid"}, {"id": "ship", "type": "state", "text": "Shipped"},
              {"id": "e", "type": "end"}],
    "edges": [{"from": "s", "to": "new"},
              {"from": "new", "to": "paid", "label": "pay() [amount ok] / reserve"},
              {"from": "paid", "to": "ship", "label": "dispatch()"},
              {"from": "ship", "to": "e", "label": "delivered"}],
}

DFD0 = {"title": "Library context", "level": 0, "entities": [{"id": "member", "name": "Member"}],
        "processes": [{"id": "sys", "name": "Library System"}],
        "flows": [{"from": "member", "to": "sys", "label": "borrow request"},
                  {"from": "sys", "to": "member", "label": "loan receipt"}]}

DFD1 = {"title": "Library level 1", "level": 1,
        "entities": [{"id": "member", "name": "Member"}],
        "processes": [{"id": "p1", "number": "1.0", "name": "Issue loan"},
                      {"id": "p2", "number": "2.0", "name": "Collect fine"}],
        "stores": [{"id": "d1", "name": "D1 Loans"}],
        "flows": [{"from": "member", "to": "p1", "label": "borrow request"},
                  {"from": "p1", "to": "d1", "label": "loan record"},
                  {"from": "d1", "to": "p2", "label": "overdue list"},
                  {"from": "p2", "to": "member", "label": "fine notice"}]}


def test_use_case_has_actors_outside_boundary():
    g = specs.use_case_from_spec(USE_CASE)
    assert [n.kind for n in g.nodes].count("actor") == 2
    assert [n.kind for n in g.nodes].count("usecase") == 3
    assert g.groups and set(g.groups[0].members) == {"borrow", "pay", "login"}
    kinds = {(e.src, e.dst): e.kind for e in g.edges}
    assert kinds[("actor:Member", "borrow")] == "link"           # association, no arrowhead
    assert kinds[("borrow", "login")] == "dependency"            # «include»
    W, H = layout(g)
    grp = g.groups[0]
    assert grp.x > 0 and grp.x + grp.w <= W and grp.y + grp.h <= H


def test_activity_and_state_build():
    a = specs.activity_from_spec(ACTIVITY)
    assert [n.kind for n in a.nodes].count("initial") == 1
    assert [n.kind for n in a.nodes].count("bar") == 2
    assert [n.kind for n in a.nodes].count("final_activity") == 1
    s = specs.state_from_spec(STATE)
    assert [n.kind for n in s.nodes].count("state") == 3
    with pytest.raises(ValueError):
        specs.activity_from_spec({"nodes": [{"id": "x", "type": "action"}], "edges": []})


def test_dfd_levels_and_forbidden_flows():
    g0 = specs.dfd_from_spec(DFD0)
    assert {n.kind for n in g0.nodes} == {"entity_ext", "process_circle"}
    g1 = specs.dfd_from_spec(DFD1)
    assert {n.kind for n in g1.nodes} == {"entity_ext", "process", "datastore"}
    with pytest.raises(ValueError):
        specs.dfd_from_spec({"level": 1, "entities": [{"id": "a"}, {"id": "b"}],
                             "processes": [{"id": "p"}],
                             "flows": [{"from": "a", "to": "b", "label": "raw"}]})   # entity -> entity
    with pytest.raises(ValueError):
        specs.dfd_from_spec({"level": 1, "processes": [{"id": "p"}],
                             "stores": [{"id": "d1"}, {"id": "d2"}],
                             "flows": [{"from": "d1", "to": "d2"}]})                # store -> store
    with pytest.raises(ValueError):
        specs.dfd_from_spec({"level": 3, "processes": [{"id": "p"}]})


@pytest.mark.parametrize("spec", [USE_CASE, ACTIVITY, STATE, DFD0, DFD1])
def test_spec_diagrams_render_clean(tmp_path, spec):
    kind = "dfd" if "level" in spec else ("usecase" if "use_cases" in spec else
                                          ("activity" if spec is ACTIVITY else "state"))
    g = specs.from_spec(kind, spec)
    res = api.render_graph(g, tmp_path, "d")
    assert res["issues"] == [], (kind, res["issues"])
    for ext in ("svg", "png", "pdf"):
        assert Path(res[ext]).stat().st_size > 1000
    svg = Path(res["svg"]).read_text()
    assert "<path" not in svg
    assert "TITLE" not in svg


def test_tool_action_renders_spec_diagram(tmp_path, monkeypatch):
    from actions import visualize
    monkeypatch.setattr(visualize, "VIZ_DIR", tmp_path)           # keep the run inside tmp
    import json
    r = visualize.visualize({"action": "dfd", "spec": json.dumps(DFD0)})
    assert r.status == "DONE", r
    assert list(tmp_path.glob("diagrams/*.png"))
