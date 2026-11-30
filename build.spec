# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onedir 模式）。

为什么 onedir 而不是 onefile：
    onefile 每次启动都要把 2~4 GB 内容解压到临时目录，冷启动会到 30 秒以上，
    且后端子进程再解压一次（--server 自调用）。onedir 只解压一次，启动快得多。
    代价是产物是一个目录而不是单文件，最终由 Inno Setup 打成安装包。

第一阶段（打通链路）刻意不打包 weights/：
    weights 有 636 MB，先验证「程序能起、界面能开、接口能通」这条骨架。
    模型加载失败只影响推理功能，不影响启动验证。第二阶段再决定 weights 进包
    还是随安装器旁挂。
"""
import os

# 项目根目录（本 spec 所在目录）
ROOT = os.path.abspath(os.path.dirname(SPEC))  # noqa: F821  SPEC 由 PyInstaller 注入

a = Analysis(
    ['entry.py'],
    pathex=[ROOT],
    binaries=[],
    datas=[
        # launcher.pyw 必须随包分发：entry.py 在 GUI 模式下用 runpy 执行它
        ('launcher.pyw', '.'),
        # Flask 的 static_folder / template_folder 由 app.py 的 __name__ 推算，
        # 打包后基准是 _MEIPASS，所以这两个目录要原样放到 _MEIPASS 根下
        ('static', 'static'),
        ('templates', 'templates'),
    ],
    hiddenimports=[
        # 后端模块：entry.py 里是延迟 import app，PyInstaller 能静态看到，
        # 这里再显式列一遍，防止未来改成动态导入时静默漏包
        'app', 'appcommon', 'auth', 'datalocation', 'exporters', 'importer',
        'inference', 'iojson', 'maskops', 'qc', 'routes_ai', 'routes_batches',
        'routes_core', 'routes_data', 'routes_images', 'routes_system',
        'segmentation', 'snapshots', 'splitting', 'storage', 'tasks', 'tunnel',
        'utils', 'validation', 'analytics', 'embeddings', 'sms',
        'fsops', 'fileiozip', 'iotext',
        # 第三方（serve() 里用到，动态性较强）
        'waitress', 'waitress.server', 'waitress.task',
        # pywebview 原生窗口：包名 pywebview / 模块名 webview。
        # 平台后端是运行期按平台动态 import 的，必须显式列出，否则打包后静默回退浏览器。
        'webview', 'webview.platforms.edgechromium', 'webview.platforms.winforms',
        'clr_loader', 'pythonnet', 'bottle', 'proxy_tools',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 开发期依赖，不进产物体积
        'playwright', 'pytest', '_pytest', 'ruff',
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AutoLabel',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,          # torch 的 DLL 被 UPX 压过容易崩，不压
    console=False,      # 无控制台：app.py 侧已做 sys.stdout=None 兜底（BUG-01）
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='AutoLabel',
)
