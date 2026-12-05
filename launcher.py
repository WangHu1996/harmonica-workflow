"""Small desktop entry point for a song folder. The CLI remains usable headlessly."""
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk


# Tk 窗口负责选目录、启动任务和展示日志，音频分析与压制在独立进程中运行。
def start(initial=""):
    window = tk.Tk()
    window.title("口琴动态谱")
    pane = ttk.Frame(window, padding=18)
    pane.pack(fill="both", expand=True)
    pane.columnconfigure(0, weight=1)
    folder = tk.StringVar(value=str(initial))
    events = queue.Queue()
    workers = {}
    closing = False
    ttk.Label(pane, text="歌曲文件夹").grid(row=0, column=0, sticky="w")
    ttk.Entry(pane, textvariable=folder, width=64).grid(row=1, column=0, sticky="ew", pady=6)
    def browse():
        selected = filedialog.askdirectory(title="选择包含谱子和原曲的文件夹")
        if selected:
            folder.set(selected)
    ttk.Button(pane, text="选择…", command=browse).grid(row=1, column=1)
    buttons = ttk.Frame(pane)
    buttons.grid(row=2, column=0, columnspan=2, sticky="w", pady=6)
    status = tk.StringVar(value="选好文件夹后即可生成。已有时间表时会直接用保存的校时结果。")
    ttk.Label(pane, textvariable=status, wraplength=560).grid(row=3, column=0, columnspan=2, sticky="w")
    log = tk.Text(pane, height=10, width=76, wrap="word", state="disabled")
    log.grid(row=4, column=0, columnspan=2, sticky="nsew", pady=8)
    pane.rowconfigure(4, weight=1)
    def launch(action):
        root = Path(folder.get()).expanduser().resolve()
        if not folder.get() or not root.is_dir():
            status.set("请选择歌曲文件夹。")
            return
        if action == "review" and not (root/"自动出谱"/"notes.json").is_file():
            status.set("请先生成一次时间表与字幕。")
            return
        # 用操作和歌曲目录共同标识子进程，避免重复点击时为同一首歌启动两个相同任务。
        task = (action, root)
        if task in workers and workers[task].poll() is None:
            status.set("校时页已经打开，可在浏览器中继续。" if action=="review" else "正在生成，请稍候。")
            return
        source = root if action=="auto" else root/"自动出谱"
        proc = subprocess.Popen([sys.executable, "-u", str(Path(__file__).with_name("harmonica.py")), action, str(source)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", env={**os.environ, "PYTHONIOENCODING":"utf-8"},
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        workers[task] = proc
        status.set("正在生成视频…" if action=="auto" else "正在打开本地校时页…")
        # 读取日志可能阻塞，在线程中读出后放入队列；Tk 控件统一由界面线程更新。
        def read_output():
            for line in proc.stdout:
                events.put(("log", line))
            events.put(("exit", (action, proc.wait())))
        threading.Thread(target=read_output, daemon=True).start()
    ttk.Button(buttons, text="生成视频", command=lambda: launch("auto")).pack(side="left")
    ttk.Button(buttons, text="试听与校时", command=lambda: launch("review")).pack(side="left", padx=8)
    # 桌面入口使用 auto 的默认成片路径。
    def open_video():
        path = Path(folder.get()).resolve()/"自动出谱"/"score.mp4"
        if path.is_file():
            import webbrowser
            webbrowser.open(path.as_uri())
        else:
            status.set("请先生成视频。")
    ttk.Button(buttons, text="打开成片", command=open_video).pack(side="left")
    # 取出日志与退出码，再用 after 安排下次检查，让界面可以继续响应操作。
    def poll():
        while not events.empty():
            kind, item = events.get_nowait()
            if kind == "log":
                log.configure(state="normal")
                log.insert("end", item)
                log.see("end")
                log.configure(state="disabled")
            else:
                action, code = item
                status.set(("视频已生成，文件在歌曲目录下的「自动出谱」中。" if action=="auto" else "校时页已关闭。")
                           if code==0 else "操作未完成，请查看下方日志。")
        if closing and all(proc.poll() is not None for (act, _), proc in workers.items() if act=="auto"):
            window.destroy()
        else:
            window.after(120, poll)
    # 关闭窗口时结束试听服务；正在导出的任务继续运行，轮询到其退出后才销毁 Tk 窗口。
    def close():
        nonlocal closing
        closing = True
        window.withdraw()
        for (action, _), proc in workers.items():
            if action == "review" and proc.poll() is None:
                proc.terminate()
    window.protocol("WM_DELETE_WINDOW", close)
    poll()
    window.mainloop()

