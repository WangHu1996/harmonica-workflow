"""工程文件相关的纯函数：路径推导、校准标记、最近打开记录。

界面层只负责取值和显示，具体读写都放在这里，便于测试与后续迁移。
"""
import json
from pathlib import Path

LAST_FILE = Path(__file__).resolve().parent.parent / ".last.json"


def song_name(title, folder):
    """歌名：优先手填，其次文件夹名，最后兜底“未命名”。"""
    text = (title or "").strip()
    if text:
        return text
    return Path(folder).name if folder else "未命名"


def output_dir(folder, out):
    """输出目录：手填优先，否则 <歌曲文件夹>/自动出谱。"""
    text = (out or "").strip()
    if text:
        return Path(text).expanduser()
    return Path(folder).expanduser() / "自动出谱"


def notes_path(out):
    return Path(out) / "notes.json"


def read_calibrated(out):
    """工程是否已标记校准；文件缺失或字段缺失都按未校准处理。"""
    try:
        data = json.loads(notes_path(out).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return bool(data.get("calibrated"))


def set_calibrated(out, value):
    """写入校准标记；返回是否成功。"""
    path = notes_path(out)
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    data["calibrated"] = bool(value)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return True


def load_last():
    try:
        return json.loads(LAST_FILE.read_text(encoding="utf-8")).get("folder", "")
    except (OSError, ValueError):
        return ""


def save_last(folder):
    try:
        LAST_FILE.write_text(json.dumps({"folder": (folder or "").strip()}, ensure_ascii=False),
                             encoding="utf-8")
        return True
    except OSError:
        return False
