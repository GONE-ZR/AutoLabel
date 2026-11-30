# -*- coding: utf-8 -*-
"""AutoLabel 桌面版打包入口（PyInstaller）。

两个角色，由命令行参数决定：
    无参数 / 其他参数  → GUI 模式：执行 launcher.pyw（启动画面 → 等后端就绪 → 原生窗口）
    --server           → 后端模式：执行 app.main()（只跑 waitress，不开窗口）

为什么需要这一层：
    打包后 app.py 不再是磁盘上的独立文件，launcher.pyw 原先的
    `subprocess.Popen([python.exe, "app.py"])` 会退化成「用 EXE 启 EXE 并传 app.py
    字符串参数」，后端根本不会启动（sys.executable 指向 EXE 自身）。
    改为「EXE 自调用 + --server 分派」：既保留子进程隔离（后端崩了不影响外壳），
    又不需要把后端单独打成第二个 EXE。详见 docs/FOUND_BUGS.md BUG-02。

关于下面这批"看似没用"的 import：
    launcher.pyw 是运行期用 runpy 动态执行的，PyInstaller 的静态分析**看不到**
    它内部的 import。所以必须在这里显式 import 一遍，否则打包后会在启动器里抛
    ModuleNotFoundError（而且因为无控制台，完全看不到任何提示）。删之前请先读
    docs/PACKAGING_NOTES.md。
"""
import contextlib
import json              # noqa: F401  launcher: /api/me 健康检查的 JSON 解析
import math              # noqa: F401  launcher: 启动画面几何计算
import os
import runpy
import socket            # noqa: F401  launcher: 端口探测
import subprocess        # noqa: F401  launcher: 启动后端子进程
import sys
import time              # noqa: F401  launcher: 计时与超时
import urllib.request    # noqa: F401  launcher: 就绪轮询
import webbrowser        # noqa: F401  launcher: WebView2 缺失时回退浏览器

# 条件依赖：缺失时 launcher.pyw 各自有降级分支，但打包仍需把它们收进包
with contextlib.suppress(ImportError):
    import tkinter         # noqa: F401
    import tkinter.font    # noqa: F401

with contextlib.suppress(ImportError):
    import ctypes          # noqa: F401

with contextlib.suppress(ImportError):
    import winreg          # noqa: F401

# pywebview：注意「包名是 pywebview，模块名是 webview」，import 的是后者。
# launcher.pyw 用它开原生窗口（Edge WebView2 后端）。缺了它不会报错，只会静默回退到
# webbrowser.open()——打包后表现为「双击后弹出系统浏览器」，很容易被误判成"打包坏了"。
# 平台子模块必须显式列出，因为 webview 内部是按平台动态 import 的，静态分析看不到。
with contextlib.suppress(ImportError):
    import webview                             # noqa: F401
    import webview.platforms.edgechromium      # noqa: F401  Windows / Edge WebView2 后端


def _base_dir() -> str:
    """打包态取 PyInstaller 的 _MEIPASS（onedir 下即 _internal）；源码态取本文件目录。"""
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def _selftest() -> int:
    """打包后自检：把关键依赖的可用性写进文件，用于验证产物完整性。

    为什么需要它：打包成 console=False 后没有任何 stdout，`import webview` 失败
    只会静默回退浏览器，`import torch` 失败只会让推理报错——都看不见。这个命令
    把结果写到 %TEMP%\\autolabel_selftest.txt，是排查打包产物问题的唯一低门槛手段。

    用法：AutoLabel.exe --selftest
    """
    import traceback

    lines = [
        "AutoLabel 打包自检",
        "时间      : " + time.strftime("%Y-%m-%d %H:%M:%S"),
        "exe       : " + sys.executable,
        "frozen    : %r" % (getattr(sys, "frozen", False),),
        "_MEIPASS  : %r" % (getattr(sys, "_MEIPASS", "(none)"),),
        "_base_dir : " + _base_dir(),
        "-" * 70,
    ]

    checks = [
        ("webview 模块", lambda: getattr(__import__("webview"), "__file__", "?")),
        ("webview edgechromium 后端",
         lambda: (__import__("webview.platforms.edgechromium", fromlist=["_"]), "ok")[1]),
        ("pythonnet / clr", lambda: (__import__("clr"), "ok")[1]),
        ("torch", lambda: __import__("torch").__version__),
        ("torch.cuda 可用", lambda: __import__("torch").cuda.is_available()),
        ("GPU 型号", lambda: __import__("torch").cuda.get_device_name(0)),
        ("ultralytics", lambda: __import__("ultralytics").__version__),
        ("flask", lambda: getattr(__import__("flask"), "__version__", "n/a")),
        ("waitress", lambda: (__import__("waitress"), "ok")[1]),
        ("launcher.pyw 存在", lambda: os.path.isfile(os.path.join(_base_dir(), "launcher.pyw"))),
        ("static/ 存在", lambda: os.path.isdir(os.path.join(_base_dir(), "static"))),
        ("templates/ 存在", lambda: os.path.isdir(os.path.join(_base_dir(), "templates"))),
        ("weights/ 存在", lambda: os.path.isdir(os.path.join(_base_dir(), "weights"))),
    ]

    for name, fn in checks:
        try:
            lines.append("[OK]   %-30s %s" % (name, fn()))
        except Exception as e:  # noqa: BLE001
            lines.append("[FAIL] %-30s %s: %s" % (name, type(e).__name__, e))
            lines.append("       " + traceback.format_exc(limit=2).replace("\n", "\n       "))

    text = "\n".join(lines) + "\n"
    out = os.path.join(os.environ.get("TEMP") or ".", "autolabel_selftest.txt")
    with contextlib.suppress(OSError):
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
    return 0


def main() -> int:
    if "--selftest" in sys.argv[1:]:
        return _selftest()

    if "--server" in sys.argv[1:]:
        # 清掉参数：app.py 不应看到 --server
        sys.argv = [sys.argv[0]]
        # 复刻 app.py 在 `python app.py` 时由 __main__ 块完成的日志初始化。
        # 打包后走的是 entry.py → app.main()，根本不经过那个块，于是 root logger
        # 停在默认的 WARNING 级别：app.main() 里所有 log.info 全被丢弃，
        # RotatingFileHandler 虽然把 autolabel.log 建出来了，但永远写不进内容——
        # 排障时等于没有日志。（实测：打包产物启动后日志文件停留在旧日期）
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
        import logging
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(name)s %(levelname)s %(message)s",
            datefmt="%H:%M:%S")
        import app          # 延迟导入：GUI 模式不必付加载 torch/ultralytics 的代价
        app.main()
        return 0

    gui = os.path.join(_base_dir(), "launcher.pyw")
    if not os.path.isfile(gui):
        # 打包漏了 launcher.pyw（spec 的 datas 没配好）时给明确提示，而不是静默失败
        with contextlib.suppress(Exception):
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0, "启动器文件缺失：\n%s\n\n请检查 build.spec 的 datas 配置。" % gui,
                "AutoLabel 打包错误", 0x10)
        return 2

    runpy.run_path(gui, run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
