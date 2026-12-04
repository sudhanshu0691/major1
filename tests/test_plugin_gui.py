"""Offline checks of plugin controls, background loading, and failure feedback."""
import copy
import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui import PluginDialog


def _row(plugin_id="excel/plugin.py", *, enabled=True, loaded=True, error="", **extra):
    return dict(id=plugin_id, name=plugin_id.split("/")[0].removesuffix(".py"),
                description="Spreadsheet editing", enabled=enabled, loaded=loaded,
                health="healthy" if loaded else "unknown", version="1.0",
                tools=["excel_edit"] if loaded else [], error=error, **extra)


class _Manager:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.worker_threads = []
        self.block = None
        self.entered = threading.Event()
        self.failure = ""

    def list_plugins(self):
        self.worker_threads.append(threading.get_ident())
        return copy.deepcopy(self.rows)

    def set_enabled(self, plugin_id, enabled):
        self.worker_threads.append(threading.get_ident())
        self.calls.append((plugin_id, enabled))
        self.entered.set()
        if self.block is not None:
            assert self.block.wait(3), "Test failed to release plugin operation"
        if self.failure:
            return False, self.failure
        row = next(row for row in self.rows if row["id"] == plugin_id)
        row.update(enabled=enabled, loaded=enabled, error="")
        return True, f"{row['name']} {'enabled' if enabled else 'disabled'}."


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _wait(app, predicate):
    deadline = time.monotonic() + 4
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    assert predicate()


@pytest.fixture
def make_dialog(app):
    dialogs = []

    def create(manager):
        dialog = PluginDialog(lambda: manager)
        dialogs.append(dialog)
        _wait(app, lambda: dialog._task is None)
        return dialog

    yield create
    assert QThreadPool.globalInstance().waitForDone(4000)
    app.processEvents()
    for dialog in dialogs:
        dialog.close()
        dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_inventory_includes_disabled_and_failed_plugins_and_searches_tools(app, make_dialog):
    manager = _Manager([_row(), _row("notes.py", enabled=False, loaded=False),
                        _row("broken.py", loaded=False, error="Dependency unavailable")])
    dialog = make_dialog(manager)
    assert dialog.table.rowCount() == 3
    assert [dialog.table.item(i, 1).text() for i in range(3)] == ["Enabled", "Disabled", "Error"]
    assert "3 installed" in dialog.summary.text()
    assert "1 need attention" in dialog.summary.text()
    assert dialog.table.cellWidget(1, 3).text() == "Enable"
    dialog.search.setText("excel_edit")
    assert dialog.table.rowCount() == 1
    dialog.search.setText("nonexistent capability")
    assert dialog.table.rowCount() == 0
    assert "No matching plugins" in dialog.empty_state.text()
    assert all(thread != threading.get_ident() for thread in manager.worker_threads)


def test_toggle_is_background_serialized_and_restores_selection(app, make_dialog):
    manager = _Manager([_row(), _row("notes.py", enabled=False, loaded=False)])
    dialog = make_dialog(manager)
    manager.block = threading.Event()
    try:
        dialog.table.cellWidget(0, 3).click()
        _wait(app, manager.entered.is_set)
        assert not dialog.refresh_button.isEnabled()
        assert not dialog.table.cellWidget(0, 3).isEnabled()
        assert not dialog.table.cellWidget(1, 3).isEnabled()
        dialog._change_plugin("excel/plugin.py", False)
        dialog.refresh()
        assert manager.calls == [("excel/plugin.py", False)]
        manager.block.set()
        _wait(app, lambda: dialog._task is None)
        assert dialog.table.item(0, 1).text() == "Disabled"
        assert dialog.table.cellWidget(0, 3).text() == "Enable"
        assert dialog._selected_id == "excel/plugin.py"
        assert "disabled" in dialog.feedback.text()
        dialog.table.cellWidget(0, 3).click()
        _wait(app, lambda: dialog._task is None)
        assert manager.calls[-1] == ("excel/plugin.py", True)
        assert dialog.table.item(0, 1).text() == "Enabled"
    finally:
        manager.block.set()


def test_failed_save_keeps_actual_state_and_shows_feedback(app, make_dialog):
    manager = _Manager([_row()])
    manager.failure = "Could not save preference: access denied"
    dialog = make_dialog(manager)
    dialog.table.cellWidget(0, 3).click()
    _wait(app, lambda: dialog._task is None)
    assert dialog.table.item(0, 1).text() == "Enabled"
    assert dialog.table.cellWidget(0, 3).text() == "Disable"
    assert "access denied" in dialog.feedback.text()
    assert dialog.refresh_button.isEnabled()


def test_error_details_are_plain_content_and_failed_load_can_be_retried(app, make_dialog):
    manager = _Manager([_row(loaded=False, error="Missing <module> & dependency")])
    dialog = make_dialog(manager)
    assert "Missing <module> & dependency" in dialog.details.toPlainText()
    assert not dialog.retry_button.isHidden()
    dialog.retry_button.click()
    _wait(app, lambda: dialog._task is None)
    assert manager.calls == [("excel/plugin.py", True)]
    assert dialog.retry_button.isHidden()
    assert dialog.table.item(0, 1).text() == "Enabled"


def test_source_disabled_plugins_explain_block_and_cannot_be_enabled(make_dialog):
    manager = _Manager([_row(enabled=False, loaded=False, source_enabled=False)])
    dialog = make_dialog(manager)
    button = dialog.table.cellWidget(0, 3)
    assert button.text() == "Enable"
    assert not button.isEnabled()
    assert "ENABLED=False" in dialog.details.toPlainText()
    button.click()
    assert manager.calls == []


def test_missing_manager_and_empty_inventory_have_recovery_feedback(make_dialog):
    unavailable = make_dialog(None)
    assert "not available yet" in unavailable.empty_state.text()
    assert unavailable.refresh_button.isEnabled()
    empty = make_dialog(_Manager([]))
    assert "No plugins found" in empty.empty_state.text()


def test_refresh_error_disables_stale_controls_then_recovers(app, make_dialog):
    manager = _Manager([_row()])
    dialog = make_dialog(manager)
    original = manager.list_plugins

    def fail():
        raise OSError("Inventory temporarily unavailable")

    manager.list_plugins = fail
    dialog.refresh()
    _wait(app, lambda: dialog._task is None)
    assert "Inventory temporarily unavailable" in dialog.feedback.text()
    assert not dialog.table.cellWidget(0, 3).isEnabled()
    manager.list_plugins = original
    dialog.refresh()
    _wait(app, lambda: dialog._task is None)
    assert dialog.table.cellWidget(0, 3).isEnabled()


def test_closing_during_operation_does_not_destroy_running_thread(app):
    manager = _Manager([_row()])
    dialog = PluginDialog(lambda: manager)
    _wait(app, lambda: dialog._task is None)
    manager.block = threading.Event()
    try:
        dialog.table.cellWidget(0, 3).click()
        _wait(app, manager.entered.is_set)
        dialog.close()
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    finally:
        manager.block.set()
        assert QThreadPool.globalInstance().waitForDone(4000)
        app.processEvents()
    assert manager.rows[0]["enabled"] is False
