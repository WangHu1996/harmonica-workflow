"""Small desktop entry point for a song folder. The CLI remains usable headlessly."""
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk
from types import SimpleNamespace

import commands
import project
import workflow


def _enable_dpi_awareness():
    """按系统 DPI 渲染 Tk。否则在 125%/150% 缩放下打开文件对话框后，窗口布局会突然跳变。"""
    if sys.platform != "win32":
        return
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)   # 系统级 DPI 感知
    except Exception:
        try:
            from ctypes import windll
            windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# Tk 窗口负责选素材、启动任务和展示日志，音频分析与压制在独立进程中运行。
def start(initial=""):
    _enable_dpi_awareness()
    window = tk.Tk()
    window.title("口琴动态谱")
    window.minsize(720, 560)
    pane = ttk.Frame(window, padding=16)
    pane.pack(fill="both", expand=True)
    pane.columnconfigure(1, weight=1)

    folder = tk.StringVar(value=str(initial))
    score = tk.StringVar()
    original = tk.StringVar()
    backing = tk.StringVar()
    out_dir = tk.StringVar()
    background = tk.StringVar()
    record = tk.StringVar()
    title = tk.StringVar()
    channel = tk.StringVar(value="PNG 序列")
    pdf_opt = tk.BooleanVar(value=False)
    style = tk.StringVar(value="默认")
    font_size = tk.StringVar(value="60")
    fps_opt = tk.StringVar(value="30")
    size_opt = tk.StringVar(value="1920x1080")
    fit_opt = tk.StringVar(value="铺满（裁切）")
    badge_opt = tk.BooleanVar(value=True)
    exp_jianpu = tk.BooleanVar(value=True)
    exp_video = tk.BooleanVar(value=True)
    exp_record = tk.BooleanVar(value=True)
    exp_alpha = tk.BooleanVar(value=False)
    FIT = {"铺满（裁切）": "cover", "完整（黑边）": "contain", "拉伸": "stretch",
           "模糊铺底": "blur", "平铺": "tile"}
    two_in_one = tk.BooleanVar(value=False)
    events = queue.Queue()
    workers = {}
    export_next = [False]
    export_was = [False]
    active_kinds = set()
    pulse = [False]
    review_url = {}
    review_target = {}
    closing = False

    def base_dir():
        text = folder.get().strip()
        if text and Path(text).expanduser().is_dir():
            return Path(text).expanduser()
        return Path(__file__).resolve().parent.parent

    def autofill():
        # 选好文件夹后按与命令行相同的规则预填谱子、原曲、伴奏；只有一条音轨时勾「纯音乐」。
        text = folder.get().strip()
        if not text:
            return
        try:
            ns = SimpleNamespace(folder=Path(text).expanduser(), score=None, original=None,
                                 backing=None, background=None)
            sheet, orig, back, _ = workflow._assets(ns)
        except (ValueError, OSError):
            status.set("没有唯一识别出素材，可以手动选择谱子 / 原曲 / 伴奏。")
            return
        score.set(str(sheet))
        original.set(str(orig))
        single = back.resolve() == orig.resolve()
        # 换歌时先清掉上一首的「纯音乐」记忆，避免 sync_single 把新伴奏又覆盖回空。
        was_single[0] = False
        backing_saved[0] = ""
        backing.set("" if single else str(back))
        two_in_one.set(single)
        sync_single()
        root = Path(text).expanduser()
        out_dir.set(str(root / "自动出谱"))
        title.set(root.name)
        # 背景只扫歌曲目录顶层：优先「封面/背景」，排除谱面扫描件。
        media = [p for p in sorted(root.iterdir()) if p.is_file()
                 and p.suffix.lower() in workflow.IMAGES | workflow.VIDEOS]
        named = [p for p in media if any(t in p.stem.lower() for t in workflow.BACKGROUND_TAGS)]
        rest = [p for p in media if p not in named
                and not any(t in p.stem.lower() for t in workflow.SCORE_IMAGE_TAGS)]
        choices = named or rest
        background.set(str(choices[0]) if choices else "")
        takes = [p for p in sorted(root.iterdir()) if p.is_file()
                 and p.suffix.lower() in workflow.AUDIO
                 and any(t in p.stem.lower() for t in ("录音", "record", "take", "演奏"))]
        record.set(str(takes[0]) if takes else "")
        exp_record.set(bool(takes))
        note = "（原曲自带伴奏，已勾选纯音乐）" if single else ""
        status.set(f"已识别：{sheet.name}、{orig.name}{note}")
        try:
            save_last()
        except NameError:
            pass
        try:
            pulse[0] = not pulse[0]
            if active_kinds:
                for key in list(active_kinds):
                    label = badge_marks.get(key)
                    if label is not None:
                        label.configure(fg="#d9822b" if pulse[0] else "#f0b46a")
                window.after(600, tick)
                return
            refresh_badges()
        except Exception as exc:
            status.set(f"状态灯刷新失败：{type(exc).__name__}: {exc}")
        try:
            sync_record()
            sync_buttons()
        except Exception as exc:
            status.set(f"已识别素材，但按钮状态刷新失败：{exc}")

    def row(label, var, kind, line, extra=None, after=None, browse=True):
        ttk.Label(pane, text=label).grid(row=line, column=0, sticky="w", pady=3)
        entry = ttk.Entry(pane, textvariable=var)
        entry.grid(row=line, column=1, sticky="ew", pady=3, padx=6)
        def pick():
            # 对话框默认从工程目录（或已选的歌曲目录）打开。
            options = dict(title=label, initialdir=str(base_dir()), parent=window)
            if kind == "dir":
                chosen = filedialog.askdirectory(**options)
            else:
                chosen = filedialog.askopenfilename(**options)
            if chosen:
                var.set(chosen)
                if after:
                    after()
        button = None
        if browse:
            button = ttk.Button(pane, text="选择…", width=7, command=pick)
            button.grid(row=line, column=2, sticky="w")
        if after and kind == "dir":
            entry.bind("<Return>", lambda _e: after())
        if extra:
            extra(pane, line)
        return entry, button

    row("歌曲文件夹", folder, "dir", 0, after=autofill)
    original_entry, _ = row("原曲", original, "file", 1,
        lambda p, l: ttk.Checkbutton(p, text="纯音乐", variable=two_in_one,
                                     command=lambda: sync_single()).grid(row=l, column=3, sticky="w", padx=6))
    row("谱子", score, "file", 2)
    backing_entry, backing_button = row("伴奏", backing, "file", 3)
    row("输出目录", out_dir, "dir", 4)
    row("歌名", title, "file", 5, browse=False)
    row("背景图片/视频", background, "file", 6)
    row("录音（口琴）", record, "file", 7)
    ttk.Label(pane, text="留空时用「歌曲文件夹\\自动出谱」；勾选纯音乐后伴奏框自动跟随原曲并置灰。",
              foreground="#555").grid(row=8, column=0, columnspan=4, sticky="w", pady=(2, 6))

    backing_saved = [""]
    was_single = [False]

    def sync_single():
        single = two_in_one.get()
        if single:
            if not was_single[0]:
                backing_saved[0] = backing.get()
            backing.set(original.get())
            backing_entry.configure(state="disabled")
            backing_button.configure(state="disabled")
        else:
            backing_entry.configure(state="normal")
            backing_button.configure(state="normal")
            if was_single[0]:
                backing.set(backing_saved[0])
        was_single[0] = single

    # 勾选纯音乐后，改了原曲路径，伴奏跟着变。
    original.trace_add("write", lambda *_: two_in_one.get() and backing.set(original.get()))

    def sync_record():
        sync_buttons()

    record.trace_add("write", lambda *_: sync_record())

    def sync_buttons():
        if busy():
            return
        root_ok = bool(folder.get().strip()) and Path(folder.get()).expanduser().is_dir()
        out = resolve_out()
        has_project = (out / "notes.json").is_file()
        for kind in ("midi", "video"):
            actions[kind].configure(state="normal" if root_ok else "disabled")
        for kind in ("csv", "jianpu", "jianpu_pdf", "alpha"):
            actions[kind].configure(state="normal" if has_project else "disabled")
        sync_page_buttons(out, project.read_calibrated(out))
        preview_btn.configure(state="normal" if has_project else "disabled")
        export_btn.configure(state="normal" if has_project else "disabled")
        take_ok = bool(record.get().strip()) and Path(record.get()).expanduser().is_file()
        actions["record"].configure(state="normal" if root_ok and take_ok else "disabled")
        pages = sorted(out.glob(f"{song_name()} 简谱_*.png"))
        has_sheet = bool(pages) or (out / f"{song_name()} 简谱.pdf").is_file()
        exists = {"video": (out / f"{song_name()} 伴奏视频.mp4").is_file(),
                  "recording": (out / f"{song_name()} 录音视频.mp4").is_file(),
                  "jianpu": has_sheet, "out": out.is_dir(),
                  "song": root_ok}
        for key, button in open_map.items():
            button.configure(state="normal" if exists[key] else "disabled")

    def sync_page_buttons(out, calibrated):
        available = (out / "notes.json").is_file() and (out / "melody.mid").is_file()
        actions["review"].configure(state="normal" if available else "disabled")
        actions["practice"].configure(state="normal" if available and calibrated else "disabled")
        page_hint.set("请先生成 MIDI" if not available else "确认整曲已校准后可练习" if not calibrated else "选一句开始练习")

    def refresh_badges():
        out = resolve_out()
        calib, ready = project.read_calibration(out)
        if not busy():
            sync_page_buttons(out, calib)
            calib_on.configure(state="normal" if ready and not calib else "disabled")
            calib_off.configure(state="normal" if calib else "disabled")
        name = song_name()
        state = {
            "calibrated": calib,
            "midi": (out / "melody.mid").is_file(),
            "jianpu": bool(list(out.glob(f"{name} 简谱_*.png"))) or (out / f"{name} 简谱.pdf").is_file(),
            "video": (out / f"{name} 伴奏视频.mp4").is_file(),
            "recording": (out / f"{name} 录音视频.mp4").is_file(),
            "alpha": (out / f"{name} 透明通道.mov").is_file()
                     or (out / f"{name} 透明通道.webm").is_file()
                     or (out / f"{name} PNG序列").is_dir(),
        }
        names = {"calibrated": "校准", "midi": "MIDI", "jianpu": "简谱",
                 "video": "伴奏视频", "recording": "录音视频", "alpha": "字幕通道"}
        for key, label in badge_marks.items():
            ok = bool(state.get(key, False))
            text = ("● " if ok else "○ ") + names.get(key, key)
            if key in active_kinds:
                label.configure(text=text, fg="#d9822b" if pulse[0] else "#f0b46a")
            else:
                label.configure(text=text, fg="#1f7a3f" if ok else "#999999")

    def set_default_out(_=None):
        if folder.get():
            out_dir.set(str(Path(folder.get()).expanduser() / "自动出谱"))

    badges = ttk.Frame(pane)
    badges.grid(row=9, column=0, columnspan=4, sticky="w", pady=(4, 0))
    badge_marks = {}
    for key, name in (("calibrated", "已校准"), ("midi", "MIDI"), ("jianpu", "简谱"),
                      ("video", "视频"), ("alpha", "字幕通道")):
        label = ttk.Label(badges, text="○ " + name)
        label.pack(side="left", padx=(0, 14))
        badge_marks[key] = label

    buttons = ttk.Frame(pane)
    buttons.grid(row=10, column=0, columnspan=4, sticky="w", pady=(4, 0))
    opens = ttk.Frame(pane)
    opens.grid(row=11, column=0, columnspan=4, sticky="w", pady=(2, 4))
    status = tk.StringVar(value="选好文件夹后即可生成。已有时间表时会直接用保存的校时结果。")
    ttk.Label(pane, textvariable=status, wraplength=680).grid(row=12, column=0, columnspan=4, sticky="w")

    progress = ttk.Progressbar(pane, mode="determinate", maximum=100)
    progress.grid(row=13, column=0, columnspan=3, sticky="ew", pady=(6, 0))
    percent = tk.StringVar(value="0%")
    ttk.Label(pane, textvariable=percent, width=6).grid(row=13, column=3, sticky="e")

    log = tk.Text(pane, height=10, width=84, wrap="word", state="disabled")
    log.grid(row=14, column=0, columnspan=4, sticky="nsew", pady=8)
    pane.rowconfigure(14, weight=1)

    def song_name():
        return (title.get().strip() or Path(folder.get()).name or "未命名")

    def resolve_out():
        if out_dir.get().strip():
            return Path(out_dir.get()).expanduser().resolve()
        return Path(folder.get()).expanduser().resolve() / "自动出谱"

    def busy():
        # 校时服务会一直开着，不算“正在生成”，否则生成按钮会被它永久禁用。
        return any(kind != "review" and proc.poll() is None for kind, proc in workers.items())

    def launch(kind):
        if kind == "export":
            export_next[0] = True
            kind = "video"
        nonlocal workers
        root = Path(folder.get()).expanduser().resolve()
        if kind not in ("review", "practice") and (not folder.get() or not root.is_dir()):
            status.set("请先选择歌曲文件夹。")
            return
        page_mode = kind if kind in ("review", "practice") else None
        out = resolve_out()
        if busy():
            status.set("已有任务在运行，请等它结束。")
            return
        if page_mode:
            if not (out / "notes.json").is_file() or not (out / "melody.mid").is_file():
                status.set("请先生成 MIDI。")
                return
            if page_mode == "practice" and not project.read_calibrated(out):
                status.set("请先确认整曲已校准。")
                return
            running = workers.get("review")
            if running is not None and running.poll() is None:
                if review_target.get("review") == str(out):
                    url = review_url.get("review")
                    if url:
                        webbrowser.open(url + ("practice" if page_mode == "practice" else ""))
                    else:
                        status.set("正在启动本地页面…")
                    return
                running.terminate()
                workers.pop("review", None)
                review_url.pop("review", None)
            kind = "review"
        if kind == "jianpu" and not (out / "notes.json").is_file():
            status.set("请先生成一次动态谱（MIDI）或视频。")
            return
        if kind == "video" and (out / "score.mp4").is_file():
            if not messagebox.askyesno("覆盖确认", f"目标目录已有成片：\n{out}\n\n是否重新生成并覆盖？"):
                return
        if kind == "midi" and (out / "notes.json").is_file():
            if not messagebox.askyesno("覆盖确认", f"目标目录已有时间表：\n{out}\n\n是否沿用已有校时并重新生成？"):
                return
        if kind == "jianpu" and any(out.glob("简谱_*.png")):
            if not messagebox.askyesno("覆盖确认", f"目标目录已有简谱：\n{out}\n\n是否重新导出并覆盖？"):
                return
        exe = [sys.executable, "-u", str(Path(__file__).with_name("harmonica.py"))]
        if kind == "preview":
            if not (out / "notes.json").is_file():
                status.set("请先生成一次动态谱（MIDI）。")
                return
            background_text = background.get().strip()
            is_video_bg = Path(background_text).suffix.lower() in (
                ".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v")
            argv = commands.preview_argv(
                exe, out / "notes.json", style=style.get(), font_size=font_size.get(),
                size=size_opt.get(), fit=fit_opt.get(), badge=badge_opt.get(),
                background=background_text or None, background_video=is_video_bg)
        elif kind == "export":
            if not (out / "notes.json").is_file():
                status.set("请先生成一次动态谱（MIDI）。")
                return
            calibrated = project.read_calibrated(out)
            if not calibrated and not messagebox.askyesno(
                    "尚未校准", "这个工程的 MIDI 还没有标记为已校准，\n确定一键导出吗？"):
                return
            argv = exe + ["auto", str(root), "--out", str(out), "--all",
                          "--style", style.get(), "--font-size", font_size.get(),
                          "--fps", fps_opt.get(), "--size", size_opt.get(),
                          "--fit", FIT.get(fit_opt.get(), "cover")]
            if badge_opt.get():
                argv.append("--badge")
            if title.get().strip():
                argv += ["--title", title.get().strip()]
            if score.get().strip():
                argv += ["--score", score.get().strip()]
            if original.get().strip():
                argv += ["--original", original.get().strip()]
            if backing.get().strip():
                argv += ["--backing", backing.get().strip()]
            if background.get().strip():
                flag = "--background-video" if Path(background.get()).suffix.lower() in VIDEOS else "--background"
                argv += [flag, background.get().strip()]
            if record.get().strip() and Path(record.get()).is_file():
                argv += ["--record", record.get().strip()]
        elif kind in ("midi", "video"):
            argv = exe + ["auto", str(root), "--out", str(out), "--style", style.get(),
                          "--font-size", font_size.get(), "--fps", fps_opt.get(),
                          "--size", size_opt.get(), "--fit", FIT.get(fit_opt.get(), "cover")] + (["--badge"] if badge_opt.get() else [])
            if title.get().strip():
                argv += ["--title", title.get().strip()]
            if score.get().strip():
                argv += ["--score", score.get().strip()]
            if original.get().strip():
                argv += ["--original", original.get().strip()]
            if backing.get().strip():
                argv += ["--backing", backing.get().strip()]
            if background.get().strip():
                video_bg = Path(background.get()).suffix.lower() in (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v")
                argv += (["--background-video"] if video_bg else ["--background"]) + [background.get().strip()]
            elif two_in_one.get() and original.get().strip():
                argv += ["--backing", original.get().strip()]
            if kind == "midi":
                argv.append("--no-video")
        elif kind == "record":
            if not Path(record.get()).expanduser().is_file():
                status.set("请先选择录音文件。")
                return
            if (out / f"{song_name()} 录音视频.mp4").is_file() and not messagebox.askyesno(
                    "覆盖确认", f"目标目录已有录音视频：\n{out}\n\n是否重新生成并覆盖？"):
                return
            argv = exe + ["auto", str(root), "--out", str(out), "--no-video",
                          "--record", record.get().strip()]
            if title.get().strip():
                argv += ["--title", title.get().strip()]
            if score.get().strip():
                argv += ["--score", score.get().strip()]
            if original.get().strip():
                argv += ["--original", original.get().strip()]
        elif kind in ("jianpu", "jianpu_pdf"):
            argv = commands.jianpu_argv(exe, out, pdf=(kind == "jianpu_pdf"),
                                       title=title.get().strip() or None)
        elif kind == "alpha":
            if not (out / "notes.json").is_file():
                status.set("请先生成一次动态谱（MIDI）或视频。")
                return
            flags = {"PNG 序列": ("--alpha-png", out / f"{song_name()} PNG序列"),
                     "ProRes 4444": ("--alpha", out / f"{song_name()} 透明通道.mov"),
                     "VP9 预览": ("--alpha-preview", out / f"{song_name()} 透明通道.webm")}
            flag, target = flags[channel.get()]
            if target.exists() and not messagebox.askyesno(
                    "覆盖确认", f"目标位置已有字幕通道素材：\n{target}\n\n是否重新导出并覆盖？"):
                return
            argv = exe + ["render", str(out / "notes.json"), flag,
                          "--fps", fps_opt.get(), "--size", size_opt.get()]
        else:
            argv = exe + ["review", str(out)]
            if page_mode == "practice":
                argv.append("--practice")
        out.mkdir(parents=True, exist_ok=True)
        if export_next[0] and kind == "video":
            picked = []
            if exp_jianpu.get():
                picked.append("jianpu")
            if exp_video.get():
                picked.append("video")
            if exp_record.get() and record.get().strip() and Path(record.get()).is_file():
                picked.append("record")
                argv += ["--record", record.get().strip()]
            if exp_alpha.get():
                picked.append("alpha")
            argv += ["--export", ",".join(picked)]
            if not exp_video.get():
                argv.append("--no-video")
            export_next[0] = False
            export_was[0] = True
            status.set("正在进行一键导出…")
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace",
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        workers[kind] = proc
        if kind == "review":
            review_target["review"] = str(out)
            review_url.pop("review", None)
        progress.configure(value=0)
        percent.set("0%")
        status.set({"midi": "正在生成动态谱…", "video": "正在生成伴奏视频…",
                    "jianpu": "正在导出简谱图片…", "jianpu_pdf": "正在导出简谱 PDF…",
                    "alpha": "正在导出字幕通道视频…",
                    "record": "正在生成录音视频…",
                    "preview": "正在渲染样式预览…",
                    "export": "正在进行一键导出…",
                    "review": "正在打开乐句练习…" if page_mode == "practice" else "正在打开 MIDI 校准…"}[kind])
        if kind != "review":
            for button in gen_buttons:
                button.configure(state="disabled")
            for key in ("jianpu", "video", "recording"):
                if key in open_map:
                    open_map[key].configure(state="disabled")
            lamp_key = {"jianpu_pdf": "jianpu", "record": "recording"}.get(kind, kind)
            if lamp_key in badge_marks:
                active_kinds.add(lamp_key)
                badge_marks[lamp_key].configure(fg="#d9822b")

        def read_output():
            for line in proc.stdout:
                if line.startswith("http://127.0.0.1:") and kind == "review" and workers.get(kind) is proc:
                    review_url["review"] = line.split()[0]
                events.put(("log", line))
            events.put(("exit", (kind, proc.wait())))
        threading.Thread(target=read_output, daemon=True).start()

    # 按工作流分六块：每块一行，顺序是 指示灯 → 操作按钮 → 打开按钮。
    for frame in (badges, buttons, opens):
        frame.destroy()
    stages = ttk.Frame(pane)
    stages.grid(row=9, column=0, columnspan=4, sticky="ew", pady=(4, 0))
    gen_buttons = []
    actions = {}
    open_map = {}
    badge_marks = {}
    order = ("midi", "calibrated", "jianpu", "video", "recording", "alpha")
    titles = {"midi": "MIDI", "calibrated": "校准", "jianpu": "简谱",
              "video": "伴奏视频", "recording": "录音视频", "alpha": "字幕通道"}

    ttk.Style().configure("Big.TButton", font=("Microsoft YaHei UI", 11, "bold"), padding=(20, 8))
    page_row = ttk.Frame(stages)
    page_row.grid(row=0, column=0, sticky="w", pady=(4, 9))
    page_hint = tk.StringVar()
    for kind, label in (("review", "校准 MIDI"), ("practice", "乐句练习")):
        button = ttk.Button(page_row, text=label, command=lambda kind=kind: launch(kind), style="Big.TButton", state="disabled")
        button.pack(side="left", padx=(0, 8))
        actions[kind] = button
        gen_buttons.append(button)
    ttk.Label(page_row, textvariable=page_hint).pack(side="left", padx=(4, 0))

    def stage_row(key):
        frame = ttk.Frame(stages)
        frame.grid(row=order.index(key)+1, column=0, sticky="w", pady=1)
        lamp = tk.Label(frame, text="○ " + titles[key], width=11, anchor="w")
        lamp.pack(side="left")
        badge_marks[key] = lamp
        return frame

    def make(frame, text, command, kind=None, state="normal"):
        button = ttk.Button(frame, text=text, command=command, state=state)
        button.pack(side="left", padx=(0, 8))
        if kind:
            actions[kind] = button
            gen_buttons.append(button)
        return button

    row1 = stage_row("midi")
    make(row1, "生成动态谱（MIDI）", lambda: launch("midi"), "midi")
    make(row1, "导出 CSV", lambda: export_csv(), "csv", state="disabled")

    # 排版参数：去掉样式选择，只留字号/帧率/分辨率。
    row_style = ttk.Frame(stages)
    row_style.grid(row=7, column=0, sticky="w", pady=(6, 0))
    ttk.Label(row_style, text="字号").pack(side="left")
    ttk.Combobox(row_style, textvariable=font_size, values=("48", "52", "56", "60", "64", "72", "80"),
                 state="readonly", width=4).pack(side="left", padx=(2, 10))
    ttk.Label(row_style, text="帧率").pack(side="left")
    ttk.Combobox(row_style, textvariable=fps_opt, values=("24", "25", "30", "50", "60"),
                 state="readonly", width=4).pack(side="left", padx=(2, 10))
    ttk.Label(row_style, text="分辨率").pack(side="left")
    ttk.Combobox(row_style, textvariable=size_opt,
                 values=("1920x1080", "1280x720", "2560x1440", "3840x2160"),
                 state="readonly", width=10).pack(side="left", padx=(2, 10))

    # 背景铺满 / 角标 / 样式预览 单独一行。
    row_fit = ttk.Frame(stages)
    row_fit.grid(row=8, column=0, sticky="w", pady=(4, 0))
    ttk.Label(row_fit, text="铺满").pack(side="left")
    ttk.Combobox(row_fit, textvariable=fit_opt,
                 values=("铺满（裁切）", "完整（黑边）", "拉伸", "模糊铺底", "平铺"),
                 state="readonly", width=10).pack(side="left", padx=(2, 12))
    ttk.Checkbutton(row_fit, text="角标", variable=badge_opt).pack(side="left", padx=(0, 12))
    preview_btn = make(row_fit, "样式预览", lambda: launch("preview"))

    # 一键导出放在最下面，按钮放大。
    row_export = ttk.Frame(stages)
    row_export.grid(row=9, column=0, sticky="w", pady=(10, 4))
    open_map["out"] = make(row_export, "打开输出目录",
                           lambda: open_path(resolve_out(), "输出目录还不存在，请先生成一次。"))
    open_map["song"] = make(row_export, "打开歌曲目录",
                            lambda: open_path(Path(folder.get()).expanduser(), "请先选择歌曲文件夹。"))
    for text, var in (("简谱", exp_jianpu), ("伴奏视频", exp_video),
                      ("录音视频", exp_record), ("字幕通道", exp_alpha)):
        ttk.Checkbutton(row_export, text=text, variable=var).pack(side="left", padx=(0, 8))
    export_btn = ttk.Button(row_export, text="一键导出", style="Big.TButton",
                            command=lambda: launch("export"))
    export_btn.pack(side="left", padx=(12, 0))
    gen_buttons.append(export_btn)

    row2 = stage_row("calibrated")
    calib_on = make(row2, "确认已校准", lambda: set_calibrated(True))
    calib_off = make(row2, "取消已校准", lambda: set_calibrated(False))

    row3 = stage_row("jianpu")
    make(row3, "生成简谱图片", lambda: launch("jianpu"), "jianpu")
    make(row3, "生成简谱 PDF", lambda: launch("jianpu_pdf"), "jianpu_pdf")
    open_map["jianpu"] = make(row3, "打开简谱", lambda: open_jianpu())

    row4 = stage_row("video")
    make(row4, "生成伴奏视频", lambda: launch("video"), "video")
    open_map["video"] = make(row4, "打开伴奏视频", lambda: open_video())

    row5 = stage_row("recording")
    make(row5, "生成录音视频", lambda: launch("record"), "record", state="disabled")
    open_map["recording"] = make(row5, "打开录音视频", lambda: open_recording())

    row6 = stage_row("alpha")
    make(row6, "导出字幕通道", lambda: launch("alpha"), "alpha")
    ttk.Label(row6, text="通道格式").pack(side="left", padx=(6, 2))
    ttk.Combobox(row6, textvariable=channel, values=("PNG 序列", "ProRes 4444", "VP9 预览"),
                 state="readonly", width=11).pack(side="left")

    def export_csv():
        doc = project.notes_path(resolve_out())
        if not doc.is_file():
            status.set("请先生成一次动态谱（MIDI）。")
            sync_buttons()
            return
        try:
            target = workflow.export_notes_csv(doc)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            status.set(f"CSV 导出失败：{exc}")
        else:
            status.set(f"已从保存的校时导出：{target}")

    def set_calibrated(value):
        out = resolve_out()
        if value and not project.read_calibration(out)[1]:
            status.set("请先在校准页确认并保存所有乐句。")
            return
        if not project.set_calibrated(out, value):
            status.set("无法保存整体校准状态，请检查工程文件后重试。")
            return
        refresh_badges()
        sync_buttons()
        status.set("整曲已校准，melody.mid 已更新。" if value else "已取消校准标记。")

    def open_path(path, missing):
        if path.exists():
            if os.name == "nt":
                os.startfile(str(path))   # 用系统关联程序打开：视频进播放器，目录进资源管理器
            else:
                import webbrowser
                webbrowser.open(path.as_uri())
        else:
            status.set(missing)

    def open_video():
        open_path(resolve_out() / f"{song_name()} 伴奏视频.mp4", "还没有伴奏视频，请先点「生成伴奏视频」。")

    def open_recording():
        open_path(resolve_out() / f"{song_name()} 录音视频.mp4", "还没有录音视频，请先点「生成录音视频」。")

    def open_jianpu():
        out = resolve_out()
        pdf = out / f"{song_name()} 简谱.pdf"
        if pdf.is_file():
            open_path(pdf, "")
            return
        pages = sorted(out.glob("简谱_*.png"))
        if pages:
            open_path(pages[0], "")
        else:
            status.set("还没有简谱，请先点「生成简谱」。")


    # 取出日志、进度与退出码；Tk 控件统一由界面线程更新。
    def poll():
        while not events.empty():
            kind, item = events.get_nowait()
            if kind == "log":
                text = item.rstrip("\n")
                if text.startswith("PROGRESS "):
                    parts = text.split(" ", 2)
                    try:
                        value = int(parts[1])
                    except (IndexError, ValueError):
                        value = None
                    if value is not None:
                        progress.configure(value=value)
                        percent.set(f"{value}%")
                        if len(parts) > 2 and parts[2]:
                            status.set(parts[2])
                            text = parts[2]
                            step = ("jianpu" if "简谱" in text else
                                    "alpha" if "PNG" in text or "透明通道" in text else
                                    "recording" if "录音视频" in text else
                                    "video" if "视频" in text else None)
                            if step in badge_marks and step not in active_kinds:
                                active_kinds.clear()
                                active_kinds.add(step)
                                try:
                                    refresh_badges()
                                except Exception:
                                    pass
                    continue
                log.configure(state="normal")
                log.insert("end", item)
                log.see("end")
                log.configure(state="disabled")
            else:
                action, code = item
                active_kinds.clear()
                if export_was[0]:
                    export_was[0] = False
                    if code == 0:
                        messagebox.showinfo("一键导出", "一键导出完成")
                done = {"midi": "动态谱已生成（notes.json / melody.mid / score.ass）。",
                        "video": "伴奏视频已生成。",
                        "jianpu": "简谱图片已导出。", "jianpu_pdf": "简谱 PDF 已导出。",
                        "alpha": "字幕通道视频已导出。",
                        "record": "录音视频已生成。",
                        "preview": "样式预览已生成。",
                    "export": "一键导出完成（视频 / 简谱 / PNG 序列）。",
                    "review": "校时页已关闭。"}.get(action, "已完成。")
                progress.configure(value=100 if code == 0 else 0)
                percent.set("100%" if code == 0 else "0%")
                status.set(done if code == 0 else "操作未完成，请查看下方日志。")
                if code == 0 and action == "preview":
                    open_path(resolve_out() / "样式预览.png", "预览图还没生成。")
                try:
                    refresh_badges()
                    sync_buttons()
                except Exception as exc:  # 状态灯出错也不能挡住按钮恢复
                    for button in gen_buttons:
                        button.configure(state="normal")
                    log.configure(state="normal")
                    log.insert("end", f"[界面刷新失败] {exc}\n")
                    log.configure(state="disabled")
        if closing and all(proc.poll() is not None for proc in workers.values()):
            window.destroy()
        else:
            window.after(120, poll)
    # 关闭窗口时结束试听服务；正在生成的进程继续运行，退出后才销毁窗口。
    def last_path_file():
        return Path(__file__).resolve().parent.parent / ".last.json"

    def save_last():
        project.save_last(folder.get())

    def restore_last():
        saved = project.load_last()
        if saved and Path(saved).is_dir():
            folder.set(saved)
            autofill()

    def close():
        nonlocal closing
        closing = True
        save_last()
        window.withdraw()
        for kind, proc in workers.items():
            if kind == "review" and proc.poll() is None:
                proc.terminate()
    window.protocol("WM_DELETE_WINDOW", close)

    def tick():
        # 校时页里改完校准状态后，主窗口的灯也能在几秒内跟上。
        try:
            refresh_badges()
        except Exception as exc:
            log.configure(state="normal")
            log.insert("end", f"[状态灯刷新失败] {type(exc).__name__}: {exc}\n")
            log.see("end")
            log.configure(state="disabled")
        window.after(3000, tick)

    tick()
    sync_buttons()
    out_dir.trace_add("write", lambda *_: sync_buttons())
    poll()
    restore_last()
    window.mainloop()
