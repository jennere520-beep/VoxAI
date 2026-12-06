"""路径工具：区分源码运行、PyInstaller 便携包、MSIX 商店包三种环境"""
import os
import sys
from pathlib import Path

# MSIX 商店包的数据根目录名（%LOCALAPPDATA% 下）
APPDATA_DIR_NAME = "VoxAI"
# 旧版数据目录名，存在则自动迁移
_LEGACY_APPDATA_DIR_NAME = "AIVoiceInput"


def is_msix_environment(exe_dir: Path) -> bool:
    """判断是否运行在 MSIX 安装目录（WindowsApps 只读）"""
    return "windowsapps" in str(exe_dir).lower()


def get_project_root() -> Path:
    """返回应用数据根目录。

    - 源码运行时：仓库根目录（src 的父目录）。
    - PyInstaller 便携包：可执行文件所在目录（数据随行）。
    - MSIX 商店包：安装目录只读，数据落 %LOCALAPPDATA%/AIVoiceInput。
    """
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        exe_dir = Path(sys.executable).resolve().parent
        if is_msix_environment(exe_dir):
            local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
            root = local / APPDATA_DIR_NAME
            # 旧目录自动迁移（AIVoiceInput -> VoxAI）
            legacy = local / _LEGACY_APPDATA_DIR_NAME
            if legacy.exists() and not root.exists():
                try:
                    legacy.rename(root)
                except OSError:
                    pass
            root.mkdir(parents=True, exist_ok=True)
            return root
        return exe_dir
    # 源码运行：本文件位于 src/utils/paths.py，向上两级为项目根目录
    return Path(__file__).resolve().parent.parent.parent


def ensure_dir(name: str) -> Path:
    """确保数据根目录下存在指定子目录并返回其路径"""
    path = get_project_root() / name
    path.mkdir(parents=True, exist_ok=True)
    return path
