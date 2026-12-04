"""Single, verified Excel workbook capability for MARK.

Uses openpyxl for native .xlsx/.xlsm edits, with atomic replacement and a
timestamped backup before modifying an existing workbook. Formula calculation
is intentionally delegated to an installed spreadsheet engine; openpyxl stores
formulas but does not evaluate them.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from core.result import done, failed

NAME = "excel"
DESCRIPTION = "Create, inspect, edit, format, analyze, chart, and verify Excel workbooks."
METADATA = {
    "version": "2.0.0",
    "capabilities": ["excel", "xlsx", "workbook", "formula", "spreadsheet", "chart", "data-analysis"],
    "permissions": [],
    "timeout": 90,
}
DECLARATION = {
    "name": NAME,
    "description": (
        "Excel workbook tool. Actions: inspect, profile, create, append, set_cell, set_cells, "
        "formula, format, sort, remove_duplicates, summary, chart, recalculate. "
        "Use set_cells to write a block of values or formulas in ONE call (start cell + data rows). "
        "Never leave computed columns as placeholder zeros: pass formulas in the data itself, e.g. "
        "\"Total\": \"=SUM(C2:H2)\" and \"Percentage\": \"=ROUND(I2/600*100,2)\", filling every row in one call. "
        "recalculate refreshes and saves formula values with the installed Microsoft Excel "
        "on Windows (LibreOffice via engine='soffice' elsewhere). "
        "Use one action per call. Existing workbooks are backed up before edits. "
        "path accepts the same shortcuts as file_controller (desktop, downloads, documents, "
        "e.g. 'desktop/marksheet.xlsx') or a full path; the MARK project folder and Windows "
        "system folders are refused, so never save a new workbook without a folder."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "inspect | profile | create | append | set_cell | formula | format | sort | remove_duplicates | summary | chart | recalculate"},
            "path": {"type": "STRING", "description": "Workbook path (.xlsx/.xlsm); shortcuts desktop, downloads, documents are resolved, e.g. desktop/marksheet.xlsx"},
            "sheet": {"type": "STRING", "description": "Worksheet name; defaults to the active sheet"},
            "data": {"type": "ARRAY", "items": {}, "description": "Rows as arrays; first row is headers for create, or the block for set_cells/append"},
            "cell": {"type": "STRING", "description": "Cell reference, such as B4"},
            "start": {"type": "STRING", "description": "set_cells: first cell of the block, such as I2"},
            "value": {"type": "STRING", "description": "Cell value or formula text"},
            "column": {"type": "STRING", "description": "Header name or 1-based column number"},
            "category": {"type": "STRING", "description": "chart: header or column holding the labels (default: first column)"},
            "series": {"type": "ARRAY", "items": {}, "description": "chart: headers or columns to plot (default: every column after the first)"},
            "order": {"type": "STRING", "description": "ascending | descending"},
            "group_by": {"type": "STRING", "description": "Header to group summary rows by"},
            "aggregate": {"type": "STRING", "description": "sum | average | count | min | max"},
            "chart_type": {"type": "STRING", "description": "bar | line | pie"},
            "title": {"type": "STRING", "description": "Sheet, table, or chart title"},
            "engine": {"type": "STRING", "description": "recalculate engine: auto (default), excel (installed Microsoft Excel), soffice, or an executable path"},
        },
        "required": ["action"],
    },
}

_EXCEL_EXTS = {".xlsx", ".xlsm"}
BACKUP_DIR: Path | None = None      # overridable for tests
_MAX_ROWS = 100_000
_HEADER_FILL = "153047"
_ACCENT = "32C5D2"


def _openpyxl():
    try:
        import openpyxl
        return openpyxl
    except ImportError as exc:
        raise RuntimeError("Excel support needs openpyxl; install the project requirements") from exc


def _path(value: Any, *, create: bool = False) -> Path:
    raw = os.path.expandvars(str(value or "")).strip().strip('"')
    if not raw:
        raise ValueError("path is required")
    from core.paths import resolve_user_path   # same resolution the policy guard uses
    path = resolve_user_path(raw).resolve()
    if path.suffix.lower() not in _EXCEL_EXTS:
        raise ValueError("supported workbook formats are .xlsx and .xlsm")
    if create:
        if path.exists():
            raise ValueError(f"refusing to overwrite existing workbook: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        raise FileNotFoundError(f"workbook not found: {path}")
    return path


def _workbook(path: Path):
    return _openpyxl().load_workbook(path, keep_vba=path.suffix.lower() == ".xlsm")


def _sheet(wb, name: str | None):
    if name:
        if name not in wb.sheetnames:
            raise ValueError(f"worksheet {name!r} does not exist; available: {', '.join(wb.sheetnames)}")
        return wb[name]
    return wb.active


def _backup(path: Path) -> Path:
    """Keep a rollback copy in MARK's data folder, not next to the user's file.

    Writing backups beside the workbook left dozens of .backup-*.xlsx files on the
    Desktop after one scripted edit, so they live in one folder instead.
    """
    from core.paths import DATA_DIR
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder = Path(BACKUP_DIR or (DATA_DIR / "excel_backups"))
    folder.mkdir(parents=True, exist_ok=True)
    backup = folder / f"{path.stem}-{stamp}{path.suffix}"
    shutil.copy2(path, backup)
    return backup


def _atomic_save(wb, path: Path, *, is_new: bool = False) -> tuple[Path | None, dict[str, Any]]:
    backup = None if is_new else _backup(path)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=path.suffix, dir=path.parent)
    os.close(fd)
    temp = Path(temp_name)
    try:
        # openpyxl stores formulas without cached values; ask the spreadsheet app
        # to recalculate on open so percentages and charts show numbers at once.
        try:
            wb.calculation.fullCalcOnLoad = True
        except Exception:
            pass
        wb.save(temp)
        check = _workbook(temp)
        evidence = {"worksheets": check.sheetnames, "bytes": temp.stat().st_size}
        check.close()
        if temp.stat().st_size <= 0:
            raise OSError("saved workbook is empty")
        os.replace(temp, path)
        return backup, evidence
    except Exception:
        temp.unlink(missing_ok=True)
        if backup and not path.exists():
            shutil.copy2(backup, path)
        raise


def _headers(ws) -> tuple[list[str], dict[str, int]]:
    values = [c.value for c in ws[1]] if ws.max_row else []
    names = [str(v).strip() if v is not None else "" for v in values]
    return names, {name.casefold(): i + 1 for i, name in enumerate(names) if name}


_SUMMARY_LABEL = re.compile(
    r"\b(?:highest|lowest|maximum|minimum|max|min|average|avg|mean|total|topper|summary|class average|result)\b",
    re.I,
)


def _is_summary_label(value: Any) -> bool:
    """True for a row that describes the table instead of being one of its records."""
    return isinstance(value, str) and bool(_SUMMARY_LABEL.search(value))


def _column(ws, value: Any) -> int:
    if value is None or str(value).strip() == "":
        raise ValueError("column is required")
    if str(value).strip().isdigit():
        idx = int(value)
        if 1 <= idx <= ws.max_column:
            return idx
    _, mapping = _headers(ws)
    if str(value).strip().casefold() in mapping:
        return mapping[str(value).strip().casefold()]
    raise ValueError(f"column {value!r} not found in the header row")


def _data_rows(ws) -> list[tuple[Any, ...]]:
    if ws.max_row * max(1, ws.max_column) > 2_000_000:
        raise ValueError("workbook is too large for this operation (limit: 2 million cells)")
    return list(ws.iter_rows(values_only=True))


def _inspect(path: Path) -> dict[str, Any]:
    wb = _workbook(path)
    try:
        result = {"file": path.name, "worksheets": []}
        for ws in wb.worksheets:
            headers, _ = _headers(ws)
            result["worksheets"].append({"name": ws.title, "rows": ws.max_row, "columns": ws.max_column,
                "headers": headers, "tables": list(ws.tables), "charts": len(ws._charts),
                "freeze_panes": str(ws.freeze_panes or "")})
        return result
    finally:
        wb.close()


def _profile(path: Path, sheet_name: str | None) -> dict[str, Any]:
    wb = _workbook(path)
    try:
        ws = _sheet(wb, sheet_name)
        rows = _data_rows(ws)
        headers = [str(x) if x is not None else f"Column {i+1}" for i, x in enumerate(rows[0] if rows else ())]
        out = []
        for i, header in enumerate(headers):
            values = [r[i] if i < len(r) else None for r in rows[1:]]
            numeric = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
            out.append({"name": header, "non_empty": sum(v is not None and v != "" for v in values),
                        "missing": sum(v is None or v == "" for v in values),
                        "numeric": len(numeric), "unique": len({str(v) for v in values if v is not None})})
        return {"sheet": ws.title, "data_rows": max(0, len(rows)-1), "columns": out,
                "duplicate_rows": len(rows[1:]) - len({tuple(map(str, r)) for r in rows[1:]})}
    finally:
        wb.close()


def _style_sheet(ws) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor=_HEADER_FILL)
        cell.font = Font(name="Aptos", bold=True, color="FFFFFF")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 26
    for col in range(1, ws.max_column + 1):
        letter = get_column_letter(col)
        width = max((len(str(ws.cell(row, col).value or "")) for row in range(1, min(ws.max_row, 150) + 1)), default=10)
        ws.column_dimensions[letter].width = min(48, max(12, width + 2))


def _mutate(args: dict[str, Any]):
    action = str(args.get("action", "")).strip().lower()
    path = _path(args.get("path"), create=action == "create")
    from core.permissions import check as check_path
    allowed, reason = check_path(path, write=True)
    if not allowed:
        raise PermissionError(reason + " Save user documents under desktop/, downloads/ or documents/.")
    openpyxl = _openpyxl()
    is_new = action == "create"
    if is_new:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = str(args.get("sheet") or args.get("title") or "Data")[:31]
        rows = args.get("data") or []
        if not rows:
            raise ValueError("create requires data with a header row")
        if len(rows) > _MAX_ROWS:
            raise ValueError(f"row limit is {_MAX_ROWS}")
        for row in rows:
            ws.append(list(row) if isinstance(row, (list, tuple)) else [row])
        _style_sheet(ws)
    else:
        wb = _workbook(path)
        ws = _sheet(wb, args.get("sheet"))
    backup = None
    try:
        if action == "append":
            rows = args.get("data") or []
            if not isinstance(rows, list) or not rows:
                raise ValueError("append requires data as a non-empty list of rows")
            if ws.max_row + len(rows) > _MAX_ROWS:
                raise ValueError(f"row limit is {_MAX_ROWS}")
            for row in rows:
                ws.append(list(row) if isinstance(row, (list, tuple)) else [row])
        elif action == "set_cells":
            from openpyxl.utils import column_index_from_string
            start = str(args.get("start") or "").strip().upper()
            match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", start)
            if not match:
                raise ValueError("set_cells needs start as a cell reference such as I2")
            block = args.get("data") or []
            if not isinstance(block, list) or not block or not all(isinstance(r, (list, tuple)) for r in block):
                raise ValueError("set_cells needs data as a non-empty list of rows")
            first_row, first_col = int(match.group(2)), column_index_from_string(match.group(1))
            width = max(len(row) for row in block)
            if first_col + width - 1 > 16_384 or first_row + len(block) - 1 > _MAX_ROWS:
                raise ValueError("set_cells block is outside the worksheet limits")
            for offset, row in enumerate(block):
                for column, value in enumerate(row, start=first_col):
                    if value not in (None, ""):
                        ws.cell(first_row + offset, column).value = value
        elif action in {"set_cell", "formula"}:
            cell = str(args.get("cell") or "").strip().upper()
            if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", cell):
                raise ValueError("cell must be a valid reference such as B4")
            value = args.get("value")
            if action == "formula" and value is not None and not str(value).startswith("="):
                value = "=" + str(value)
            ws[cell] = value
        elif action == "format":
            _style_sheet(ws)
        elif action == "sort":
            col = _column(ws, args.get("column"))
            rows = list(ws.iter_rows(min_row=2, values_only=True))
            reverse = str(args.get("order", "ascending")).lower() in {"descending", "desc", "reverse"}
            def sort_key(row):
                value = row[col - 1] if col - 1 < len(row) else None
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return (value is None, "number", float(value) if value is not None else 0.0)
                return (value is None, type(value).__name__, str(value).casefold())
            rows.sort(key=sort_key, reverse=reverse)
            if rows:
                ws.delete_rows(2, ws.max_row)
                for row in rows:
                    ws.append(list(row))
        elif action == "remove_duplicates":
            selected = args.get("column")
            cols = [_column(ws, x) for x in selected] if isinstance(selected, list) else ([_column(ws, selected)] if selected else list(range(1, ws.max_column+1)))
            seen, keep = set(), []
            for row in ws.iter_rows(min_row=2, values_only=True):
                key = tuple(str(row[i-1]) if i-1 < len(row) else "" for i in cols)
                if key not in seen:
                    seen.add(key); keep.append(row)
            removed = max(0, ws.max_row-1-len(keep))
            if ws.max_row > 1:
                ws.delete_rows(2, ws.max_row-1)
            for row in keep:
                ws.append(list(row))
        elif action == "summary":
            group_col = _column(ws, args.get("group_by"))
            value_col = _column(ws, args.get("column"))
            aggregate = str(args.get("aggregate", "sum")).lower()
            if aggregate not in {"sum", "average", "count", "min", "max"}:
                raise ValueError("aggregate must be sum, average, count, min, or max")
            groups: dict[str, list[Any]] = {}
            for row in ws.iter_rows(min_row=2, values_only=True):
                key = str(row[group_col-1] if group_col-1 < len(row) else "(blank)")
                val = row[value_col-1] if value_col-1 < len(row) else None
                groups.setdefault(key, []).append(val)
            name = str(args.get("title") or "Summary")[:31]
            if name in wb.sheetnames:
                raise ValueError(f"worksheet {name!r} already exists")
            summary = wb.create_sheet(name)
            summary.append([ws.cell(1, group_col).value, f"{aggregate.title()} of {ws.cell(1, value_col).value}"])
            for key, vals in sorted(groups.items()):
                nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
                result = {"sum": lambda: sum(nums), "average": lambda: sum(nums)/len(nums) if nums else None,
                          "count": lambda: len([v for v in vals if v is not None]),
                          "min": lambda: min(nums) if nums else None, "max": lambda: max(nums) if nums else None}[aggregate]()
                summary.append([key, result])
            _style_sheet(summary)
        elif action == "chart":
            chart_type = str(args.get("chart_type", "bar")).lower()
            chart_cls = {"bar": openpyxl.chart.BarChart, "line": openpyxl.chart.LineChart, "pie": openpyxl.chart.PieChart}.get(chart_type)
            if not chart_cls:
                raise ValueError("chart_type must be bar, line, or pie")
            if ws.max_row < 2 or ws.max_column < 2:
                raise ValueError("chart needs a header row, category column, and data rows")
            category_col = _column(ws, args.get("category")) if args.get("category") else 1
            selected = args.get("series") or args.get("column")
            if isinstance(selected, list) and selected:
                value_cols = [_column(ws, item) for item in selected]
            elif selected:
                value_cols = [_column(ws, selected)]
            else:
                value_cols = [c for c in range(2, ws.max_column + 1) if c != category_col]
            if not value_cols:
                raise ValueError("chart needs at least one value column")
            # Stop at the last row that really carries a student/datum: a summary
            # block under the table must not become extra bars in the chart.
            last_row = ws.max_row
            while last_row > 1 and (
                _is_summary_label(ws.cell(last_row, category_col).value)
                or ws.cell(last_row, category_col).value in (None, "")
                or all(ws.cell(last_row, col).value in (None, "") for col in value_cols)
            ):
                last_row -= 1
            if last_row < 2:
                raise ValueError("chart has no labelled data rows")
            chart = chart_cls()
            chart.title = str(args.get("title") or f"{ws.title} chart")
            chart.style = 10
            chart.height, chart.width = 9, 16
            for col in value_cols:
                chart.add_data(openpyxl.chart.Reference(ws, min_col=col, max_col=col, min_row=1, max_row=last_row),
                               titles_from_data=True)
            chart.set_categories(openpyxl.chart.Reference(ws, min_col=category_col, min_row=2, max_row=last_row))
            if chart_type == "bar":
                chart.type = "col"
                chart.grouping = "clustered"
            ws.add_chart(chart, f"A{ws.max_row+2}")
        elif action == "recalculate":
            raise ValueError("recalculate is handled outside the workbook edit path")
        elif action != "create":
            raise ValueError(f"unsupported action: {action}")
        if action in {"append", "create", "remove_duplicates"}:
            _style_sheet(ws)
        elif action == "summary":
            _style_sheet(wb[str(args.get("title") or "Summary")[:31]])
        backup, evidence = _atomic_save(wb, path, is_new=is_new)
        if action == "remove_duplicates":
            evidence["duplicates_removed"] = removed
        # Computed columns left as placeholder zeros make a marksheet wrong even
        # though every call reports success, so tell the caller exactly what to fix.
        placeholder = []
        for column in range(1, ws.max_column + 1):
            header = str(ws.cell(1, column).value or "").strip()
            if not any(word in header.casefold() for word in ("total", "percent", "grade", "average", "result")):
                continue
            values = [ws.cell(row, column).value for row in range(2, ws.max_row + 1)]
            if values and all(value in (0, "0", None, "") for value in values):
                placeholder.append(header or f"column {column}")
        if placeholder:
            evidence["placeholder_columns"] = placeholder
        return path, backup, evidence
    finally:
        wb.close()


def _recalculate_with_excel(path: Path) -> None:
    """Recalculate and save with the installed Microsoft Excel (COM automation).

    Office 2010 and newer expose this on Windows, so a LibreOffice install is not
    required. The workbook is opened invisibly, fully rebuilt, saved and closed.
    """
    import pythoncom
    import win32com.client as win32

    pythoncom.CoInitialize()
    app = workbook = None
    try:
        app = win32.DispatchEx("Excel.Application")
        app.Visible = False
        app.DisplayAlerts = False
        app.ScreenUpdating = False
        app.EnableEvents = False
        try:
            app.AutomationSecurity = 3  # msoAutomationSecurityForceDisable: never run macros
        except Exception:
            pass
        workbook = app.Workbooks.Open(str(path), 0, False)
        try:
            app.CalculateFullRebuild()
        except Exception:
            app.CalculateFull()
        workbook.Save()
    finally:
        try:
            if workbook is not None:
                workbook.Close(SaveChanges=False)
        except Exception:
            pass
        try:
            if app is not None:
                app.Quit()
        except Exception:
            pass
        pythoncom.CoUninitialize()


def _value_cell_count(path: Path) -> int:
    """Count cells that now carry a stored value (formula results included)."""
    wb = _openpyxl().load_workbook(path, data_only=True)
    try:
        return sum(1 for ws in wb.worksheets for row in ws.iter_rows()
                   for cell in row if cell.value not in (None, ""))
    finally:
        wb.close()


def _recalculate(args: dict[str, Any]):
    import subprocess
    path = _path(args.get("path"))
    from core.permissions import check as check_path
    allowed, reason = check_path(path, write=True)
    if not allowed:
        return failed("Workbook path is not approved for writing", reason)
    engine = str(args.get("engine") or "auto").strip()
    choice = Path(engine).name.lower() if engine else ""
    use_excel = (engine in {"auto"} and os.name == "nt") or choice in {"excel", "excel.exe"}
    backup = _backup(path)
    if use_excel:
        try:
            _recalculate_with_excel(path)
        except Exception as exc:
            return failed("Microsoft Excel could not recalculate the workbook", (
                f"{type(exc).__name__}: {exc}. Close the workbook if it is open in Excel, "
                f"or pass engine='soffice'; existing formulas were kept, backup: {backup.name}"))
        return done(f"Recalculated {path.name} with Microsoft Excel", evidence=json.dumps({
            "backup": backup.name, "engine": "excel", "value_cells": _value_cell_count(path)}))
    exe = shutil.which("soffice" if choice in {"", "auto"} else engine)
    if not exe:
        return failed("Spreadsheet recalculation engine is not installed", (
            "Microsoft Excel is the default engine on Windows; pass engine='soffice' or an "
            f"executable path for LibreOffice; formula values were not changed: {path.name}"))
    with tempfile.TemporaryDirectory(prefix="mark-excel-") as temp_dir:
        try:
            result = subprocess.run([exe, "--headless", "--convert-to", path.suffix.lstrip("."), "--outdir", temp_dir, str(path)],
                capture_output=True, text=True, timeout=90, check=False)
            converted = Path(temp_dir) / path.name
            if result.returncode != 0 or not converted.is_file() or converted.stat().st_size == 0:
                return failed("Workbook recalculation failed", (result.stderr or result.stdout or "No output from LibreOffice")[:1000])
            _workbook(converted).close()
            os.replace(converted, path)
        except subprocess.TimeoutExpired:
            return failed("Workbook recalculation timed out", f"The workbook remains unchanged; backup: {backup.name}")
        except Exception as exc:
            return failed("Workbook recalculation failed", f"{type(exc).__name__}: {exc}; backup: {backup.name}")
    return done(f"Recalculated {path.name}", evidence=json.dumps({"backup": backup.name, "engine": Path(exe).name}))


def run(args: dict[str, Any], ctx):
    action = str(args.get("action", "inspect")).strip().lower()
    try:
        if action == "recalculate":
            return _recalculate(args)
        if action in {"inspect", "profile"}:
            path = _path(args.get("path"))
            info = _inspect(path) if action == "inspect" else _profile(path, args.get("sheet"))
            label = "Inspected" if action == "inspect" else "Profiled"
            return done(f"{label} {path.name}", evidence=json.dumps(info, ensure_ascii=False, default=str))
        if action not in {"create", "append", "set_cell", "set_cells", "formula", "format", "sort", "remove_duplicates", "summary", "chart"}:
            return failed("Unknown Excel action", "use inspect, profile, create, append, set_cell, set_cells, formula, format, sort, remove_duplicates, summary, chart, or recalculate")
        path, backup, evidence = _mutate(args)
        placeholders = evidence.pop("placeholder_columns", [])
        evidence["backup"] = backup.name if backup else None
        evidence["verified"] = True
        message = f"{action.replace('_', ' ').title()} in {path.name}"
        if placeholders:
            message += ("\nHINT: " + ", ".join(placeholders) + " still hold placeholder zeros. "
                        "Write their formulas in ONE set_cells call (start cell + data rows).")
        return done(message, evidence=json.dumps(evidence, ensure_ascii=False, default=str))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        return failed("Excel operation failed", f"{type(exc).__name__}: {exc}")

