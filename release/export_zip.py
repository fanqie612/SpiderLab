"""Assemble the directory release and verify the actual Windows ZIP."""

import argparse
import hashlib
from importlib.metadata import distribution
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
RELEASE = "SpiderLab-1.5.0-windows-x64"
WHEELS = (
    "PySide6-Essentials", "PySide6-Addons", "PySide6-WebEngine", "shiboken6", "PyInstaller",
    "beautifulsoup4", "certifi", "charset-normalizer", "idna", "requests", "soupsieve",
    "typing_extensions", "urllib3",
)
REQUIRED = (
    "SpiderLab.exe", "_internal/python311.dll", "_internal/schema.sql", "_internal/certifi/cacert.pem",
    "_internal/database/migrate_v2_v3.sql", "_internal/PySide6/plugins/platforms/qwindows.dll",
    "_internal/PySide6/QtWebEngineProcess.exe", "_internal/PySide6/Qt6WebEngineCore.dll",
    "_internal/PySide6/resources/icudtl.dat",
    "_internal/PySide6/resources/qtwebengine_resources.pak",
    "_internal/PySide6/resources/qtwebengine_resources_100p.pak",
    "_internal/PySide6/resources/qtwebengine_resources_200p.pak",
    "_internal/PySide6/resources/v8_context_snapshot.bin",
)
ROOT_ITEMS = {"SpiderLab.exe", "_internal", "使用说明.txt", "版本说明.txt", "licenses"}


def copy_notices(target: Path) -> None:
    target.mkdir(exist_ok=True)
    shutil.copy2(HERE / "THIRD_PARTY.txt", target / "THIRD_PARTY.txt")
    shutil.copy2(Path(sys.base_prefix) / "LICENSE.txt", target / "Python-LICENSE.txt")
    for source in (HERE / "licenses").iterdir():
        shutil.copy2(source, target / source.name)
    for name in WHEELS:
        wheel = distribution(name)
        files = [item for item in (wheel.files or ()) if ".dist-info" in item.parts[0]
                 and (item.name.lower().startswith(("license", "notice", "copying"))
                      or "licenses" in item.parts[1:])]
        if not files:
            raise RuntimeError(f"缺少依赖许可文件 {name}")
        out = target / f"{name}-{wheel.version}"
        out.mkdir(exist_ok=True)
        # Preserve the installed Qt wheel's build-specific SPDX bill of materials.
        sboms = [item for item in wheel.files or () if "sboms" in item.parts
                 and item.name.endswith(".spdx.json") and "-tools-" not in item.name]
        for item in (*files, *sboms):
            relative = Path(*item.parts[1:])
            notice = out / relative
            notice.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wheel.locate_file(item), notice)


def archive(bundle: Path, target: Path) -> None:
    missing = [item for item in REQUIRED if not (bundle / item).is_file()]
    if missing:
        raise RuntimeError(f"构建缺少必要资源 {missing}")
    locales = bundle / "_internal" / "PySide6" / "translations" / "qtwebengine_locales"
    if not any(locales.glob("*.pak")):
        raise RuntimeError("构建缺少 WebEngine 语言资源")
    if any(item.name not in ROOT_ITEMS for item in bundle.iterdir()):
        raise RuntimeError("目录中存在预期之外的顶层内容")
    files = sorted(item for item in bundle.rglob("*") if item.is_file())
    forbidden = {".git", ".venv", "__pycache__", "tests", "evidence"}
    for item in files:
        relative = item.relative_to(bundle)
        if relative.parts[0] == "_internal" and "virtualkeyboard" in relative.as_posix().casefold():
            raise RuntimeError(f"构建意外包含 Qt Virtual Keyboard 组件 {relative}")
        if relative.as_posix() == "_internal/certifi/cacert.pem":
            continue  # Public certificate authorities, not credentials.
        if (forbidden.intersection(relative.parts) or item.name.lower() == ".env"
                or item.name.lower().endswith((".db", ".sqlite", ".sqlite3", "-wal", "-shm", "-journal",
                                               ".csv", ".pyc", ".pem", ".pfx", ".key"))):
            raise RuntimeError(f"目录中存在不应分发的文件 {relative}")
    target.mkdir(parents=True, exist_ok=True)
    zip_path = target / f"{RELEASE}.zip"
    checksum = zip_path.with_suffix(".zip.sha256")
    if zip_path.exists() or checksum.exists():
        raise FileExistsError("目标发布包或校验文件已存在")
    with ZipFile(zip_path, "x", compression=ZIP_DEFLATED, compresslevel=6) as package:
        for item in files:
            package.write(item, str(Path(RELEASE) / item.relative_to(bundle)))
    with ZipFile(zip_path) as package:
        corrupt = package.testzip()
        if corrupt is not None or len(package.infolist()) != len(files):
            raise RuntimeError(f"ZIP 完整性检查失败 {corrupt or '文件计数不同'}")
    with zip_path.open("rb") as payload:
        digest = hashlib.file_digest(payload, "sha256").hexdigest()
    checksum.write_text(f"{digest}  {zip_path.name}\n", encoding="ascii")
    print(f"files={len(files)} installed_bytes={sum(item.stat().st_size for item in files)}")
    print(f"zip_bytes={zip_path.stat().st_size} sha256={digest}")
    print(zip_path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="PyInstaller 生成的 SpiderLab 目录")
    parser.add_argument("output", type=Path, help="发布 ZIP 与校验值存放目录")
    args = parser.parse_args()
    if not (args.bundle / "SpiderLab.exe").is_file():
        parser.error("请先构建 SpiderLab.exe")
    shutil.copy2(HERE / "USAGE.txt", args.bundle / "使用说明.txt")
    shutil.copy2(HERE / "RELEASE_NOTES.txt", args.bundle / "版本说明.txt")
    copy_notices(args.bundle / "licenses")
    archive(args.bundle, args.output)


if __name__ == "__main__":
    main()
