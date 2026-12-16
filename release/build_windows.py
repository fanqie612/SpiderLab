"""Build a SpiderLab Windows x64 directory from an isolated Python environment."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def write_icon(path: Path) -> None:
    sys.path.insert(0, str(ROOT))
    from PySide6.QtWidgets import QApplication
    from ui.theme import BRAND_DARK, icon

    app = QApplication([])
    if not icon("logo", BRAND_DARK).pixmap(64, 64).save(str(path), "ICO"):
        raise RuntimeError("无法生成 Windows 程序图标")
    app.quit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path, help="全新的构建目录")
    args = parser.parse_args()
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64", "x86_64"):
        parser.error("需要 Windows x64")
    if sys.version_info[:2] != (3, 11):
        parser.error("需要 Python 3.11")
    build = args.build.resolve()
    build.mkdir(parents=True, exist_ok=False)
    assets = build / "assets"
    assets.mkdir()
    write_icon(assets / "SpiderLab.ico")
    shutil.copy2(ROOT / "release" / "version.txt", assets / "version.txt")
    env = {**os.environ, "SPIDERLAB_BUILD_ASSETS": str(assets)}
    # Limit PE dependency resolution to the build environment and Windows.
    system = Path(env["SYSTEMROOT"])
    env["PATH"] = os.pathsep.join(map(str, (Path(sys.executable).parent, Path(sys.base_prefix),
                                          system / "System32", system)))
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--log-level", "WARN",
        "--workpath", str(build / "work"), "--distpath", str(build / "dist"),
        str(ROOT / "release" / "SpiderLab.spec"),
    ], cwd=ROOT, env=env, check=True)
    print(build / "dist" / "SpiderLab")


if __name__ == "__main__":
    main()
