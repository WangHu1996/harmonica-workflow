"""Resolve FFmpeg from an explicit path, a platform bundle or the system."""
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
import zlib


VERSION = "9.1"
ROOT = Path(__file__).resolve().parents[2]
BUNDLES = ROOT / "vendor" / "ffmpeg"
SYSTEMS = {"win32": "windows", "darwin": "macos", "linux": "linux"}
ARCHITECTURES = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}
# 从 pythonw 启动的工作台没有控制台，FFmpeg 子进程也直接在后台运行。
NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def _cache_root():
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "harmonica-workflow" / "ffmpeg"


def _extract_bundle(archive, executable):
    try:
        with zipfile.ZipFile(archive) as bundle:
            member = bundle.getinfo(executable)
            if member.file_size == 0:
                raise ValueError("FFmpeg 文件为空。")
            # The archive CRC and size select a new cache location if the bundle is replaced.
            target = _cache_root() / archive.stem / f"{member.CRC:08x}-{member.file_size}" / executable

            def ready():
                try:
                    return target.stat().st_size == member.file_size and os.access(target, os.X_OK)
                except FileNotFoundError:
                    return False

            if not ready():
                target.parent.mkdir(parents=True, exist_ok=True)
                # Copy only the named executable and publish it atomically after the ZIP CRC check.
                with tempfile.TemporaryDirectory(dir=target.parent) as work:
                    staged = Path(work) / executable
                    with bundle.open(member) as source, staged.open("wb") as destination:
                        shutil.copyfileobj(source, destination)
                    if sys.platform != "win32":
                        staged.chmod(0o755)
                    try:
                        staged.replace(target)
                    except PermissionError:
                        if not ready():
                            raise
            return str(target.resolve())
    except (OSError, KeyError, ValueError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
        raise ValueError(f"无法使用 FFmpeg 平台包 {archive}：{exc}") from exc


def ffmpeg():
    override = os.environ.get("FFMPEG")
    if override:
        path = Path(override).expanduser()
        return str(path.resolve()) if path.is_file() else override

    if sys.platform == "win32":
        local = ROOT / "ffmpeg.exe"
        if local.is_file():
            return str(local)
        settings = ROOT / ".venv" / "ffmpeg-path.txt"
        if settings.is_file():
            path = Path(settings.read_text(encoding="utf-8-sig").strip()).expanduser()
            local = ROOT / path
            if local.is_file():
                return str(local.resolve())

    system = SYSTEMS.get(sys.platform)
    arch = ARCHITECTURES.get(platform.machine().lower())
    if system and arch:
        archive = BUNDLES / f"ffmpeg-{VERSION}-{system}-{arch}.zip"
        if archive.is_file():
            return _extract_bundle(archive, "ffmpeg.exe" if system == "windows" else "ffmpeg")

    program = shutil.which("ffmpeg")
    if not program:
        raise ValueError("找不到 FFmpeg。请放入对应平台的 ZIP，或将 FFmpeg 加入 PATH / 设置 FFMPEG。")
    return program
