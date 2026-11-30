# -*- coding: utf-8 -*-
"""在桌面创建 AutoLabel 快捷方式（指向 start.bat，带图标与工作目录）。

用法：python tools/make_shortcut.py [快捷方式名]
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "launcher.pyw")
ICON = os.path.join(ROOT, "static", "icons", "autolabel.ico")
NAME = (sys.argv[1] if len(sys.argv) > 1 else "AutoLabel") + ".lnk"


def pythonw_exe() -> str:
    """pythonw.exe：GUI 子系统，双击不出现控制台窗口。"""
    d = os.path.dirname(sys.executable)
    for name in ("pythonw.exe", "python.exe"):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return sys.executable


def desktop_dir() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            v, _ = winreg.QueryValueEx(k, "Desktop")
            return os.path.expandvars(v)
    except OSError:
        return os.path.join(os.path.expanduser("~"), "Desktop")


def main() -> int:
    if not os.path.isfile(LAUNCHER):
        print("找不到 launcher.pyw：", LAUNCHER)
        return 1
    lnk = os.path.join(desktop_dir(), NAME)
    import win32com.client
    shell = win32com.client.Dispatch("WScript.Shell")
    sc = shell.CreateShortCut(lnk)
    sc.Targetpath = pythonw_exe()
    sc.Arguments = '"%s"' % LAUNCHER
    sc.WorkingDirectory = ROOT
    sc.IconLocation = ICON
    sc.Description = "AutoLabel · 图像标注与数据集管理（静默启动）"
    sc.WindowStyle = 1
    sc.save()
    check = shell.CreateShortCut(lnk)
    print("快捷方式：", lnk)
    print("目标：", check.Targetpath)
    print("参数：", check.Arguments)
    print("工作目录：", check.WorkingDirectory)
    print("图标：", check.IconLocation)
    return 0 if os.path.isfile(lnk) else 1


if __name__ == "__main__":
    sys.exit(main())
