import json
from pathlib import Path

import pytest

from pchub.core import plugin_catalog
from pchub.core.paths import userPluginsDir
from pchub.core.plugin_catalog import PluginCatalog, listPluginFolders, parseMeta, safeRelativePath
from pchub.plugins import BUILTIN_PLUGINS
from test_plugin_manager import makeManager

REPO = Path(__file__).resolve().parents[1]
BUILTIN_IDS = {name.split(".")[2] for name in BUILTIN_PLUGINS}


def localTree():
    """What the GitHub git-tree API would return for this checkout."""
    items = []
    for path in sorted((REPO / "pchub" / "plugins").rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            items.append({"path": path.relative_to(REPO).as_posix(), "type": "blob", "size": path.stat().st_size})
    return items


@pytest.fixture()
def catalog(qtApp, monkeypatch):
    monkeypatch.setenv("PCHUB_DEV_PLUGINS", "0")        # a clean install: only the built-in plugin is there
    result = PluginCatalog("owner/repo", "main", BUILTIN_IDS)

    def fetch(url):
        if url == result.treeUrl():
            return json.dumps({"tree": localTree()}).encode()
        prefix = f"{plugin_catalog.RAW_ROOT}/owner/repo/main/"
        assert url.startswith(prefix)
        from urllib.parse import unquote
        return (REPO / unquote(url[len(prefix):])).read_bytes()

    result.fetch = fetch
    return result


def test_only_catalog_plugins_are_listed(catalog):
    entries = {entry["folder"]: entry for entry in catalog.buildEntries()}
    assert "system_monitor" not in entries, "the built-in plugin is not downloaded"
    assert {"timer", "macros", "oled_saver", "cleaner", "reminders", "calendar", "commissions"} <= set(entries)
    macros = entries["macros"]
    assert macros["pluginId"] == "macros" and macros["version"] and macros["name"]
    assert any(item["path"].endswith("/plugin.py") for item in macros["files"])
    assert any(item["path"].endswith(".onnx") for item in entries["oled_saver"]["files"]), "the face model comes along"


def test_listing_ignores_junk_and_unsafe_names():
    tree = [{"path": "pchub/plugins/a/plugin.py", "type": "blob", "size": 1},
            {"path": "pchub/plugins/a/__pycache__/plugin.cpython-312.pyc", "type": "blob", "size": 1},
            {"path": "pchub/plugins/b/readme.md", "type": "blob", "size": 1},
            {"path": "pchub/plugins/system_monitor/plugin.py", "type": "blob", "size": 1},
            {"path": "pchub/plugins/__init__.py", "type": "blob", "size": 1}]
    assert list(listPluginFolders(tree, {"system_monitor"})) == ["a"]
    assert [item["path"] for item in listPluginFolders(tree, {"system_monitor"})["a"]] == ["pchub/plugins/a/plugin.py"]
    for bad in ("pchub/plugins/a/../x.py", "pchub/plugins/a//x.py", "pchub/plugins/a/C:/x.py"):
        with pytest.raises(ValueError):
            safeRelativePath(bad, "a")


def test_parse_meta_reads_the_class_without_running_it():
    source = '''
from pchub.core.i18n import T
class Plugin:
    pluginId = "demo"
    name = T("Prova", "Demo")
    description = {"it": "d-it", "en": "d-en"}
    version = "1.2.3"
    icon = "clock"
    requiresAdmin = True
    raise RuntimeError("never executed")
'''
    meta = parseMeta(source)
    assert meta["pluginId"] == "demo" and meta["version"] == "1.2.3" and meta["icon"] == "clock"
    assert meta["name"] == {"it": "Prova", "en": "Demo"} and meta["description"]["en"] == "d-en"
    assert meta["requiresAdmin"] is True
    assert parseMeta("this is not python (") == {}


@pytest.mark.parametrize("folder", ["timer", "macros", "oled_saver", "cleaner", "reminders", "calendar", "commissions"])
def test_every_catalog_plugin_loads_from_the_plugins_folder(catalog, qtApp, dataDir, folder):
    """Downloaded into the user plugins folder, a plugin must import its own files (relative imports)."""
    entry = next(item for item in catalog.buildEntries() if item["folder"] == folder)
    pluginRoot = catalog.downloadTo(entry)
    manager, appStore, hotkeys = makeManager(dataDir)
    manager.discover()
    pluginClass = manager.inspectFolder(pluginRoot)
    assert pluginClass.pluginId == folder
    record = manager.installFromFolder(pluginRoot.parent, pluginRoot, pluginClass.pluginId)
    assert record.status in ("running", "stopped", "disabled") and not record.builtin
    assert (userPluginsDir() / folder / "plugin.py").exists()
    manager.stopAll()
    hotkeys.shutdown()


def test_update_replaces_the_installed_copy_and_keeps_settings(catalog, qtApp, dataDir):
    entry = next(item for item in catalog.buildEntries() if item["folder"] == "timer")
    manager, appStore, hotkeys = makeManager(dataDir)
    manager.discover()
    root = catalog.downloadTo(entry)
    first = manager.installFromFolder(root.parent, root, "timer")
    assert first.status == "running"
    root = catalog.downloadTo(entry)
    with pytest.raises(ValueError):
        manager.inspectFolder(root)                    # already installed: a plain install is refused
    assert manager.inspectFolder(root, replacingId="timer").pluginId == "timer"
    record = manager.installFromFolder(root.parent, root, "timer", replace=True)
    assert record.pluginId == "timer" and manager.records["timer"] is record and record.status == "running"
    assert record is not first
    manager.stopAll()
    hotkeys.shutdown()
