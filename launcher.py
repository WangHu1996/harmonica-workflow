"""Small desktop entry point for a song folder. The CLI remains usable headlessly."""
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from types import SimpleNamespace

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
    pdf_opt = tk.BooleanVar(value=True)
    two_in_one = tk.BooleanVar(value=False)
    events = queue.Queue()
    workers = {}
    review_url = {}
    review_target = {}
    closing = False

    def base_dir():
        text = folder.get().strip()
        if text and Path(text).expanduser().is_dir():
            return Path(text).expanduser()
        return Path(__file__).resolve().parent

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
        sync_record()
        note = "（原曲自带伴奏，已勾选纯音乐）" if single else ""
        status.set(f"已识别：{sheet.name}、{orig.name}{note}")
        refresh_badges()
        sync_buttons()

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
        project = (out / "notes.json").is_file()
        for kind in ("midi", "video"):
            actions[kind].configure(state="normal" if root_ok else "disabled")
        for kind in ("jianpu", "jianpu_pdf", "review", "alpha"):
            actions[kind].configure(state="normal" if project else "disabled")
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

    def refresh_badges():
        out = resolve_out()
        try:
            calib = bool(json.loads((out / "notes.json").read_text(encoding="utf-8-sig")).get("calibrated"))
        except (OSError, ValueError):
            calib = False
        state = {
            "calibrated": calib,
            "midi": (out / "melody.mid").is_file(),
            "jianpu": any(out.glob("简谱_*.png")),
            "video": (out / "score.mp4").is_file(),
            "alpha": (out / f"{song_name()} 透明通道.mov").is_file()
                     or (out / f"{song_name()} 透明通道.webm").is_file()
                     or (out / f"{song_name()} PNG序列").is_dir(),
        }
        names = {"calibrated": "已校准", "midi": "MIDI", "jianpu": "简谱",
                 "video": "视频", "alpha": "字幕通道"}
        for key, label in badge_marks.items():
            label.configure(text=("● " if state[key] else "○ ") + names[key],
                            foreground="#1f7a3f" if state[key] else "#999999")

    def set_default_out(_=None):
        if folder.get():
            out_dir.set(str(Path(folder.get()).expanduser() / "自动出谱"))
    ttk.Button(pane, text="用默认输出目录", command=set_default_out).grid(row=4, column=3, sticky="w", padx=6)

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
        nonlocal workers
        root = Path(folder.get()).expanduser().resolve()
        if not folder.get() or not root.is_dir():
            status.set("请先选择歌曲文件夹。")
            return
        if kind == "review":
            # 每次点击都重开一个校时服务：页面能拿到最新的 html/js，服务自己会弹出浏览器。
            running = workers.get("review")
            if running is not None and running.poll() is None:
                running.terminate()
                workers.pop("review", None)
                review_url.pop("review", None)
        elif busy():
            status.set("已有任务在运行，请等它结束。")
            return
        out = resolve_out()
        if kind in ("review", "jianpu") and not (out / "notes.json").is_file():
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
        if kind in ("midi", "video"):
            argv = exe + ["auto", str(root), "--out", str(out)]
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
            argv = exe + ["jianpu", str(out)]
            if kind == "jianpu_pdf" or pdf_opt.get():
                argv.append("--pdf")
            if title.get().strip():
                argv += ["--title", title.get().strip()]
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
            argv = exe + ["render", str(out / "notes.json"), flag]
        else:
            argv = exe + ["review", str(out)]
        out.mkdir(parents=True, exist_ok=True)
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
                    "review": "正在打开本地校时页…"}[kind])
        if kind != "review":
            for button in gen_buttons:
                button.configure(state="disabled")

        def read_output():
            for line in proc.stdout:
                if "http://127.0.0.1:" in line and kind == "review":
                    review_url["review"] = line.split()[0]
                events.put(("log", line))
            events.put(("exit", (kind, proc.wait())))
        threading.Thread(target=read_output, daemon=True).start()

    gen_buttons = []
    actions = {}
    def add_button(text, kind):
        button = ttk.Button(buttons, text=text, command=lambda: launch(kind))
        button.pack(side="left", padx=(0, 8))
        gen_buttons.append(button)
        actions[kind] = button
    add_button("生成动态谱（MIDI）", "midi")
    add_button("简谱图片", "jianpu")
    add_button("简谱 PDF", "jianpu_pdf")
    ttk.Checkbutton(buttons, text="导出 PDF", variable=pdf_opt).pack(side="left", padx=(0, 8))
    add_button("生成伴奏视频", "video")
    record_button = ttk.Button(buttons, text="生成录音视频", command=lambda: launch("record"), state="disabled")
    record_button.pack(side="left", padx=(0, 8))
    actions["record"] = record_button
    add_button("导出字幕通道", "alpha")
    ttk.Label(buttons, text="通道格式").pack(side="left")
    ttk.Combobox(buttons, textvariable=channel, values=("PNG 序列", "ProRes 4444", "VP9 预览"),
                 state="readonly", width=11).pack(side="left")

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

    actions["review"] = ttk.Button(opens, text="试听与校时", command=lambda: launch("review"))
    actions["review"].pack(side="left", padx=(0, 8))
    open_map = {}
    for key, text, command in (
        ("video", "打开伴奏视频", open_video),
        ("recording", "打开录音视频", open_recording),
        ("jianpu", "打开简谱", open_jianpu),
        ("out", "打开输出目录", lambda: open_path(resolve_out(), "输出目录还不存在，请先生成一次。")),
        ("song", "打开歌曲目录", lambda: open_path(Path(folder.get()).expanduser(), "请先选择歌曲文件夹。")),
    ):
        button = ttk.Button(opens, text=text, command=command)
        button.pack(side="left", padx=(0, 8))
        open_map[key] = button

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
                    continue
                log.configure(state="normal")
                log.insert("end", item)
                log.see("end")
                log.configure(state="disabled")
            else:
                action, code = item
                if not busy():
                    for button in gen_buttons:
                        button.configure(state="normal")
                refresh_badges()
                sync_buttons()
                if code == 0:
                    progress.configure(value=100)
                    percent.set("100%")
                    done = {"midi": "动态谱已生成（notes.json / melody.mid / score.ass）。",
                            "video": "伴奏视频已生成。",
                            "jianpu": "简谱图片已导出。", "jianpu_pdf": "简谱 PDF 已导出。",
                            "alpha": "字幕通道视频已导出（score_alpha.mov / .webm）。",
                            "record": "录音视频已生成（score_recording.mp4）。",
                            "review": "校时页已关闭。"}[action]
                    status.set(done)
                else:
                    status.set("操作未完成，请查看下方日志。")
        if closing and all(proc.poll() is not None for proc in workers.values()):
            window.destroy()
        else:
            window.after(120, poll)
    # 关闭窗口时结束试听服务；正在生成的进程继续运行，退出后才销毁窗口。
    def close():
        nonlocal closing
        closing = True
        window.withdraw()
        for kind, proc in workers.items():
            if kind == "review" and proc.poll() is None:
                proc.terminate()
    window.protocol("WM_DELETE_WINDOW", close)
    sync_buttons()
    poll()
    window.mainloop()
