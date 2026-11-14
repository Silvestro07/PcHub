"""Plugin catalog: the plugins that live in this repository (pchub/plugins/<id>/) and are downloaded on demand.

The app does not ship them. Every folder of pchub/plugins/ that has a plugin.py (except the built-in ones) is offered
by the Plugins page; a download puts it in %APPDATA%\\PC Hub\\plugins\\<id>\\, where it is an ordinary user plugin.
Only public data is read: the file list from the GitHub API (one request) and the files from raw.githubusercontent.com.
Plugin names, versions and descriptions are read from plugin.py with `ast`: nothing is executed before the download.
"""
import ast
import shutil
import tempfile
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from pchub.core.logger import getLogger

log = getLogger("catalog")
API_ROOT = "https://api.github.com"
RAW_ROOT = "https://raw.githubusercontent.com"
PLUGINS_PREFIX = "pchub/plugins/"
MAX_FILES = 400
MAX_BYTES = 60 * 1024 * 1024


def listPluginFolders(tree, builtinIds=()):
    """GitHub git-tree JSON -> {folder: [{"path": ..., "size": ...}]} for every plugin folder with a plugin.py."""
    folders = {}
    for item in tree or []:
        path = item.get("path") or ""
        if item.get("type") != "blob" or not path.startswith(PLUGINS_PREFIX):
            continue
        parts = path[len(PLUGINS_PREFIX):].split("/")
        if len(parts) < 2 or parts[0] in builtinIds or parts[0].startswith((".", "_")):
            continue
        if "__pycache__" in parts or path.endswith(".pyc"):
            continue
        folders.setdefault(parts[0], []).append({"path": path, "size": int(item.get("size") or 0)})
    return {folder: files for folder, files in folders.items()
            if any(entry["path"] == f"{PLUGINS_PREFIX}{folder}/plugin.py" for entry in files)}


def _text(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "T" and len(node.args) == 2 \
            and all(isinstance(arg, ast.Constant) and isinstance(arg.value, str) for arg in node.args):
        return {"it": node.args[0].value, "en": node.args[1].value}
    if isinstance(node, ast.Dict) and all(isinstance(key, ast.Constant) and isinstance(value, ast.Constant)
                                          for key, value in zip(node.keys, node.values)):
        return {key.value: value.value for key, value in zip(node.keys, node.values)}
    return None


def parseMeta(source):
    """{"pluginId", "name", "description", "version", "icon", "author", "requiresAdmin"} read from plugin.py."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        fields = {item.targets[0].id: item.value for item in node.body
                  if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name)}
        pluginId = _text(fields.get("pluginId")) if "pluginId" in fields else None
        if not isinstance(pluginId, str):
            continue
        requiresAdmin = fields.get("requiresAdmin")
        return {"pluginId": pluginId, "name": _text(fields["name"]) if "name" in fields else None,
                "description": _text(fields["description"]) if "description" in fields else None,
                "version": _text(fields["version"]) if "version" in fields else None,
                "icon": _text(fields["icon"]) if "icon" in fields else None,
                "author": _text(fields["author"]) if "author" in fields else None,
                "requiresAdmin": isinstance(requiresAdmin, ast.Constant) and requiresAdmin.value is True}
    return {}


def safeRelativePath(path, folder):
    """The path of a repository file relative to its plugin folder; raises when it could leave that folder."""
    relative = path[len(f"{PLUGINS_PREFIX}{folder}/"):]
    parts = relative.split("/")
    if not relative or any(part in ("", ".", "..") or ":" in part or "\\" in part for part in parts):
        raise ValueError(f"unsafe file name: {path}")
    return Path(*parts)


class PluginCatalog(QObject):
    """Network work runs in background threads; the signals come back on the Qt thread.
    listed(entries, error) · downloaded(entry, tempFolder, error)"""
    listed = Signal(list, str)
    downloaded = Signal(dict, str, str)

    def __init__(self, repository, branch="main", builtinIds=(), userAgent="PCHub", parent=None):
        super().__init__(parent)
        self.repository = repository
        self.branch = branch
        self.builtinIds = set(builtinIds)
        self.userAgent = userAgent
        self.fetch = self._fetch           # tests replace it: fetch(url) -> bytes
        self.busy = False

    def _fetch(self, url):
        request = urllib.request.Request(url, headers={"User-Agent": self.userAgent})
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()

    def rawUrl(self, path):
        return f"{RAW_ROOT}/{self.repository}/{self.branch}/{urllib.parse.quote(path)}"

    def treeUrl(self):
        return f"{API_ROOT}/repos/{self.repository}/git/trees/{self.branch}?recursive=1"

    # list ---------------------------------------------------------------------------------------------
    def refresh(self):
        if self.busy:
            return False
        self.busy = True
        threading.Thread(target=self._list, name="plugin-catalog", daemon=True).start()
        return True

    def _list(self):
        entries, error = [], ""
        try:
            entries = self.buildEntries()
        except Exception as caught:
            log.warning("Plugin catalog failed: %s", caught)
            error = f"{type(caught).__name__}: {caught}"
        finally:
            self.busy = False
            self.listed.emit(entries, error)

    def buildEntries(self):
        import json
        tree = json.loads(self.fetch(self.treeUrl()).decode("utf-8")).get("tree")
        folders = listPluginFolders(tree, self.builtinIds)

        def readMeta(folder):
            source = self.fetch(self.rawUrl(f"{PLUGINS_PREFIX}{folder}/plugin.py")).decode("utf-8", "replace")
            return folder, parseMeta(source)

        entries = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            for folder, meta in pool.map(readMeta, sorted(folders)):
                files = folders[folder]
                entries.append({"folder": folder, "pluginId": meta.get("pluginId") or folder,
                                "name": meta.get("name") or {"it": folder, "en": folder},
                                "description": meta.get("description") or {"it": "", "en": ""},
                                "version": meta.get("version") or "0", "icon": meta.get("icon") or "puzzle",
                                "author": meta.get("author") or "", "requiresAdmin": meta.get("requiresAdmin", False),
                                "files": files, "size": sum(entry["size"] for entry in files)})
        return entries

    # download -------------------------------------------------------------------------------------------
    def download(self, entry):
        threading.Thread(target=self._download, args=(entry,), name="plugin-download", daemon=True).start()

    def _download(self, entry):
        tempFolder, error = "", ""
        try:
            tempFolder = str(self.downloadTo(entry))
        except Exception as caught:
            log.warning("Plugin download failed: %s", caught)
            error = f"{type(caught).__name__}: {caught}"
        self.downloaded.emit(entry, tempFolder, error)

    def downloadTo(self, entry):
        """Downloads every file of the entry into a new temp folder and returns the plugin folder inside it."""
        files = entry["files"]
        if len(files) > MAX_FILES or sum(item["size"] for item in files) > MAX_BYTES:
            raise ValueError("the plugin is too big")
        tempFolder = Path(tempfile.mkdtemp(prefix="pchub-catalog-"))
        pluginRoot = tempFolder / entry["folder"]
        try:
            for item in files:
                target = pluginRoot / safeRelativePath(item["path"], entry["folder"])
                data = self.fetch(self.rawUrl(item["path"]))
                if item["size"] and len(data) != item["size"]:
                    raise IOError(f"incomplete download: {item['path']}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        except Exception:
            shutil.rmtree(tempFolder, ignore_errors=True)
            raise
        return pluginRoot
