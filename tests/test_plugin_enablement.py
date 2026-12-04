import hashlib
import json
from concurrent.futures import Future

import pytest

from core import plugins


@pytest.fixture
def plugin_environment(tmp_path, monkeypatch):
    directory = tmp_path / "plugins"
    directory.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setattr(plugins, "PLUGIN_DIR", directory)
    monkeypatch.setattr(plugins, "_TRUST_DIR", config)
    managers = []

    def create_manager():
        manager = plugins.PluginManager(plugins.PluginContext())
        managers.append(manager)
        return manager

    def write_plugin(plugin_id="example.py", *, name="example", prefix="", body=""):
        source = (prefix + f'''
NAME = {name!r}
DESCRIPTION = "Example capability"
METADATA = {{"version": "2.3.0"}}
DECLARATION = {{"name": {name!r}, "parameters": {{"type": "OBJECT"}}}}
unloads = []
def run(args): return "[DONE] example"
def on_unload(ctx): unloads.append("unloaded")
''' + body).encode()
        path = directory / plugin_id
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source)
        manifest = config / "trusted_plugins.json"
        trusted = json.loads(manifest.read_text()) if manifest.exists() else {}
        trusted[plugin_id] = hashlib.sha256(source.replace(b"\r\n", b"\n")).hexdigest()
        manifest.write_text(json.dumps(trusted), encoding="utf-8")
        return path

    yield directory, config, create_manager, write_plugin
    for manager in managers:
        manager.stop()


def test_disable_persists_without_moving_source_or_unloading_other_plugins(plugin_environment):
    directory, config, create_manager, write_plugin = plugin_environment
    path = write_plugin()
    write_plugin("other/plugin.py", name="other")
    manager = create_manager()
    manager.load_all()
    original = path.read_bytes()
    disabled_module = manager.loaded["example"].module
    other = manager.loaded["other"]
    changed = []
    manager.on_change = lambda: changed.append(True)

    assert manager.set_enabled("example.py", False)[0]
    assert path.read_bytes() == original
    assert not (directory / "_disabled").exists()
    assert manager.loaded["other"] is other
    assert disabled_module.unloads == ["unloaded"]
    assert manager.tool_names() == ["other"]
    assert changed == [True]
    assert json.loads((config / "plugin_state.json").read_text()) == {"example.py": False}

    manager.load_all()
    assert not manager.has_tool("example")
    restarted = create_manager()
    restarted.load_all()
    assert not restarted.has_tool("example")
    assert restarted.has_tool("other")
    row = next(item for item in restarted.list_plugins() if item["id"] == "example.py")
    assert row == {
        "id": "example.py", "name": "example", "description": "Example capability",
        "enabled": False, "loaded": False, "health": "disabled", "version": "2.3.0",
        "tools": ["example"], "error": "", "source_enabled": True,
    }


def test_disabled_plugin_metadata_does_not_execute_source(plugin_environment, tmp_path):
    _, config, create_manager, write_plugin = plugin_environment
    marker = tmp_path / "imported"
    write_plugin(prefix=f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    (config / "plugin_state.json").write_text('{"example.py": false}')
    manager = create_manager()
    manager.load_all()
    assert not marker.exists()
    assert manager.list_plugins()[0]["name"] == "example"
    assert manager.list_plugins()[0]["tools"] == ["example"]
    assert not marker.exists()
    assert manager.set_enabled("example.py", True)[0]
    assert marker.exists()
    assert manager.has_tool("example")
    assert manager.list_plugins()[0]["enabled"] is True


def test_source_disabled_cannot_be_overridden_or_imported(plugin_environment, tmp_path):
    _, config, create_manager, write_plugin = plugin_environment
    marker = tmp_path / "imported"
    write_plugin(prefix=f"ENABLED = False\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n")
    (config / "plugin_state.json").write_text('{"example.py": true}')
    manager = create_manager()
    manager.load_all()
    assert not marker.exists()
    row = manager.list_plugins()[0]
    assert row["enabled"] is True
    assert row["source_enabled"] is False
    assert row["health"] == "disabled"
    ok, message = manager.set_enabled("example.py", True)
    assert not ok and "ENABLED=False" in message
    assert not marker.exists()


def test_disabled_folder_plugin_metadata_resolves_tool_declarations_without_import(plugin_environment):
    _, config, create_manager, write_plugin = plugin_environment
    write_plugin("folder/plugin.py", name="folder", body='''
EXTRA = {"name": "extra", "parameters": {"type": "OBJECT"}}
TOOLS = [{"declaration": EXTRA, "run": run}]
raise RuntimeError("disabled code must not execute")
''')
    (config / "plugin_state.json").write_text('{"folder/plugin.py": false}')
    manager = create_manager()
    manager.load_all()
    row = manager.list_plugins()[0]
    assert row["id"] == "folder/plugin.py"
    assert row["tools"] == ["extra", "folder"]
    assert not row["error"] and not row["loaded"]


@pytest.mark.parametrize("enable", [False, True])
def test_failed_atomic_save_does_not_change_runtime_or_preferences(plugin_environment, monkeypatch, enable):
    _, config, create_manager, write_plugin = plugin_environment
    write_plugin()
    state_path = config / "plugin_state.json"
    state_path.write_text(json.dumps({"example.py": not enable}))
    before = state_path.read_bytes()
    manager = create_manager()
    manager.load_all()
    previous = manager.loaded.copy()
    changes = []
    manager.on_change = lambda: changes.append(True)

    def failed_replace(*args):
        raise PermissionError("file is locked")

    monkeypatch.setattr(plugins.os, "replace", failed_replace)
    ok, message = manager.set_enabled("example.py", enable)
    assert not ok and "no change was applied" in message
    assert manager.loaded == previous
    assert manager.list_plugins()[0]["enabled"] is not enable
    assert state_path.read_bytes() == before
    assert not list(config.glob(".plugin_state-*.tmp"))
    assert not changes


def test_enable_rechecks_trust_and_source(plugin_environment, tmp_path):
    _, config, create_manager, write_plugin = plugin_environment
    path = write_plugin()
    (config / "plugin_state.json").write_text('{"example.py": false}')
    manager = create_manager()
    manager.load_all()
    marker = tmp_path / "modified_import"
    path.write_text(path.read_text() + f"\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n")
    ok, message = manager.set_enabled("example.py", True)
    assert not ok and "source changed" in message
    assert not marker.exists()
    assert not manager.has_tool("example")
    assert manager.list_plugins()[0]["enabled"] is False
    assert "source changed" in manager.list_plugins()[0]["error"]


def test_active_task_or_plugin_blocks_toggle(plugin_environment):
    _, config, create_manager, write_plugin = plugin_environment
    write_plugin()
    manager = create_manager()
    manager.load_all()
    manager.is_task_active = lambda: True
    assert not manager.set_enabled("example.py", False)[0]
    manager.is_task_active = lambda: False
    manager._inflight["example"] = (Future(), plugins.PluginContext())
    assert not manager.set_enabled("example.py", False)[0]
    manager._inflight.clear()
    assert manager.has_tool("example")
    assert not (config / "plugin_state.json").exists()


def test_inventory_includes_untrusted_and_failed_imports(plugin_environment):
    directory, config, create_manager, write_plugin = plugin_environment
    write_plugin()
    write_plugin("broken.py", name="broken", body='\nraise RuntimeError("missing dependency")\n')
    (directory / "untrusted.py").write_text('raise RuntimeError("must not execute")')
    manager = create_manager()
    manager.load_all()
    rows = {item["id"]: item for item in manager.list_plugins()}
    assert rows["example.py"]["loaded"]
    assert rows["broken.py"]["enabled"] and not rows["broken.py"]["loaded"]
    assert "missing dependency" in rows["broken.py"]["error"]
    assert "untrusted" in rows["untrusted.py"]["error"].lower()
    assert not (config / "plugin_state.json").exists()


def test_enable_import_failure_reports_saved_preference_and_refreshes(plugin_environment):
    _, config, create_manager, write_plugin = plugin_environment
    write_plugin(body='\nraise RuntimeError("dependency unavailable")\n')
    (config / "plugin_state.json").write_text('{"example.py": false}')
    manager = create_manager()
    manager.load_all()
    changed = []
    manager.on_change = lambda: changed.append(True)
    ok, message = manager.set_enabled("example.py", True)
    assert not ok and "Preference saved" in message
    assert manager.list_plugins()[0]["enabled"]
    assert not manager.list_plugins()[0]["loaded"]
    assert "dependency unavailable" in manager.list_plugins()[0]["error"]
    assert changed == [True]


def test_external_preferences_reload_and_legacy_remove(plugin_environment):
    _, config, create_manager, write_plugin = plugin_environment
    path = write_plugin("different_file.py", name="display_name")
    manager = create_manager()
    manager.load_all()
    (config / "plugin_state.json").write_text('{"different_file.py": false}')
    assert manager.poll()
    assert not manager.has_tool("display_name")
    assert manager.set_enabled("different_file.py", True)[0]
    assert manager.remove("display_name")[0]
    assert path.exists()
    assert not manager.has_tool("display_name")


def test_invalid_ids_and_corrupt_state_never_enable_plugins(plugin_environment):
    _, config, create_manager, write_plugin = plugin_environment
    write_plugin()
    manager = create_manager()
    assert not manager.set_enabled("../example.py", True)[0]
    assert not manager.set_enabled("example.py", 1)[0]
    (config / "plugin_state.json").write_text('{"example.py": "false"}')
    manager.load_all()
    assert not manager.loaded
    assert "Cannot read plugin preferences" in manager.list_plugins()[0]["error"]
    assert not manager.set_enabled("example.py", True)[0]
