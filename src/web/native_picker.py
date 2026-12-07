"""在独立进程中打开系统文件对话框，Tk 事件循环留在该进程的主线程。"""

import json
from pathlib import Path
import sys
import tkinter as tk
from tkinter import filedialog


def choose(title, directory, filename, extensions):
    root = tk.Tk()
    try:
        root.withdraw()
        # 透明的置顶父窗口让系统对话框浮在浏览器前方，也避免额外的任务栏窗口。
        root.attributes("-toolwindow", True)
        root.attributes("-alpha", 0)
        root.attributes("-topmost", True)
        root.deiconify()
        root.update()
        options = dict(parent=root, title=title, initialdir=directory)
        if not extensions:
            selected = filedialog.askdirectory(mustexist=True, **options)
        else:
            patterns = tuple(f"*{extension}" for extension in extensions)
            selected = filedialog.askopenfilename(initialfile=filename, filetypes=[("支持的文件", patterns)], **options)
        return str(Path(selected)) if selected else None
    finally:
        root.destroy()


if __name__ == "__main__":
    title, directory, filename, *extensions = sys.argv[1:]
    # stdout 通过管道回传，即使用 pythonw 启动，也能保留带中文的完整路径。
    print(json.dumps(choose(title, directory, filename, extensions)))
