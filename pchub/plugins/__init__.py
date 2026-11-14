"""Plugins that ship inside the app, and plugins that live in this repository but are NOT part of the app.

BUILTIN_PLUGINS ship inside the exe (only the PC Monitor, "performance").
Every other folder here is a catalog plugin: the installer does not include it. The Plugins page downloads it from the
repository into %APPDATA%\\PC Hub\\plugins\\<id>\\, where it is an ordinary user plugin (open, edit, update or delete it
there). A catalog plugin must only import its own files with relative imports (`from . import logic`).
"""

BUILTIN_PLUGINS = [
    "pchub.plugins.system_monitor.plugin",
]

# Development and tests only: `--dev-plugins` loads these straight from the source tree, as if they were built in.
SOURCE_PLUGINS = [
    "pchub.plugins.oled_saver.plugin",
    "pchub.plugins.system_monitor.plugin",
    "pchub.plugins.timer.plugin",
    "pchub.plugins.reminders.plugin",
    "pchub.plugins.calendar.plugin",
    "pchub.plugins.commissions.plugin",
    "pchub.plugins.macros.plugin",
    "pchub.plugins.cleaner.plugin",
]
