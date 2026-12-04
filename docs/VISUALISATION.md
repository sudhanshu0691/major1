# Diagrams and drawings

Ask: "is folder ka diagram bana do" + the path. Tool: `visualize` (actions/visualize.py; implementation in actions/viz/). No Java or Graphviz needed (Pillow + ezdxf only).

## Drawing rules the engine enforces

| Rule | How it is enforced |
| --- | --- |
| White sheet (#FFFFFF), flat 2D style | `sheet._export_plain` draws on a plain white canvas; no gradients, shadows or 3D |
| Node fill #EDF4F8, secondary white, class header #E4EEF6 | `shapes.py` palette (`NODE_FILL`, `CARD_FILL`, `HEAD_FILL`) |
| Thin borders (1.1 px), black text, Arial/Calibri | `shapes.LW`, `canvas.font` order (arial → calibri → segoe → dejavu) |
| Orthogonal connectors only, minimum bends, ports on node borders | `router.py` (Manhattan routing through the layer gaps) |
| No connector through a node, no diagonals, no detached arrowheads | `layout.lint` checks all of them and reports them as problems |
| No title / watermark / heading inside the figure | default export is a clean canvas; `frame=true` adds the ISO 5457 sheet with the ISO 7200 title block |
| 300 dpi PNG, vector SVG, printable PDF | `sheet._png_scale` + `export` (PDF keeps the 300 dpi raster) |
| Grid layout: 30 px margin, 60-100 px horizontal, 50-80 px vertical gaps | `layout.MARGIN`, `GAP_X`, `GAP_Y` |

The tool says DONE only when every file exists **and** `lint` found no overlap, diagonal segment, connector crossing a node or detached endpoint.

| Request | Output | Standard / notation |
| --- | --- | --- |
| diagram (auto) | component, package, module, class, ERD (only what the project has) | UML 2.5 (ISO/IEC 19505), C4 model, crow's foot ERD |
| flowchart | from a spec, or from a Python function | ISO 5807 symbols |
| sequence | from a spec | UML 2.5 |
| usecase | from a spec | UML 2.5 use case diagram: actors, use cases, system boundary, association / «include» / «extend» / generalisation |
| activity | from a spec | UML 2.5 activity diagram: initial node, actions, decisions/merges, fork/join bars, activity final |
| state | from a spec | UML 2.5 state machine: initial state, states, choice, final state |
| dfd | from a spec, `level` 0 or 1 | Yourdon-DeMarco data flow diagram: external entities, numbered processes, data stores, labelled flows |
| drawing | 2D drawing from a spec: lines, rects, circles, arcs, polylines, text, dimensions | ISO 5457 sheet, ISO 7200 title block, ISO 128 line types, ISO 129 dimensioning, ISO 3098 lettering |

Files: SVG + PNG + PDF (+ DXF for drawings) in `data/visualisations/`. Pass `frame=true` for the ISO sheet; the default is the clean academic figure.

## Specs for the UML / DFD actions

```json
{"action": "usecase", "spec": {"title": "Library", "system": "Library System",
  "actors": ["Member", "Librarian"],
  "use_cases": [{"id": "borrow", "name": "Borrow book"}, {"id": "login", "name": "Log in"}],
  "links": [{"from": "Member", "to": "borrow"},
            {"from": "borrow", "to": "login", "kind": "include"}]}}
```

- `usecase.links[].kind`: `assoc` (solid line, no arrowhead - UML associations between actor and use case), `include`, `extend`, `generalize`. Actors sit outside the `system` boundary, use cases inside it.
- `activity.nodes[].type`: `start`, `action`, `decision`, `merge`, `fork`, `join`, `end` (`flowfinal` for a flow final). `edges[].label` carries guards such as `[yes]`.
- `state.nodes[].type`: `start`, `state`, `choice`, `end`; `edges[].label` is `event [guard] / action`.
- `dfd`: `level` `0` (context diagram: one process circle, entities around it) or `1` (numbered processes, data stores). `flows[].label` is the data name. A flow between two entities, or between two stores, is rejected - data must pass through a process.

All four use the same layout, orthogonal router, palette, lint and 300 dpi export as the project diagrams.

Reads: Python (ast), JS/TS and Java (imports, classes), `.sql` files and SQLite databases (tables, foreign keys), ORM-style models.

Not supported yet: deployment, component-internal and network diagrams, BPMN, DFD level 2 (detailed data dictionary), 3D.
The sheet values follow common ISO practice - check them against your organisation's standard. A drawing made from a description must be checked by a responsible person.
