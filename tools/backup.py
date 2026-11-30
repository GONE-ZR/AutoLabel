# -*- coding: utf-8 -*-
"""备份工具：明确区分「源码」与「数据」，并按当前真实数据根目录读取。

用法：
  python tools/backup.py source            # 备份源码（.py/static/templates/scripts/文档/requirements）
  python tools/backup.py data              # 备份数据（当前 DATA_ROOT，来源会在输出里说明）
  python tools/backup.py data --dry-run    # 只打印将要备份的路径/大小，不写文件
  python tools/backup.py data --out D:\\我的备份

数据根目录解析优先级：AUTOLABEL_DATA > data/data-location.json > 默认 data/；
本脚本不会假设数据一定在 ./data。
"""
import contextlib
import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SRC_ITEMS = ["app.py", "auth.py", "storage.py", "tasks.py", "inference.py", "exporters.py",
             "snapshots.py", "validation.py", "splitting.py", "utils.py", "iojson.py", "iotext.py",
             "fsops.py", "tunnel.py", "sms.py", "analytics.py", "segmentation.py", "datalocation.py",
             "download_weights.py", "start.bat", "stop.bat", "install-yolo.bat",
             "requirements.txt", "requirements-core.txt", "README.md", "AI_CONTEXT.md",
             "START_HERE.md", "PROGRESS.md", "static", "templates", "scripts", "文档", "tools"]
EXCLUDE_DIRS = {"__pycache__", "data", "weights", "logs", "evidence", ".git"}


def _say(msg):
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode("ascii"), flush=True)


def _files_of(path):
    if os.path.isfile(path):
        return [path]
    out = []
    for dirpath, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for fn in names:
            if fn.endswith((".pyc", ".part")):
                continue
            out.append(os.path.join(dirpath, fn))
    return out


def _zip(files, base, out_path):
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in files:
            try:
                z.write(f, os.path.relpath(f, base))
            except OSError as e:
                _say("  跳过 %s：%s" % (f, e))


def main() -> int:
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        with contextlib.suppress(OSError):
            sys.stdout.reconfigure(encoding="utf-8")
    what = (sys.argv[1] if len(sys.argv) > 1 else "").lower()
    dry = "--dry-run" in sys.argv
    out_dir = os.path.join(os.path.dirname(ROOT), "_归档")
    if "--out" in sys.argv:
        i = sys.argv.index("--out")
        if i + 1 < len(sys.argv):
            out_dir = sys.argv[i + 1]
    if what not in ("source", "data"):
        _say("用法：python tools/backup.py source|data [--dry-run] [--out 目录]")
        return 2

    if what == "source":
        _say("备份内容：源码（不含 data/ weights/ logs/ evidence/ __pycache__）")
        files = []
        for item in SRC_ITEMS:
            p = os.path.join(ROOT, item)
            if os.path.exists(p):
                files += _files_of(p)
        base = ROOT
        stamp = "源码"
    else:
        import utils  # 延迟导入：必须在确定数据根之后再读
        _say("备份内容：数据（项目/图片/标注/设置/审计/模型映射/缓存）")
        _say("数据根目录：%s（来源：%s）" % (utils.DATA_ROOT, utils.data_source_label()))
        if not os.path.isdir(utils.DATA_ROOT):
            _say("数据根目录不存在：%s" % utils.DATA_ROOT)
            return 1
        files = _files_of(utils.DATA_ROOT)
        base = utils.DATA_ROOT
        stamp = "数据"

    total = 0
    for f in files:
        with contextlib.suppress(OSError):
            total += os.path.getsize(f)
    _say("文件数：%d，总大小：%.1f MB" % (len(files), total / 1048576))
    if dry:
        for f in files[:10]:
            _say("  " + os.path.relpath(f, base))
        if len(files) > 10:
            _say("  …（其余 %d 个）" % (len(files) - 10))
        _say("dry-run：未写任何文件")
        return 0
    os.makedirs(out_dir, exist_ok=True)
    name = "%s-备份-%s.zip" % (stamp, time.strftime("%Y%m%d_%H%M%S"))
    out = os.path.join(out_dir, name)
    _zip(files, base, out)
    _say("完成：%s（%.1f MB）" % (out, os.path.getsize(out) / 1048576))
    return 0


if __name__ == "__main__":
    sys.exit(main())
