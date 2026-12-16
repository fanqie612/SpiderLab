"""Use PyInstaller's QtGui collection without the optional on-screen keyboard."""

from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies


hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
# Keep the ordinary Windows platform plugin and exclude only the plugin that
# would otherwise make PyInstaller collect Qt6VirtualKeyboard.dll transitively.
binaries = [item for item in binaries if Path(item[0]).name.casefold() != "qtvirtualkeyboardplugin.dll"]
