import threading

from core.plugin_process import run_isolated
from core.plugins import PluginContext, PluginManager


_DATACLASS_PLUGIN = '''from __future__ import annotations
from dataclasses import dataclass
NAME = "dataclass_sample"
METADATA = {"execution": "process"}
DECLARATION = {"name": "sample", "parameters": {"type": "OBJECT"}}
@dataclass
class Reply:
    text: str
def run(args, ctx): return Reply("[DONE] loaded dataclass").text
'''


def test_dataclass_plugin_loads_in_process_and_manager(tmp_path):
    path = tmp_path / "dataclass_sample.py"
    path.write_text(_DATACLASS_PLUGIN, encoding="utf-8")
    manager = PluginManager(PluginContext())
    try:
        manager._load_file(path)
        assert not manager.errors
        assert manager.has_tool("sample")
        assert run_isolated(path, "sample", {}, 10, threading.Event()).startswith("[DONE]")
    finally:
        manager.stop()


def test_plugin_shutdown_runs_cleanup_once(tmp_path):
    path = tmp_path / "cleanup_sample.py"
    path.write_text('''NAME = "cleanup_sample"
DECLARATION = {"name": "sample", "parameters": {"type": "OBJECT"}}
unloads = []
def run(args, ctx): return "[DONE]"
def on_unload(ctx): unloads.append("cleanup")
''', encoding="utf-8")
    manager = PluginManager(PluginContext())
    manager._load_file(path)
    module = manager.loaded["cleanup_sample"].module
    manager.stop()
    manager.stop()
    assert module.unloads == ["cleanup"]


def test_active_plugin_cleanup_waits_for_worker_exit(tmp_path):
    path = tmp_path / "active_sample.py"
    path.write_text('''import threading
NAME = "active_sample"
METADATA = {"timeout": 0.1}
DECLARATION = {"name": "sample", "parameters": {"type": "OBJECT"}}
release = threading.Event()
unloaded = threading.Event()
def run(args, ctx):
    release.wait(5)
    return "[DONE]"
def on_unload(ctx): unloaded.set()
''', encoding="utf-8")
    manager = PluginManager(PluginContext())
    manager._load_file(path)
    module = manager.loaded["active_sample"].module
    try:
        assert manager.run("sample", {}).startswith("[UNVERIFIED]")
        manager.stop()
        assert not module.unloaded.is_set()
    finally:
        module.release.set()
    assert module.unloaded.wait(2)
