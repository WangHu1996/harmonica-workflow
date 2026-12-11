"""One-folder workflow for printed harmonica scores."""
import argparse
import csv
import hashlib
import io
import json
import math
import os
from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile
import time

from audio.pitch_only import align_recordings
from exports.midi import project_midi_bytes
from exports.subtitles import badge_event, make_ass, video

from .project import calibration_state, compact_project, order_project, output_dir, read_project, source_dir


# 新建自动工程的排版预设，坐标基于 1920×1080。row_gap 是两行中心距。
LAYOUT = dict(placement="center", font_size=60, y=873, row_gap=103, accidental_scale=.65)
# 排版样式模板：只覆盖字号/位置/行距，其余逻辑不变。
STYLES = {
    "默认": {},
    "大字": dict(font_size=72, y=850, row_gap=122),
    "紧凑": dict(font_size=52, y=890, row_gap=92),
    "靠下": dict(font_size=62, y=880, row_gap=100),
}
AUDIO = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aif", ".aiff"}
IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEOS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
# 自己吹的录音只当音轨用，不参与“原曲/伴奏”的自动识别。
BACKGROUND_TAGS = ("封面", "背景", "cover", "background", "壁纸", "wallpaper")
SCORE_IMAGE_TAGS = ("谱", "tab", "score", "简谱", "吉他", "五线")
STYLE_PREVIEW = "样式预览.png"
TAKE_TAGS = ("录音", "口琴", "harmonica", "record", "take", "演奏")


# 向主程序注册 auto 和 review；生成工程与人工校时可以分两次运行。
def _slug(name):
    # 歌名会进文件名：去掉 Windows 不允许的字符，空名回退到“未命名”。
    text = "".join(c for c in str(name) if c not in '\\/:*?"<>|').strip()
    return text or "未命名"


LOG_PATH = [None]


def _log(text):
    path = LOG_PATH[0]
    if path is None:
        return
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{time.strftime('%H:%M:%S')}] {text}\n")
    except OSError:
        pass


def _progress(percent, text=""):
    # 网页工作台按行读取这段进度；同时写进工程的 run.log。
    _log(f"{int(percent)}% {text}".rstrip())
    print(f"PROGRESS {int(percent)} {text}".rstrip(), flush=True)


def register(commands):
    auto = commands.add_parser("auto", help="song folder -> timed compact score and video, offline")
    auto.add_argument("folder", type=Path)
    auto.add_argument("--out", type=Path, help="default: existing project directory or the song folder")
    for key in ("score", "original", "backing", "background"):
        auto.add_argument("--" + key, type=Path, help="input path, relative to song folder or absolute")
    auto.add_argument("--no-quantize", action="store_true", help="keep raw audio timing instead of snapping to the beat grid")
    auto.add_argument("--no-video", action="store_true", help="export timing, ASS and MIDI only")
    auto.add_argument("--background-video", type=Path, help="looping video used as the background")
    auto.add_argument("--alpha", action="store_true", help="also export score_alpha.mov (ProRes 4444 + alpha)")
    auto.add_argument("--alpha-preview", action="store_true", help="also export score_alpha.webm (VP9 + alpha)")
    auto.add_argument("--alpha-png", action="store_true", help="also export a PNG sequence with alpha")
    auto.add_argument("--record", type=Path, help="recording used as the audio for the recording video")
    auto.add_argument("--title", help="song name used in output file names (default: folder name)")
    auto.add_argument("--style", choices=tuple(STYLES), default="默认", help="layout preset")
    auto.add_argument("--font-size", type=int, help="override the score font size")
    auto.add_argument("--fps", type=int, default=30, help="video frame rate (default 30)")
    auto.add_argument("--size", default="1920x1080", help="video size like 1920x1080 or 3840x2160")
    auto.add_argument("--badge", action="store_true", help="keep a BPM/key badge on screen")
    auto.add_argument("--all", action="store_true", help="also export the jianpu PDF and the PNG sequence")
    auto.add_argument("--export", help="comma list: jianpu,video,record,alpha")
    auto.add_argument("--fit", choices=("cover", "contain", "stretch", "blur", "tile",
                             "铺满（裁切）", "完整（黑边）", "拉伸", "模糊铺底", "平铺"),
                      default="cover", help="how the background image fills the frame")
    auto.add_argument("--reanalyze", action="store_true", help="recompute an automatic project without manual edits")
    auto.add_argument("--midi-write", choices=("new", "replace"), help=argparse.SUPPRESS)
    auto.add_argument("--bpm", type=float, help="override detected count-in tempo")
    auto.add_argument("--source-shift", type=int, help="override detected score-to-recording shift in semitones")
    review = commands.add_parser("review", help="open the offline timing editor")
    review.add_argument("project", type=Path, help="output folder or notes.json")
    review.add_argument("--original", type=Path, help="reference recording for an older project without an original path")
    review.add_argument("--no-browser", action="store_true", help="print the local URL without opening it")
    review.add_argument("--practice", action="store_true", help="open the keyboard practice page")


# 候选文件数量有歧义或缺文件时，提示使用者用对应参数指定。
def _one(files, role):
    if len(files) != 1:
        names = ", ".join(p.name for p in files) or "(none)"
        raise ValueError(f"Specify --{role} explicitly. Candidates: {names}")
    return files[0]


def score_title_warning(folder, score, original):
    """同一系列的曲名明确不同时提醒核对。通用文件名和用户自定义别名仍可使用。"""
    if not score or not original:
        return ""
    name = folder.name.casefold()
    audio_names = {name, f"{name} 原曲", f"{name} 原曲+伴奏", f"{name} original"}
    if original.stem.casefold() not in audio_names:
        return ""
    series, _, title = folder.name.partition(" ")
    score_series, _, score_title = score.stem.partition(" ")
    score_title = score_title.strip()
    if not title or not score_title or series.casefold() != score_series.casefold():
        return ""
    if score_title.casefold() in {"谱子", "简谱", "曲谱", "口琴谱", "score", "tab"}:
        return ""
    if title.casefold() in score_title.casefold() or score_title.casefold() in title.casefold():
        return ""
    return f"谱子文件名是《{score_title}》，原曲文件名是《{title}》。请核对是否为同一首曲子。"


def score_candidates(folder, files):
    """优先同名谱子。其余 TXT 只有一个时也支持自动选择。"""
    texts = [path for path in files if path.suffix.lower() == ".txt"]
    named = [path for path in texts if path.stem.casefold() == folder.name.casefold()]
    return named or texts


def recording_files(files):
    return [p for p in files if p.suffix.lower() in AUDIO and any(t in p.stem.lower() for t in TAKE_TAGS)]


def _audio_assets(files, original=None, backing=None):
    audio = [p for p in files if p.suffix.lower() in AUDIO]
    takes = recording_files(audio)
    if takes and len(takes) < len(audio):
        audio = [p for p in audio if p not in takes]
    if original is None and backing is None and len(audio) == 1:
        # 包括入库时命名为「原曲+伴奏」的单音轨。
        return audio[0], audio[0]
    explicit_original = original is not None
    # 显式路径优先，其次用文件名标记识别伴奏，最后才在剩余音频中找原曲。
    if backing is None:
        candidates = [p for p in audio if p != original and
                      any(tag in p.stem.lower() for tag in ("伴奏", "backing", "off vocal", "karaoke"))]
        if candidates:
            backing = _one(candidates, "backing")
    if original is None:
        candidates = [p for p in audio if p != backing]
        named = [p for p in candidates if any(tag in p.stem.lower() for tag in ("原曲", "original"))]
        original = _one(named or candidates, "original")
    if backing is None and len(audio) > 1 and not explicit_original:
        remaining = [p for p in audio if p != original]
        if remaining:
            raise ValueError("Multiple recordings: specify --original and --backing, or just --original to use it alone.")
    return original, backing or original


def _background_asset(files):
    images = [p for p in files if p.suffix.lower() in IMAGES and p.name != STYLE_PREVIEW]
    # 曲谱扫描件常和背景图放在一起；优先名字带「封面/背景」的图，并排除文件名含「谱」的谱面扫描。
    named = [p for p in images if any(tag in p.stem.lower() for tag in BACKGROUND_TAGS)]
    rest = [p for p in images if p not in named and not any(tag in p.stem.lower() for tag in SCORE_IMAGE_TAGS)]
    return _one(named or rest, "background") if named or rest else None


def _assets(args):
    root = args.folder.resolve()
    # 只扫描歌曲目录的顶层文件，避免把旧输出目录里的文本识别成输入谱。
    files = sorted(p for p in root.iterdir() if p.is_file())

    def explicit(path):
        asset = (root / path).resolve()
        if not asset.is_file():
            raise ValueError(f"Missing input file: {asset}")
        return asset

    score = explicit(args.score) if args.score else _one(score_candidates(root, files), "score")
    original, backing = _audio_assets(files, explicit(args.original) if args.original else None,
                                     explicit(args.backing) if args.backing else None)
    background = getattr(args, "background_video", None) or args.background
    return score, original, backing, explicit(background) if background else _background_asset(files)


def project_media(doc, data, folder=None):
    """读取工程素材路径，并在歌曲搬迁后按本目录的文件补齐旧路径。"""
    doc = doc.resolve()
    root = folder.resolve() if folder is not None else source_dir(doc)
    media = {}
    for key in ("original", "backing", "background"):
        value = data.get(key)
        if not isinstance(value, str) or not value:
            continue
        saved = Path(value.replace("\\", "/"))
        candidates = (doc.parent / saved, root / saved.name)
        for candidate in candidates:
            if candidate.is_file():
                media[key] = candidate.resolve()
                break
    if not data.get("original") and "backing" in media:
        media["original"] = media["backing"]
    files = sorted(path for path in root.iterdir() if path.is_file()) if root.is_dir() else []
    if "original" not in media or "backing" not in media:
        takes = recording_files(files)
        try:
            original, backing = _audio_assets([p for p in files if p not in takes],
                                             media.get("original"), media.get("backing"))
            media.update(original=original, backing=backing)
        except ValueError:
            pass  # 未识别的音轨留空，工作台可继续显示已识别的素材。
    if "background" not in media:
        try:
            background = _background_asset(files)
            if background:
                media["background"] = background
        except ValueError:
            pass
    return media


@contextmanager
def atomic_output(path, mode, **options):
    stream = tempfile.NamedTemporaryFile(mode, dir=path.parent, delete=False, **options)
    temporary = Path(stream.name)
    try:
        with stream:
            yield stream
        # Windows 上目标文件正被校时页或杀毒软件读取时，改名会短暂报“拒绝访问”，重试几次再放弃。
        for attempt in range(6):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if attempt == 5:
                    raise ValueError(f"无法写入 {path}，请先关闭正在读取它的校时页或其他程序。") from None
                time.sleep(.2)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, value):
    with atomic_output(path, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def write_project(path, data):
    write_json(path, order_project(data))


def write_binary(path, payload):
    with atomic_output(path, "wb") as stream:
        stream.write(payload)


def notes_csv_bytes(data):
    confirmed, _, calibrated = calibration_state(data)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(("乐句", "简谱", "谱面音高", "MIDI 音高", "起音（秒）", "收音（秒）",
                     "起音拍位", "时值（拍）", "乐句校准", "整曲校准"))
    overall = "已校准" if calibrated else "未校准"
    for note in data["notes"]:
        phrase = note.get("phrase", 1)
        writer.writerow((phrase, note.get("label"), note["pitch"], note.get("backing_pitch", note["pitch"]),
                         note["start"], note["end"], note.get("beat_start"), note.get("beats"),
                         "已确认" if phrase in confirmed else "待确认", overall))
    return stream.getvalue().encode("utf-8-sig")


def export_notes_csv(doc):
    """把磁盘上最新保存的工程导出成同目录的 CSV。"""
    target = doc.with_suffix(".csv")
    with project_lock(doc.parent):
        data = read_project(doc)
        write_binary(target, notes_csv_bytes(data))
    return target


def save_midi_project(doc, data):
    """调用方持有工程锁。工程写入失败时恢复旧 MIDI。"""
    payload = project_midi_bytes(data)
    target = doc.with_name("melody.mid")
    try:
        previous = target.read_bytes()
    except FileNotFoundError:
        previous = None
    if previous == payload:
        write_project(doc, data)
        return
    write_binary(target, payload)
    try:
        write_project(doc, data)
    except (OSError, ValueError, TypeError):
        if previous is None:
            target.unlink(missing_ok=True)
        else:
            write_binary(target, previous)
        raise


def check_midi_generation(out, mode):
    doc = out / "notes.json"
    ready = doc.is_file()
    if ready and calibration_state(read_project(doc))[2]:
        raise ValueError("整曲 MIDI 已校准，不能重新生成。可使用新的输出目录。")
    if mode != "replace" and (ready or (out / "melody.mid").is_file()):
        raise ValueError("输出目录已有 MIDI 或时间表，请确认备份后再生成。")


def backup_midi_project(out):
    """在工程锁内备份上一次生成的文件。时间戳和随机后缀允许连续生成。"""
    paths = [out / name for name in ("melody.mid", "notes.json", "score.ass")]
    if not any(path.is_file() for path in paths[:2]):
        return None
    folder = out / "backups"
    folder.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with tempfile.TemporaryDirectory(prefix=".midi-", dir=folder) as temporary:
        staged = Path(temporary)
        for path in paths:
            if path.is_file():
                shutil.copy2(path, staged / path.name)
        target = folder / f"midi-{stamp}-{staged.name.removeprefix('.midi-')}"
        staged.rename(target)
    return target


# 分块计算文件内容的 SHA-256；只改文件名或移动目录不会改变内容指纹。
def _fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def project_lock(directory):
    # 锁由操作系统持有，句柄关闭时释放；磁盘上留有 .workflow.lock 并不表示仍有任务运行。
    with (directory / ".workflow.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BlockingIOError("工程正在生成或保存，请完成后重试。") from exc
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BlockingIOError("工程正在生成或保存，请完成后重试。") from exc
        yield


def run(args):
    args.quantize = not getattr(args, "no_quantize", False)
    inputs = _assets(args)
    _progress(5, '已找到素材')
    if args.bpm is not None and (not math.isfinite(args.bpm) or args.bpm <= 0):
        raise ValueError("BPM must be positive.")
    out = (args.out or output_dir(args.folder, "")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    # 生成过程与校时页的保存请求使用同一把工程锁。
    with project_lock(out):
        if getattr(args, "midi_write", None):
            check_midi_generation(out, args.midi_write)
        _generate(args, inputs, out)


def _generate(args, inputs, out):
    LOG_PATH[0] = out / "run.log"
    _log(f"开始：{args.folder} -> {out}")
    title = _slug(getattr(args, "title", None) or args.folder.name)
    score, original, backing, background = inputs
    warning = score_title_warning(args.folder.resolve(), score, original)
    if warning:
        _log(warning)
        print(warning, flush=True)
    hashes = {p: _fingerprint(p) for p in {score, original, backing, background} if p is not None}
    # 签名按谱、原曲、成片音轨、背景的固定顺序记录内容指纹，还记录 BPM 与移调覆盖值。
    signature = dict(files=[hashes.get(p) for p in (score, original, backing, background)],
                     bpm=args.bpm, source_shift=args.source_shift)
    doc = out / "notes.json"
    saved = doc.exists()
    migrated = False
    if saved:
        stored = read_project(doc)
        data = compact_project(stored)
        migrated = data != stored or tuple(data) != tuple(stored)
        protected = data.get("timing_edited") or data["calibrated_phrases"]
        if args.reanalyze and ("auto_inputs" not in data or protected):
            raise ValueError("Keep the edited timing: choose a new --out for fresh analysis.")
        if not args.reanalyze and data.get("auto_inputs") != signature:
            old = data.get("auto_inputs") or {}
            same_inputs = all(old.get(key) == signature.get(key) for key in ("files", "bpm", "source_shift"))
            # 网页已确认替换时，可用更正后的谱面重算无人工校时的工程。落盘前会备份旧产物。
            confirmed_replace = getattr(args, "midi_write", None) == "replace"
            if not protected and (confirmed_replace or (same_inputs and old.get("files"))):
                print("Inputs changed: recomputing timing.", flush=True)
                args.reanalyze = True
            else:
                raise ValueError("Inputs or settings differ from the saved project. Choose a new --out directory.")
    # 已有匹配工程直接使用保存的起止时间；重新分析前会检查手工核对记录。
    reuse = saved and not args.reanalyze
    if reuse:
        print("Using saved timing and manual edits.", flush=True)
    else:
        args.score, args.original, args.backing = score, original, backing
        args.do, args.score_on_original = "C4", False
        args.same_timeline, args.backing_shift = original == backing, "auto"
        args.source_shift = "auto" if args.source_shift is None else str(args.source_shift)
        print("Estimating tempo, register and note times locally...", flush=True)
        _progress(10, '正在分析音频')
        try:
            data, _ = align_recordings(args, {}, automatic=True)
        except (ImportError, FileNotFoundError) as exc:
            raise ValueError(f"Check the local automatic-mode dependencies in README.md: {exc}") from exc
        _progress(70, '逐音时间已算好')
        data.update(auto_inputs=signature, layout=LAYOUT.copy(), title=title)
        # 只补足首音前缺少的倒数时间。如果音频前奏已经有三拍，新增静音为零。
        data["intro_seconds"] = max(0., round(3*data["beat_seconds"] - data["notes"][0]["start"], 2))
    assets = {"backing": backing, "original": original}
    if background:
        assets["background"] = background
    moved = False
    for key, path in assets.items():
        try:
            relative = os.path.relpath(path, out)
        except ValueError:  # different Windows volumes
            relative = str(path)
        moved |= data.get(key) != relative
        data[key] = relative
    # lead 指字幕预显，intro_seconds 指新增静音。后者同时参与字幕时间和音频延迟计算。
    lead = max(2.4, 3*data["beat_seconds"])
    ass = out / "score.ass"
    data.setdefault("layout", {})["badge"] = bool(getattr(args, "badge", False))
    data["title"] = title
    body = make_ass(data, lead, 160)
    body += badge_event(data, data["duration"] + float(data.get("intro_seconds") or 0))
    _progress(78, '字幕已生成')
    guarded_midi = getattr(args, "midi_write", None)
    if guarded_midi:
        backup = backup_midi_project(out)
        if backup:
            print(f"已备份旧工程文件：{backup}", flush=True)
        save_midi_project(doc, compact_project(data))
    elif not reuse or moved or migrated:
        write_project(doc, compact_project(data))
    with atomic_output(ass, "w", encoding="utf-8-sig") as stream:
        stream.write(body)
    if not guarded_midi:
        # 自动工程也导出与成片音轨同零点的 MIDI；有参考谱时按谱面拍位写精确时值。
        write_binary(out / "melody.mid", project_midi_bytes(data))
    print(f"BPM {60/data['beat_seconds']:.2f}, source shift {data['source_shift']:+d}, "
          f"{len(data['notes'])} notes.\n{doc}", flush=True)
    _progress(84, 'MIDI 已导出')
    print(out / "melody.mid", flush=True)
    intro = data.get("intro_seconds", 0)
    wanted = set()
    if getattr(args, "export", None):
        wanted = {part.strip() for part in args.export.split(",") if part.strip()}
    elif getattr(args, "all", False):
        wanted = {"jianpu", "video", "record", "alpha"}
    if getattr(args, "alpha", False) or getattr(args, "alpha_preview", False) or getattr(args, "alpha_png", False):
        _progress(86, '正在导出字幕通道视频')
        if args.alpha:
            master = out / f"{title} 透明通道.mov"
            video(ass, None, master, data["duration"], intro=intro, alpha=True,
                  size=args.size, fps=args.fps,
                  progress=lambda f: _progress(86 + int(2 * f), f'透明通道 {f*100:.0f}%'))
            print(master, flush=True)
        if args.alpha_preview:
            preview = out / f"{title} 透明通道.webm"
            video(ass, None, preview, data["duration"], intro=intro, preview=True,
                  size=args.size, fps=args.fps,
                  progress=lambda f: _progress(87 + int(1 * f), f'透明通道 {f*100:.0f}%'))
            print(preview, flush=True)
        if getattr(args, "alpha_png", False):
            folder = out / f"{title} PNG序列"
            video(ass, None, folder, data["duration"], intro=intro, png=True,
                  size=args.size, fps=args.fps,
                  progress=lambda f: _progress(94 + int(5 * f), f'PNG 序列 {f*100:.0f}%'))
            print(folder, flush=True)
    if "jianpu" in wanted:
        from exports.jianpu import render_file as _render_sheet
        _progress(0, '一键导出：简谱（PNG + PDF）')
        print('导出简谱（PNG + PDF）…', flush=True)
        _render_sheet(doc, out, title, pdf=True)
    if not args.no_video:
        _progress(86, '一键导出 2/4：伴奏视频')
        _progress(90, '正在压制视频')
        is_video = background is not None and background.suffix.lower() in VIDEOS
        clip = out / f"{title} 伴奏视频.mp4"
        video(ass, backing, clip, data["duration"],
              None if is_video else background, intro,
              background_video=background if is_video else None,
              size=args.size, fps=args.fps, fit=args.fit,
              progress=lambda f: _progress(int(f * 100) if wanted else 86 + int(6 * f),
                                           f'正在压制视频 {f*100:.0f}%'))
        print(clip, flush=True)
    record = getattr(args, "record", None)
    if record is not None:
        record = record if record.is_absolute() else (args.folder / record)
        record = record.resolve()
        if not record.is_file():
            raise ValueError(f"录音文件不存在：{record}")
        clip = out / f"{title} 录音视频.mp4"
        _progress(88, '正在压制录音视频')
        is_video_bg = background is not None and background.suffix.lower() in VIDEOS
        video(ass, record, clip, data["duration"],
              None if is_video_bg else background, intro,
              background_video=background if is_video_bg else None,
              size=args.size, fps=args.fps, fit=args.fit,
              progress=lambda f: _progress(int(f * 100) if wanted else 92 + int(3 * f),
                                           f'录音视频 {f*100:.0f}%'))
        print(clip, flush=True)
    if "alpha" in wanted:
        _progress(0, '一键导出：透明 PNG 序列')
        print('导出透明 PNG 序列…', flush=True)
        video(ass, None, out / f"{title} PNG序列", data["duration"], intro=intro, png=True,
              size=args.size, fps=args.fps,
              progress=lambda f: _progress(int(f * 100) if wanted else 96 + int(3 * f),
                                           f'PNG 序列 {f*100:.0f}%'))
        print(out / f"{title} PNG序列", flush=True)
    _progress(100, '完成')


