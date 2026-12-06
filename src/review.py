"""Loopback timing editor. All times edited here use the soundtrack file clock."""
import hashlib
import json
import math
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from review_audio import audio_for_review, midi_bytes, playback_grid, standard_midi, wav_bytes
from subtitles import make_ass
from workflow import project_lock, write_json


MIXER_TRACKS = ("original", "backing", "midi", "click")


# 浏览器按从 1 开始的音符序号提交起止秒数。修改作用于读出的工程对象，通过整曲检查后才落盘。
def backup_project(doc, keep=20):
    # 每次保存前把当前 notes.json 复制到 backups/，只保留最近 keep 份。
    import time as _time
    folder = doc.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = _time.strftime("%Y%m%d-%H%M%S")
    target = folder / f"notes_{stamp}.json"
    index = 1
    while target.exists():
        target = folder / f"notes_{stamp}-{index}.json"
        index += 1
    target.write_bytes(doc.read_bytes())
    files = sorted(folder.glob("notes_*.json"))
    for old in files[:-max(1, keep)]:
        try:
            old.unlink()
        except OSError:
            pass


def apply_edits(data, changes):
    if not isinstance(changes, list) or len(changes) > len(data["notes"]):
        raise ValueError("无效的音符修改数量")
    pending = set(data.get("review_notes", []))
    reviewed = set(data.get("manually_reviewed", []))
    seen = set()
    for c in changes:
        idx = c["note"]
        if type(idx) is not int or not 1 <= idx <= len(data["notes"]) or idx in seen:
            raise ValueError("无效或重复的音符序号")
        seen.add(idx)
        start, end = c["start"], c["end"]
        if not all(type(t) in (float, int) and math.isfinite(t) for t in (start, end)):
            raise ValueError("起止时间必须为有限数值")
        n = data["notes"][idx-1]
        n.update(start=round(start, 4), end=round(end, 4))
        # 有谱面拍位的工程同步更新拍数，导出 MIDI 时仍按谱面网格表述人工改动后的时值。
        zero, beat = data.get("rhythm_zero"), data.get("beat_seconds")
        if zero is not None and beat:
            n["beat_start"] = round((start-zero)/beat, 6)
            n["beats"] = round((end-start)/beat, 6)
        reviewed.add(idx)
        pending.discard(idx)
    # 先检查相邻音符和音轨边界，再调用实际字幕生成器检查百分秒舍入后的重叠和零时长。
    prior = 0.
    for idx, n in enumerate(data["notes"], 1):
        if not prior <= n["start"] < n["end"] <= data["duration"]:
            raise ValueError(f"第 {idx} 个音与相邻音重叠或超出音频范围")
        prior = n["end"]
    make_ass(data, max(2.4, 3*data.get("beat_seconds", .5)), 160)
    data["review_notes"] = sorted(pending)
    data["review_phrases"] = sorted({data["notes"][i-1]["phrase"] for i in pending})
    # 已核对的音退出待听集合，并单独记录编号，供下次生成时保护人工校时。
    data["manually_reviewed"] = sorted(reviewed)


def apply_structure(data, notes, reviewed):
    """整表替换：校时页增删音符后，按浏览器给出的完整音符列表重写工程。"""
    if not isinstance(notes, list) or not 1 <= len(notes) <= 4000:
        raise ValueError("无效的音符列表")
    keep = []
    zero, beat = data.get("rhythm_zero"), data.get("beat_seconds")
    for i, n in enumerate(notes, 1):
        if not isinstance(n, dict):
            raise ValueError(f"第 {i} 个音格式无效")
        start, end = n.get("start"), n.get("end")
        if not all(type(t) in (float, int) and math.isfinite(t) for t in (start, end)):
            raise ValueError(f"第 {i} 个音的起止时间必须为有限数值")
        label = str(n.get("label", "")).strip()
        if not label or any(x in label for x in "{}\\\r\n"):
            raise ValueError(f"第 {i} 个音缺少可显示的音名")
        pitch = n.get("pitch")
        if type(pitch) is not int or not 0 <= pitch <= 127:
            raise ValueError(f"第 {i} 个音的音高无效")
        item = dict(n)
        item.update(start=round(start, 4), end=round(end, 4), label=label, pitch=pitch)
        item["phrase"] = item.get("phrase") if type(item.get("phrase")) is int else 1
        if zero is not None and beat:
            item["beat_start"] = round((start-zero)/beat, 6)
            item["beats"] = round((end-start)/beat, 6)
        keep.append(item)
    prior = 0.
    for idx, n in enumerate(keep, 1):
        if not prior <= n["start"] < n["end"] <= data["duration"]:
            raise ValueError(f"第 {idx} 个音与相邻音重叠或超出音频范围")
        prior = n["end"]
    data["notes"] = keep
    valid = {i for i in reviewed if type(i) is int and 1 <= i <= len(keep)}
    data["manually_reviewed"] = sorted(valid)
    data["review_notes"] = [i for i in data.get("review_notes", []) if i <= len(keep)]
    data["review_phrases"] = sorted({keep[i-1]["phrase"] for i in data["review_notes"]})
    make_ass(data, max(2.4, 3*data.get("beat_seconds", .5)), 160)


def apply_grid(data, grid):
    bpm, phase, adjustment = (grid[key] for key in ("bpm", "phase", "adjustment"))
    if not all(type(v) in (float, int) and math.isfinite(v) for v in (bpm, phase, adjustment)):
        raise ValueError("BPM、拍点和音轨微调必须是有限数值。")
    if not 20 <= bpm <= 400 or not 0 <= phase <= data["duration"] or abs(adjustment) > data["duration"]:
        raise ValueError("检查 BPM（20–400）、参考拍和音轨微调范围。")
    data.update(beat_seconds=60/bpm, beat_phase=phase, review_sync_seconds=adjustment)


def serve(project, no_browser, original_override=None):
    doc = (project / "notes.json" if project.is_dir() else project).resolve()
    initial = json.loads(doc.read_text(encoding="utf-8-sig"))
    target = (doc.parent / initial["backing"]).resolve()
    original = (original_override or doc.parent / initial.get("original", initial["backing"])).resolve()
    # 保存需要本次会话的 token，以及页面读入工程时的文件版本。
    token = secrets.token_urlsafe(24)
    lock = threading.Lock()
    page = Path(__file__).with_name("review.html").read_bytes()
    controls = Path(__file__).with_name("review.js").read_bytes()
    soundtrack, reference, origin, kind = audio_for_review(initial, original, target)
    initial_grid = playback_grid(initial, soundtrack)
    audio = {"/soundtrack": wav_bytes(soundtrack)}
    if reference is not None:
        audio["/original"] = wav_bytes(reference)
    mixer_settings = doc.with_name("review-mixer.json")

    def read_mixer():
        try:
            levels = json.loads(mixer_settings.read_text(encoding="utf-8"))
            return {name: levels[name] for name in MIXER_TRACKS
                    if type(levels[name]) is int and 0 <= levels[name] <= 150}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, mime, body, filename=None):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def send_json(self, status, obj):
            self.reply(status, "application/json; charset=utf-8", json.dumps(obj).encode())

        # 根路径返回本地页面，/project 返回时间表与版本，/soundtrack 和可选的 /original 供试听。
        def do_GET(self):
            if self.headers.get("Host") != host:
                return self.send_error(403)
            if self.path == "/":
                return self.reply(200, "text/html; charset=utf-8", page)
            if self.path == "/review.js":
                return self.reply(200, "text/javascript; charset=utf-8", controls)
            if self.path in audio:
                return self.reply(200, "audio/wav", audio[self.path])
            if self.path == "/project":
                raw = doc.read_bytes()
                project_data = json.loads(raw.decode("utf-8-sig"))
                grid = dict(initial_grid, adjustment=project_data.get("review_sync_seconds", 0.))
                if "beat_phase" in project_data:
                    grid.update(phase=project_data["beat_phase"], bpm=60/project_data["beat_seconds"])
                return self.send_json(200, dict(project=project_data, grid=grid, origin=origin, alignment=kind,
                                      mixer=read_mixer(),
                                      revision=hashlib.sha256(raw).hexdigest(), token=token))
            self.send_error(404)

        def do_POST(self):
            if self.path not in ("/save", "/midi", "/midi-preview", "/mixer") or self.headers.get("Host") != host or self.headers.get("X-Review-Key") != token:
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4000000:
                    raise ValueError("请求大小无效")
                req = json.loads(self.rfile.read(size))
                if self.path == "/mixer":
                    levels = {name: req[name] for name in MIXER_TRACKS}
                    if any(type(v) is not int or not 0 <= v <= 150 for v in levels.values()):
                        raise ValueError("试听音量应在 0% 到 150% 之间。")
                    with lock:
                        write_json(mixer_settings, levels)
                    return self.send_json(200, {})
                # 线程锁协调本服务的各个请求，工程锁协调其他进程；取锁后再读磁盘并比较版本。
                with lock, project_lock(doc.parent):
                    raw = doc.read_bytes()
                    if req["revision"] != hashlib.sha256(raw).hexdigest():
                        return self.send_json(409, {"error": "另一处已修改时间表，请刷新后重试。"})
                    data = json.loads(raw.decode("utf-8-sig"))
                    apply_grid(data, req["grid"])
                    if "calibrated" in req:
                        data["calibrated"] = bool(req["calibrated"])
                    if isinstance(req.get("notes"), list):
                        apply_structure(data, req["notes"], req.get("reviewed") or [])
                    else:
                        apply_edits(data, req["changes"])
                    if self.path == "/midi-preview":
                        return self.send_json(200, standard_midi(data, req["grid"]["bpm"], req["grid"]["phase"]))
                    if self.path == "/midi":
                        payload = midi_bytes(data, req["grid"]["bpm"], req["grid"]["phase"])
                        return self.reply(200, "audio/midi", payload, "harmonica.mid")
                    if original_override:
                        data["original"] = str(original)
                    backup_project(doc, int(req.get("backupCount") or 20))
                    write_json(doc, data)
                    revision = hashlib.sha256(doc.read_bytes()).hexdigest()
                self.send_json(200, {"revision": revision})
            except (ValueError, KeyError, TypeError, OSError, IndexError) as exc:
                self.send_json(400, {"error": str(exc)})

        def log_message(self, *args):
            pass

    # 绑定回环地址并由操作系统分配可用端口；终端打印的地址只用于本次校时。
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        host = f"127.0.0.1:{server.server_port}"
        url = f"http://{host}/"
        print(f"{url}  (Ctrl+C to close)", flush=True)
        if not no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
