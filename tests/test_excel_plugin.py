"""Excel plugin: marksheet creation, percentage formulas, and a targeted chart."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpyxl  # noqa: E402
import pytest  # noqa: E402
from plugins.excel.plugin import run, _path  # noqa: E402


@pytest.fixture(autouse=True)
def _allow_tmp_writes(monkeypatch):
    """System TEMP is outside mark's writable roots; the policy itself is tested elsewhere."""
    monkeypatch.setattr("core.permissions.check", lambda path, write=False: (True, ""))

HEADERS = ["Roll", "Name", "Maths", "Science", "English", "Hindi", "Social", "Computer", "Total", "Percentage", "Grade"]


def _rows():
    rows = [HEADERS]
    for i in range(1, 21):
        marks = [60 + (i * 3 + s * 4) % 40 for s in range(6)]
        total = f"=SUM(C{i + 1}:H{i + 1})"
        rows.append([i, f"Student {i}", *marks, total,
                     f"=ROUND(I{i + 1}/600*100,2)",
                     f'=IF(J{i + 1}>=90,"A+",IF(J{i + 1}>=75,"A",IF(J{i + 1}>=60,"B",IF(J{i + 1}>=40,"C","D"))))'])
    return rows


def test_path_supports_desktop_shortcut():
    resolved = _path("desktop/marks.xlsx", create=True)
    assert resolved.name == "marks.xlsx" and resolved.parent.name == "Desktop"


def test_bare_file_name_goes_to_desktop_not_the_project():
    resolved = _path("marks.xlsx", create=True)
    assert resolved.parent.name == "Desktop"
    assert resolved.parent.name != "mark"


def test_policy_guard_resolves_shortcuts_like_the_tool(monkeypatch):
    """The guard must not refuse a path the tool itself writes (desktop/...)."""
    from core import plugin_safety
    seen = {}
    monkeypatch.setattr("core.permissions.check", lambda path, write=False: seen.update(path=path) or (True, ""))
    assert plugin_safety.check_call("excel", {"action": "create", "path": "desktop/marks.xlsx"}) == ""
    assert seen["path"].parent.name == "Desktop"


def test_create_marksheet_then_chart_only_percentage(tmp_path):
    book = tmp_path / "class9.xlsx"
    created = run({"action": "create", "path": str(book), "sheet": "Marksheet", "data": _rows()}, None).to_llm()
    assert created.startswith("[DONE]"), created

    charted = run({"action": "chart", "path": str(book), "sheet": "Marksheet", "chart_type": "bar",
                   "column": "Percentage", "category": "Name", "title": "Class 9 Percentage"}, None).to_llm()
    assert charted.startswith("[DONE]"), charted

    wb = openpyxl.load_workbook(book)
    ws = wb["Marksheet"]
    assert ws.max_row == 21 and ws.max_column == len(HEADERS)
    assert ws["I2"].value == "=SUM(C2:H2)"
    assert ws["J2"].value == "=ROUND(I2/600*100,2)"
    charts = ws._charts
    assert len(charts) == 1
    # exactly the percentage series, not every subject column
    assert len(charts[0].series) == 1
    assert charts[0].title is not None
    wb.close()


def test_set_cells_writes_a_formula_block_in_one_call(tmp_path):
    book = tmp_path / "block.xlsx"
    run({"action": "create", "path": str(book),
         "data": [["Name", "Total", "Percentage"], ["A", 0, 0], ["B", 0, 0]]}, None)
    out = run({"action": "set_cells", "path": str(book), "start": "B2",
               "data": [["=C2+D2", "=ROUND(B2/200*100,2)"], ["=C3+D3", "=ROUND(B3/200*100,2)"]]}, None).to_llm()
    assert out.startswith("[DONE]"), out
    ws = openpyxl.load_workbook(book)["Data"]
    assert ws["B2"].value == "=C2+D2" and ws["C3"].value == "=ROUND(B3/200*100,2)"


def test_create_reports_placeholder_zero_columns(tmp_path):
    out = run({"action": "create", "path": str(tmp_path / "ph.xlsx"),
               "data": [["Name", "Total"], ["A", 0], ["B", 0]]}, None).to_llm()
    assert out.startswith("[DONE]"), out
    assert "placeholder zeros" in out and "Total" in out


def test_chart_stops_at_the_last_data_row_and_skips_summary_rows(tmp_path):
    book = tmp_path / "chart.xlsx"
    rows = [["Name", "Maths", "Percentage"],
            *[[f"S{i}", 50 + i, f"=ROUND({50 + i},2)"] for i in range(1, 6)],
            ["Highest Percentage", "=MAX(C2:C6)"], ["Lowest Percentage", "=MIN(C2:C6)"]]
    run({"action": "create", "path": str(book), "data": rows}, None)
    out = run({"action": "chart", "path": str(book), "chart_type": "bar", "column": "Percentage",
               "category": "Name"}, None).to_llm()
    assert out.startswith("[DONE]"), out
    ws = openpyxl.load_workbook(book).active
    assert ws._charts[0].series[0].val.numRef.f == "'Data'!$C$2:$C$6"


def test_workbook_is_saved_with_recalculate_on_load(tmp_path):
    book = tmp_path / "calc.xlsx"
    run({"action": "create", "path": str(book), "data": [["A", "B"], [1, "=A2*2"]]}, None)
    assert openpyxl.load_workbook(book).calculation.fullCalcOnLoad is True


def test_backups_go_to_the_app_folder_not_beside_the_workbook(tmp_path, monkeypatch):
    from plugins.excel import plugin
    monkeypatch.setattr(plugin, "BACKUP_DIR", tmp_path / "backups")
    book = tmp_path / "doc.xlsx"
    run({"action": "create", "path": str(book), "data": [["A"], [1]]}, None)
    run({"action": "set_cell", "path": str(book), "cell": "A3", "value": "x"}, None)
    assert list(tmp_path.glob("*.backup-*")) == []
    assert len(list((tmp_path / "backups").glob("doc-*.xlsx"))) == 1
