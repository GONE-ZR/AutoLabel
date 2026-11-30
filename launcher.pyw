# -*- coding: utf-8 -*-
"""AutoLabel 无控制台启动器（由 pythonw.exe 运行）。

启动时显示一个「美式彩漫」风格的加载窗口（与 AutoLabel 内部 UI 同一套视觉语言：
深色纸底 + 半调网点 + 粗描边 + 硬阴影 + 珊瑚锚点色 + 衬线标题），
后台隐藏启动 app.py；就绪后不再打开浏览器，而是用 pywebview（Edge WebView2）
开启一个原生桌面窗口作为外壳——关窗即退出服务。
若系统缺 WebView2 运行时或 pywebview 不可用，自动回退为打开浏览器。
"""
import json
import math
import os
import socket
import subprocess
import sys
import time

_BOOT_T0 = time.perf_counter()
import urllib.request
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("AUTOLABEL_PORT", "5180") or "5180")
URL = "http://127.0.0.1:%d" % PORT
TITLE = "AutoLabel"

# 与 static/css/app.css 的 dark 主题令牌保持一致
BG = "#0d0c0b"
CARD = "#171412"
CARD_2 = "#1e1a17"
INK = "#f4efe6"
MUTED = "#bdb3a4"
FAINT = "#857c6f"
CORAL = "#ff5a3c"
BLACK = "#000000"
DOT = "#241f1c"
# 字体优先级：优先矢量/无位图缩放的字体，SimSun 只作最后回退（B2.5）
SERIF_CANDIDATES = ("Source Han Serif SC", "Noto Serif CJK SC", "Microsoft YaHei UI",
                    "Microsoft YaHei", "SimSun")
SANS_CANDIDATES = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial")
MONO_CANDIDATES = ("Cascadia Mono", "Consolas", "Courier New")
TITLE_FONT = ("SimSun", 34, "bold")
SANS = "Microsoft YaHei"
MONO = "Consolas"
_MUTEX = None


def _single_instance() -> bool:
    """Windows 命名互斥：双击两次时只让第一个启动器干活，避免起两个 app.py。"""
    global _MUTEX
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _MUTEX = k32.CreateMutexW(None, False, "Local\\AutoLabelLauncher")
        return ctypes.get_last_error() != 183   # ERROR_ALREADY_EXISTS
    except Exception:
        return True


_SHELL_MUTEX = None


def _shell_window_open() -> bool:
    """检测是否已有一个桌面外壳窗口开着（有就不再开第二个页面）。

    互斥体随外壳进程存活：外壳窗口一关（进程退出）自动释放。"""
    global _SHELL_MUTEX
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _SHELL_MUTEX = k32.CreateMutexW(None, False, "Local\\AutoLabelShellWindow")
        return ctypes.get_last_error() == 183   # ERROR_ALREADY_EXISTS = 已有窗口
    except Exception:
        return False


def _data_root() -> str:
    """启动器自己的数据根目录（只用于 launcher 日志落盘）。

    源码态：环境变量 > 指针文件（ROOT/data/data-location.json）> ROOT/data（原逻辑不变）。
    打包态：必须与 _child_env() 给后端设置的 AUTOLABEL_DATA 规则完全一致——
    环境变量 > EXE 同级 <程序目录>-Data（可写探测）> %LOCALAPPDATA%\\AutoLabel\\data。
    旧实现打包态退回 ROOT/data（ROOT 此时是 _MEIPASS = 只读的 _internal 程序目录），
    实测 launcher.log 全部写进了 App/_internal/data/logs 里；装到 Program Files 时
    会因 PermissionError 让启动器直接挂掉。
    """
    env = (os.environ.get("AUTOLABEL_DATA") or "").strip().strip('"')
    if env and os.path.isabs(env) and ".." not in env and not os.path.isfile(env):
        return env
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
        for cand in (base + "-Data",
                     os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                                  "AutoLabel", "data")):
            try:
                os.makedirs(cand, exist_ok=True)
                return cand
            except OSError:
                continue
        return os.path.join(base, "data")
    pointer = os.path.join(ROOT, "data", "data-location.json")
    try:
        with open(pointer, "r", encoding="utf-8") as f:
            root = str(json.load(f).get("data_root", ""))
        if root and os.path.isabs(root) and ".." not in root and not os.path.isfile(root):
            return root
    except (OSError, ValueError):
        pass
    return os.path.join(ROOT, "data")


def _log_dir() -> str:
    d = os.path.join(_data_root(), "logs")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = os.path.join(ROOT, "logs")
        os.makedirs(d, exist_ok=True)
    return d


def _port_open(timeout: float = 0.15) -> bool:
    """先做一次短超时 TCP 探测：端口没开时立刻返回，避免 1 秒多的连接等待卡住动画。"""
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=timeout):
            return True
    except OSError:
        return False


# 本地回环探测必须绕过系统代理与环境变量代理。
# 实测踩坑：当机器上开着 Clash 一类工具（http_proxy=http://127.0.0.1:xxxx，
# 且 NO_PROXY 未包含 127.0.0.1）时，urllib 会把 http://127.0.0.1:5180 也送去代理，
# 代理连不上 upstream 就返回 502，于是「服务明明已经 Serving on 5180，启动器却
# 判定 60 秒未就绪」并弹窗报错。见 docs/FOUND_BUGS.md BUG-09。
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _alive() -> bool:
    if not _port_open(0.15):
        return False
    try:
        with _LOCAL_OPENER.open(URL + "/api/me", timeout=0.8) as r:
            if r.status != 200:
                return False
            return "is_local" in json.loads(r.read().decode("utf-8"))
    except Exception:
        return False


def _python_exe() -> str:
    d = os.path.dirname(sys.executable)
    for name in ("python.exe", "python3.exe"):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return sys.executable


def _server_cmd() -> list:
    """后端启动命令。

    源码态：用启动器同目录的 python.exe 跑 app.py —— 与改造前完全一致，零行为变化。
    打包态（PyInstaller，sys.frozen 为真）：app.py 已不是磁盘上的独立文件，
    `sys.executable` 指向 EXE 自身，此时必须改成「EXE 自己带 --server 参数再起一个
    进程」，由 entry.py 分派到 app.main()。否则会退化成"用 EXE 启 EXE 并传 app.py
    字符串参数"，后端根本不会启动。

    改动原因见 docs/FOUND_BUGS.md BUG-02。
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "--server"]
    return [_python_exe(), "app.py"]


def _child_env() -> dict:
    """给后端子进程准备环境变量。

    1. 关掉 app.py 自己开浏览器（桌面外壳会开窗口，否则会多弹一个浏览器标签）。
    2. 打包态指定数据目录，规则是「跟着程序走」：
       优先用程序目录的同级兄弟目录 <程序目录>-Data（例如程序装在 D:\\AutoLabel，
       数据就在 D:\\AutoLabel-Data），这样 C 盘只留 AppData 里那点系统级缓存。
       若该位置不可写（例如装进了 C:\\Program Files），回退到
       %LOCALAPPDATA%\\AutoLabel\\data，保证任何安装位置都不会因权限崩掉。

    源码态不设置 AUTOLABEL_DATA，仍然使用项目内 data/，开发行为完全不变。
    详见 docs/FOUND_BUGS.md 的 G3 与 docs/PACKAGING_NOTES.md。
    """
    env = dict(os.environ)
    env["AUTOLABEL_NO_BROWSER"] = "1"
    if getattr(sys, "frozen", False) and not (env.get("AUTOLABEL_DATA") or "").strip():
        sibling = os.path.dirname(sys.executable) + "-Data"
        try:
            os.makedirs(sibling, exist_ok=True)
            env["AUTOLABEL_DATA"] = sibling
        except OSError:
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            env["AUTOLABEL_DATA"] = os.path.join(base, "AutoLabel", "data")
    return env


def _tail(path: str, n: int = 12) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-n:]).strip()
    except OSError:
        return ""


def _fallback_error(msg: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, TITLE + " 启动失败", 0x10)
    except Exception:
        pass


# ---------- 原生外壳（pywebview / WebView2） ----------

_SHELL_ENABLED = os.environ.get("AUTOLABEL_NO_SHELL") != "1"
_WEBVIEW2_KEY = r"{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"  # WebView2 Runtime


def _webview2_available() -> bool:
    """WebView2 运行时是否已安装（Win11 自带；缺了就回退浏览器）。"""
    try:
        import winreg
    except ImportError:
        return False
    for hive, path in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients"),
    ):
        try:
            with winreg.OpenKey(hive, path + "\\" + _WEBVIEW2_KEY) as k:
                v = winreg.QueryValueEx(k, "pv")[0]
            if v and v != "0.0.0.0":
                return True
        except OSError:
            continue
    return False


def _set_window_icon(window) -> None:
    """尽力给原生窗口设置 AutoLabel 图标（失败不影响使用）。"""
    ico = os.path.join(ROOT, "static", "icons", "autolabel.ico")
    if not os.path.isfile(ico):
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = int(window.native.Handle)
        IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
        WM_SETICON, ICON_SMALL, ICON_BIG = 0x80, 0, 1
        h_small = user32.LoadImageW(None, ico, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        h_big = user32.LoadImageW(None, ico, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if h_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
        if h_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)
    except Exception:
        pass


def _kill(proc) -> None:
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=8)   # 给后端机会写完当前标注/任务，再强制结束
            except Exception:
                proc.kill()
        except OSError:
            pass


# 原生窗口的第一屏：本地内嵌加载页（无网络请求，毫秒级渲染）。
# 视觉与 app.css 的 dark 令牌一致：深底 + 奶油字 + 珊瑚色进度条。
_LOADER_HTML = """<!doctype html><html><head><meta charset="utf-8">
<style>
html,body{margin:0;height:100%;background:#0d0c0b;overflow:hidden}
.c{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;
   color:#f4efe6;font-family:"Microsoft YaHei UI","Microsoft YaHei",sans-serif;text-align:center}
.t{font-size:40px;font-weight:700;letter-spacing:1px}
.t b{color:#ff5a3c}
.s{margin-top:12px;color:#bdb3a4;font-size:14px}
.bar{margin-top:22px;width:240px;height:6px;background:#241f1c;border-radius:3px;overflow:hidden}
.bar i{display:block;height:100%;width:40%;background:#ff5a3c;border-radius:3px;
       animation:l 1.1s ease-in-out infinite}
@keyframes l{0%{transform:translateX(-110%)}100%{transform:translateX(280%)}}
.hint{position:fixed;bottom:18px;left:0;right:0;color:#857c6f;font-size:11px}
</style></head>
<body><div class="c">
  <div class="t">Auto<b>Label</b></div>
  <div class="s">正在加载标注工作台…</div>
  <div class="bar"><i></i></div>
</div><div class="hint">127.0.0.1:5180</div></body></html>"""


def _open_shell(proc=None) -> None:
    """用原生桌面窗口打开 AutoLabel；不可用时回退为浏览器。"""
    # WebView2（Chromium 内核）会继承系统代理。机器上开着 Clash 一类工具时，
    # 页面加载 http://127.0.0.1:5180 的请求也可能被塞进代理，表现为打开慢、
    # 切换视图卡顿、个别资源加载失败。本地应用没有道理走代理，这里让内核直连。
    # setdefault 是为了不覆盖用户自己设过的启动参数；只影响本进程，不改系统设置。
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--no-proxy-server")
    if _SHELL_ENABLED and _webview2_available():
        try:
            import webview

            # 先加载本地加载页（毫秒级渲染，消除 WebView2 初始化期的空白窗口），
            # 渲染出来后再导航到应用地址——用户看到的是"加载界面 → 应用"的顺序。
            win = webview.create_window(
                TITLE, html=_LOADER_HTML, width=1280, height=840, min_size=(960, 620),
                background_color=BG, text_select=True,
            )
            win.events.loaded += lambda: _set_window_icon(win)

            def _goto_app(w):
                time.sleep(0.35)          # 给加载页留出首帧渲染时间
                for _ in range(10):       # 引擎未就绪时 load_url 可能抛错，重试至多 3 秒
                    try:
                        w.load_url(URL)
                        return
                    except Exception:
                        time.sleep(0.3)

            webview.start(_goto_app, win, gui="edgechromium")
            # start() 返回 = 窗口已关闭：用户点 ✕ = 彻底退出。
            # 结束本启动器拉起的服务；服务若是早前就在跑的（proc=None），
            # 也把占用端口的进程一并结束，绝不在后台挂 residual。
            _kill(proc)
            _kill_port_owner()
            return
        except Exception as e:  # noqa: BLE001
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0, "原生窗口启动失败，已回退为浏览器打开。\n\n%s" % e,
                    TITLE, 0x40)
            except Exception:
                pass
    # 浏览器回退路径不能杀服务（实测 bug）：旧实现在 webbrowser.open() 之后立刻
    # _kill(proc) + _kill_port_owner()——服务刚被打开就被杀掉，浏览器标签只会显示
    # 「无法连接」，WebView2 缺失/异常的机器上整个应用等于不可用。
    # 回退态让服务保持运行：浏览器关标签无法感知，用户可用 stop.bat 停止；
    # 下次双击启动器时 _alive() 会复用既有服务并正常开壳窗口。
    webbrowser.open(URL)


def _run_text(args, timeout: int = 6) -> str:
    """调外部命令并**安全解码**，同时保证不弹控制台窗口。

    两个坑叠在一起（2026-11-10 修复）：
    1. 本进程是 windowed 程序、没有自己的控制台。启动 netstat / tasklist / taskkill
       这类控制台子程序时，Windows 会给它们新建控制台窗口 —— 用户看到的就是
       「退出时黑框闪一下」。所以必须带 CREATE_NO_WINDOW。
    2. 中文 Windows 下这几个命令输出的是 ANSI(GBK) 字节。若 Python 跑在 UTF-8 模式
       （PEP 686 默认值 / PYTHONUTF8=1），subprocess 的 text=True 会按 UTF-8 解码而抛
       UnicodeDecodeError；该异常发生在读取线程里，最终 stdout 变成 None，
       外面那句 except Exception: pass 一吞 —— 端口清理静默失效，后台进程残留。
       因此这里收 bytes，再按 mbcs → utf-8 → gbk 依次尝试解码。
    """
    r = subprocess.run(args, capture_output=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    raw = r.stdout or b""
    for enc in ("mbcs", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def _pid_cmdline(pid: str) -> str:
    """读取进程完整命令行。取不到返回空串——调用方按「身份不明」处理，绝不猜。"""
    try:
        out = _run_text(["wmic", "process", "where", "ProcessId=%s" % pid,
                         "get", "CommandLine", "/value"], timeout=8)
        for line in out.splitlines():
            line = line.strip()
            if line.lower().startswith("commandline="):
                return line.split("=", 1)[1].strip()
    except Exception:
        pass
    try:
        ps = "(Get-CimInstance Win32_Process -Filter \"ProcessId=%s\").CommandLine" % pid
        out = _run_text(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                        timeout=12)
        return out.strip()
    except Exception:
        return ""


def _kill_port_owner() -> None:
    """关闭外壳窗口后，确保端口上的标注服务也退出（不留后台进程）。

    ⚠ 只结束**能证明是本应用**的进程：先看进程名（AutoLabel.exe / python*.exe），
    再核对命令行里必须出现本程序目录或 autolabel。旧实现只看进程名，
    机器上恰好有别的 Python 服务监听 5180 时会被一起杀掉；现在命令行取不到就跳过。

    ⚠ 这里所有外部命令都必须带 CREATE_NO_WINDOW（2026-11-10 修复）。
    本进程是 PyInstaller 的 windowed 程序、本身没有控制台；此时启动控制台子程序
    （netstat / tasklist / taskkill 都是），Windows 会给子进程新建一个控制台窗口，
    表现就是「退出时黑框闪一下」。启动路径（_server_cmd 那两处）一直带着这个标志，
    所以只有退出会闪 —— 三条命令串行执行，看起来就是闪一记。
    """
    allowed = ("autolabel", "python")
    here = os.path.dirname(os.path.abspath(__file__)).lower()
    try:
        out = _run_text(["netstat", "-ano", "-p", "TCP"])
        pids = set()
        suffix = ":%d" % PORT
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[3] == "LISTENING" and parts[1].endswith(suffix):
                pids.add(parts[4])
        for pid in pids:
            if pid == str(os.getpid()):
                continue
            name = ""
            try:
                tl = _run_text(["tasklist", "/FI", "PID eq %s" % pid, "/FO", "CSV", "/NH"])
                if tl.strip():
                    name = tl.split('","')[0].strip().strip('"').lower()
            except Exception:
                pass
            if name and not name.startswith(allowed):
                continue
            cmdline = _pid_cmdline(pid).lower()
            if not cmdline or (here not in cmdline and "autolabel" not in cmdline):
                continue
            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, timeout=6,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    except Exception:
        pass


def _enable_dpi_awareness() -> None:
    """必须在 tkinter 创建窗口前调用：让 Windows 按真实 DPI 渲染，而不是位图拉伸。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor v2
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    except Exception:
        pass


def _dpi_scale(root) -> float:
    override = os.environ.get("AUTOLABEL_SPLASH_SCALE")
    if override:
        try:
            return max(1.0, float(override))
        except ValueError:
            pass
    try:
        return max(1.0, root.winfo_fpixels("1i") / 96.0)
    except Exception:
        return 1.0


def _pick_fonts(root) -> tuple:
    """挑当前系统真实存在的字体，避免 Tk 回退到点阵字体导致发虚（B2.5）。"""
    try:
        from tkinter import font as tkfont
        families = {str(f).lower() for f in tkfont.families(root)}
    except Exception:
        return "SimSun", "Microsoft YaHei", "Consolas"

    def pick(cands, fallback):
        for name in cands:
            if name.lower() in families:
                return name
        return fallback

    return (pick(SERIF_CANDIDATES, "SimSun"),
            pick(SANS_CANDIDATES, "Microsoft YaHei"),
            pick(MONO_CANDIDATES, "Consolas"))


class ComicSplash:
    """彩漫风加载窗：半调网点、粗描边、硬阴影、分段进度、爆炸贴纸。"""

    def __init__(self, root, port: int):
        self.root = root
        self.port = port
        self.scale = _dpi_scale(root)
        self.LW, self.LH = 600, 340
        self.W = int(self.LW * self.scale)
        self.H = int(self.LH * self.scale)
        self.t0 = time.time()
        self.ready = False
        self.closed = False
        self.proc = None
        self.font_serif, self.font_sans, self.font_mono = _pick_fonts(root)
        self._fill_n = -1
        self._status = None
        self._ready_drawn = False

        root.overrideredirect(True)
        root.configure(bg=BG)
        root.attributes("-topmost", True)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry("%dx%d+%d+%d" % (self.W, self.H, (sw - self.W) // 2,
                                       (sh - self.H) // 2 - int(30 * self.scale)))
        self.cv = self._tk.Canvas(root, width=self.W, height=self.H, bg=BG,
                                  highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        root.bind("<Escape>", self.cancel)
        self._static()
        self.update()

    # ---- 绘图工具 ----
    @property
    def _tk(self):
        import tkinter
        return tkinter

    def _s(self, v):
        return int(round(v * self.scale))

    def _rect(self, x1, y1, x2, y2, fill, outline="", width=0, tags=()):
        return self.cv.create_rectangle(self._s(x1), self._s(y1), self._s(x2), self._s(y2),
                                        fill=fill, outline=outline, width=width, tags=tags)

    def _poly(self, pts, fill, outline="", width=0, tags=()):
        flat = []
        for x, y in pts:
            flat += [self._s(x), self._s(y)]
        return self.cv.create_polygon(flat, fill=fill, outline=outline, width=width, tags=tags)

    def _text(self, x, y, text, fill, font, anchor="nw", tags=(), justify="left"):
        return self.cv.create_text(self._s(x), self._s(y), text=text, fill=fill,
                                   font=font, anchor=anchor, tags=tags, justify=justify)

    def _font(self, family, size, weight="normal"):
        # 负数字号 = 像素单位，避免 DPI 感知后点值再被 Tk 放大一次
        return (family, -max(7, int(round(size * self.scale))), weight)

    def _halftone(self, x1, y1, x2, y2, spacing=14, r=1.2, color=DOT):
        """矢量半调网点：交错排列的小圆点，只画一次；超 3000 点自动增大间距。"""
        w = max(1.0, x2 - x1)
        h = max(1.0, y2 - y1)
        count = (w / spacing) * (h / spacing)
        if count > 3000:
            spacing *= math.sqrt(count / 3000)
        step = max(4, self._s(spacing))
        radius = max(1, self._s(r))
        yy = self._s(y1)
        row = 0
        end_y = self._s(y2)
        start_x = self._s(x1)
        end_x = self._s(x2)
        while yy < end_y:
            xx = start_x + (step // 2 if row % 2 else 0)
            while xx < end_x:
                self.cv.create_oval(xx - radius, yy - radius, xx + radius, yy + radius,
                                    fill=color, outline="")
                xx += step
            yy += step
            row += 1

    def _static(self):
        W, H = self.LW, self.LH
        self._rect(0, 0, W, H, BG)
        # 外层背景：稀疏一点，卡片内部再叠一层更密的网点
        self._halftone(0, 0, W, H, spacing=17, r=1.0)
        # 右上速度线
        for x in range(self._s(360), self.W + self._s(60), self._s(26)):
            self.cv.create_line(x, 0, x - self._s(120), self.H, fill="#1b1715",
                                width=max(1, self._s(2)))
        # 硬阴影 + 卡片（粗描边）
        off = 10
        self._rect(30 + off, 30 + off, W - 30 + off, H - 30 + off, BLACK)
        self._rect(30, 30, W - 30, H - 30, CARD)
        self._halftone(30, 30, W - 30, H - 30, spacing=12, r=1.3, color="#2a2420")
        self._rect(30, 30, W - 30, H - 30, "", INK, self._s(3))
        # 顶部珊瑚斜条（品牌下划线）
        self._poly([(30, 30), (W - 30, 30), (W - 30, 46), (30, 58)], CORAL)
        # 标题：黑色硬投影 + 奶油字，衬线字体
        tx, ty = 58, 78
        self._text(tx + 4, ty + 4, "AutoLabel", BLACK, self._font(self.font_serif, 34, "bold"))
        self._text(tx, ty, "AutoLabel", INK, self._font(self.font_serif, 34, "bold"))
        # 标题下珊瑚斜块
        self._poly([(58, 128), (236, 128), (226, 136), (58, 136)], CORAL)
        self._text(58, 146, "图像标注与数据集管理", MUTED, self._font(self.font_sans, 10))
        self._text(58, 164, "AUTO LABEL / COMIC EDITION", FAINT, self._font(self.font_mono, 8))
        # 进度槽（静态）与 18 个格子（只创建一次）
        px1, py1, px2, py2 = 58, 196, W - 58, 222
        self._rect(px1, py1, px2, py2, BG, INK, self._s(3))
        self.prog_ids = []
        n = 18
        gap = 4
        bx1, bx2 = 62, W - 62
        bw = (bx2 - bx1 - gap * (n - 1)) / n
        for i in range(n):
            bx = bx1 + i * (bw + gap)
            self.prog_ids.append(self._rect(bx, 199, bx + bw, 219, DOT, "", 0))
        # 状态文字（只创建一次，之后 itemconfigure）
        self.status_id = self._text(58, 232, "正在启动标注服务…", INK,
                                    self._font(self.font_sans, 11, "bold"))
        # 对话气泡（漫画）
        self._poly([(58, 250), (330, 250), (330, 282), (108, 282),
                    (96, 294), (94, 282), (58, 282)], INK, BLACK, self._s(3))
        self._text(72, 260, "服务马上就好，别关我！", CARD_2, self._font(self.font_sans, 9, "bold"))
        # 底部元信息
        self._text(58, 296, "ESC 取消", FAINT, self._font(self.font_mono, 8))
        self._text(W - 58, 296, "127.0.0.1:%d · AUTO LABEL" % self.port,
                   FAINT, self._font(self.font_mono, 8), anchor="ne")
        # 爆炸星：多边形 + 文字只创建一次
        pts = self._star_points(0)
        self.star_id = self._poly(pts, CORAL, INK, self._s(3))
        self.star_text = self._text(492, 112, "LOAD\nING!", CARD_2,
                                    self._font(self.font_mono, 9, "bold"),
                                    anchor="center", justify="center")

    def _star_points(self, phase):
        cx, cy = 492, 112
        pulse = 2.0 * math.sin(phase * 0.8)
        r1, r2 = 46 + pulse, 22 + pulse * 0.5
        pts = []
        for i in range(24):
            ang = -math.pi / 2 + i * math.pi / 12
            r = r1 if i % 2 == 0 else r2
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
        return pts

    def update(self, ready=False, elapsed=None):
        if self.closed:
            return
        self.ready = ready
        t = time.time() - self.t0 if elapsed is None else elapsed
        frac = 1.0 if ready else min(0.92, 0.10 + t / 3.2 * 0.82)
        fill_n = int(round(frac * len(self.prog_ids)))
        # 只在格子状态真的变化时 itemconfigure（18 格每秒只变 5~6 次）
        if fill_n != self._fill_n:
            for i, item in enumerate(self.prog_ids):
                self.cv.itemconfigure(item, fill=CORAL if i < fill_n else DOT)
            self._fill_n = fill_n
        dots = "" if ready else "." * (int(t * 3) % 4)
        status = "就绪！正在打开页面…" if ready else ("正在启动标注服务" + dots)
        if status != self._status:
            self.cv.itemconfigure(self.status_id, text=status)
            self._status = status
        pts = self._star_points(t * 2.2)
        flat = []
        for x, y in pts:
            flat += [self._s(x), self._s(y)]
        self.cv.coords(self.star_id, *flat)
        if ready and not self._ready_drawn:
            self.cv.itemconfigure(self.star_text, text="READY!")
            self._ready_drawn = True

    def set_process(self, proc):
        self.proc = proc

    def cancel(self, _event=None):
        if self.closed:
            return
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.root.destroy()
        except Exception:
            pass


def main() -> int:
    _enable_dpi_awareness()   # 必须在 tkinter 创建窗口前
    if not _single_instance():
        return 0
    if _alive():
        if _shell_window_open():
            return 0   # 桌面窗口已经开着一个了：不再弹第二个页面
        _open_shell(None)   # 服务已在跑：直接开壳窗口
        return 0

    logs = _log_dir()
    launcher_log = os.path.join(logs, "launcher.log")
    app_log = os.path.join(logs, "launcher-app.log")
    try:
        with open(launcher_log, "a", encoding="utf-8") as f:
            f.write("[%s] launch %s -> %s\n" %
                    (time.strftime("%Y-%m-%d %H:%M:%S"), ROOT, URL))
    except OSError:
        pass

    try:
        import tkinter as tk
        from tkinter import messagebox
    except Exception as e:  # noqa: BLE001
        out = open(app_log, "ab", buffering=0)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = _child_env()
        subprocess.Popen(_server_cmd(), cwd=ROOT, env=env,
                         stdout=out, stderr=out, creationflags=flags)
        deadline = time.time() + 45
        while time.time() < deadline:
            if _alive():
                _open_shell(None)
                return 0
            time.sleep(0.4)
        _fallback_error("AutoLabel 启动失败：%s\n\n日志：%s" % (e, app_log))
        return 1

    root = tk.Tk()
    root.title(TITLE)
    try:
        root.iconbitmap(os.path.join(ROOT, "static", "icons", "autolabel.ico"))
    except Exception:
        pass
    splash = ComicSplash(root, PORT)
    root.update()
    splash_ms = (time.perf_counter() - _BOOT_T0) * 1000.0
    if os.environ.get("AUTOLABEL_SPLASH_AUTOCANCEL") == "1":
        root.after(900, splash.cancel)   # 仅测试：验证 ESC 取消路径

    # 依赖检查：缺核心依赖时不静默失败
    try:
        import flask  # noqa: F401
        import waitress  # noqa: F401
    except ImportError as e:
        splash.close()
        messagebox.showerror(
            TITLE + " 缺少依赖",
            "缺少 Python 依赖：%s\n\n请双击 start.bat 自动安装，或在本目录运行：\n"
            "  python -m pip install -r requirements-core.txt" % e)
        return 1

    env = _child_env()
    out = open(app_log, "ab", buffering=0)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(_server_cmd(), cwd=ROOT, env=env,
                            stdout=out, stderr=out, creationflags=flags)
    splash.set_process(proc)

    state = {"ok": False, "finished": False, "check": 0.0,
             "exit_deadline": None, "ready_pending": False}

    def show_error():
        tail = _tail(app_log)
        messagebox.showerror(
            TITLE + " 启动失败",
            "标注服务没有在 60 秒内就绪。\n\n日志：%s\n\n最近输出：\n%s" %
            (app_log, tail[-1200:] or "（无）"))

    def finish_ok():
        if state["finished"]:
            return
        state["finished"] = True
        state["ok"] = True
        splash.update(ready=True)
        root.update()
        ready_ms = (time.perf_counter() - _BOOT_T0) * 1000.0
        try:
            with open(launcher_log, "a", encoding="utf-8") as f:
                f.write("[%s] timing splash=%.0fms ready=%.0fms\n" %
                        (time.strftime("%Y-%m-%d %H:%M:%S"), splash_ms, ready_ms))
        except OSError:
            pass

        def done():
            root.quit()   # 先退出主循环，加载窗随后统一销毁（避免销毁失败留鬼窗）
            splash.close()
        root.after(380, done)

    def tick():
        if splash.closed:
            root.quit()
            return
        if state["finished"]:
            return
        now = time.time()
        if now - splash.t0 > 60:
            state["finished"] = True
            show_error()
            splash.close()
            root.quit()
            return
        if now >= state["check"]:
            state["check"] = now + 0.4
            if _alive():
                state["ready_pending"] = True
            if proc.poll() is not None:
                if state["exit_deadline"] is None:
                    state["exit_deadline"] = now + 0.9
                elif now >= state["exit_deadline"] and not _alive():
                    state["finished"] = True
                    show_error()
                    splash.close()
                    root.quit()
                    return
        if state["ready_pending"] and now - splash.t0 >= 1.2:
            finish_ok()
            return
        splash.update()
        root.after(16, tick)   # ~60fps，由 Tk 调度器管理，不 sleep 忙等

    root.after(16, tick)
    root.mainloop()
    # 主循环退出后必须把 Tk 根窗口销毁掉：否则加载窗会作为一个"鬼窗口"
    # 一直留在桌面上（用户会看到第二个加载窗挂在后台）。
    try:
        root.destroy()
    except Exception:
        pass
    if state["ok"]:
        _open_shell(proc)   # 加载屏就绪 → 关闭加载屏 → 打开原生桌面窗口
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
