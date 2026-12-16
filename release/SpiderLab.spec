"""Windows GUI directory build. The builder supplies generated PE resources."""

from pathlib import Path
import os


root = Path(SPECPATH).resolve().parent
assets = Path(os.environ["SPIDERLAB_BUILD_ASSETS"])
a = Analysis(
    [str(root / "ui" / "__main__.py")],
    pathex=[str(root)],
    hookspath=[str(root / "release" / "hooks")],
    datas=[
        (str(root / "schema.sql"), "."),
        (str(root / "database" / "migrate_v2_v3.sql"), "database"),
    ],
    # This QWidget app does not import or execute QML. The hooks still collect
    # the native Qt Quick libraries linked by QtWebEngineWidgets.
    excludes=[
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtWebEngineQuick",
    ],
)
# Windows 10 and 11 supply these system components. Do not ship app-local
# copies discovered on the build host's DLL search path.
a.binaries = [
    entry for entry in a.binaries
    if entry[0].lower() != "ucrtbase.dll"
    and not entry[0].lower().startswith(("api-ms-win-core-", "api-ms-win-crt-"))
]
a.datas = [
    entry for entry in a.datas
    if not (Path(entry[0]).name.startswith(("qtwebengine_", "v8_context_snapshot"))
            and Path(entry[0]).name.endswith((".debug.pak", ".debug.bin")))
]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SpiderLab",
    icon=str(assets / "SpiderLab.ico"),
    version=str(assets / "version.txt"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="SpiderLab", upx=False)
