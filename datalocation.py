# -*- coding: utf-8 -*-
"""数据根目录的解析展示、校验、迁移（只改指针 / 复制 / 移动）。

安全约束：
- 环境变量 AUTOLABEL_DATA 生效时，界面只能查看、不能改（避免「改了没效果」）；
- 「移动」必须先复制 + 校验（文件数一致 + 抽样 5 个 SHA256 一致）通过，才允许删源；
- 任何一步失败都不写指针、不删源，保持原状态。
"""
import contextlib
import hashlib
import logging
import os
import shutil
import sqlite3
import time

import fsops
import iojson
import iotext
import utils
from utils import DATA_ROOT, DEFAULT_DATA_ROOT

MIGRATE_ITEMS = ("projects", "settings.json", "audit.log", "models.json")
LOG_NAME = "migration-log.txt"


class DataLocationError(ValueError):
    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def _used_bytes(root: str) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            with contextlib.suppress(OSError):
                total += os.path.getsize(os.path.join(dirpath, fn))
    return total


def _count_projects(root: str) -> int:
    pdir = os.path.join(root, "projects")
    if not os.path.isdir(pdir):
        return 0
    n = 0
    for name in os.listdir(pdir):
        if os.path.isfile(os.path.join(pdir, name, "project.json")):
            n += 1
    return n


def _pointer_root() -> str:
    try:
        cfg = utils.load_json(utils.LOCATION_POINTER, {}) or {}
        return str(cfg.get("data_root", ""))
    except (OSError, ValueError):
        return ""


def info() -> dict:
    root = DATA_ROOT
    source = utils.DATA_ROOT_SOURCE
    used = _used_bytes(root)
    free = total = None
    with contextlib.suppress(OSError):
        du = shutil.disk_usage(root if os.path.isdir(root) else os.path.dirname(root))
        free, total = du.free, du.total
    env_val = (os.environ.get(utils.ENV_DATA_VAR) or "").strip()
    return {
        "current": root,
        "source": source,
        "source_label": utils.data_source_label(source),
        "is_default": os.path.realpath(root) == os.path.realpath(DEFAULT_DATA_ROOT),
        "pointer_active": os.path.isfile(utils.LOCATION_POINTER),
        "pointer_root": _pointer_root(),
        "default_root": DEFAULT_DATA_ROOT,
        "env_name": utils.ENV_DATA_VAR,
        "env_value": env_val,
        "env_active": source == "env",
        "env_valid": utils._valid_data_root(env_val) if env_val else False,
        "used_bytes": used,
        "free_bytes": free,
        "total_bytes": total,
        "projects": _count_projects(root),
        "cache_dir": utils.CACHE_ROOT,
        "logs_dir": utils.LOGS_ROOT,
        "hint": "修改后需重启服务（关闭 start.bat 窗口重新运行）才会生效",
        "env_hint": ("当前由环境变量 %s 指定。要取消：关闭本程序后执行 "
                     "setx %s \"\" 并重开终端（或删除该环境变量）。"
                     % (utils.ENV_DATA_VAR, utils.ENV_DATA_VAR)) if source == "env" else "",
    }


def validate(path: str) -> dict:
    """实时校验候选路径：存在 / 可写 / 非文件 / 不含 .. + 目标已有数据统计。"""
    raw = (path or "").strip().strip('"')
    out = {"path": raw, "ok": False, "reasons": [], "exists": False,
           "writable": False, "projects": 0, "used_bytes": 0,
           "free_bytes": None, "is_current": False, "same_as_default": False}
    if not raw:
        out["reasons"].append("路径不能为空")
        return out
    if ".." in raw:
        out["reasons"].append("路径不允许包含上跳段（..）")
        return out
    if not os.path.isabs(raw):
        out["reasons"].append("请输入绝对路径（如 D:\\\\MyData\\\\AutoLabel）")
        return out
    norm = os.path.normpath(raw)
    out["path"] = norm
    if os.path.isfile(norm):
        out["reasons"].append("该路径是一个文件，不是文件夹")
        return out
    out["exists"] = os.path.isdir(norm)
    out["is_current"] = os.path.realpath(norm) == os.path.realpath(DATA_ROOT)
    out["same_as_default"] = os.path.realpath(norm) == os.path.realpath(DEFAULT_DATA_ROOT)
    if not out["exists"]:
        parent = os.path.dirname(norm) or norm
        if not os.path.isdir(parent):
            out["reasons"].append("上级目录不存在，无法创建")
            return out
    try:
        probe = os.path.join(norm, ".autolabel-probe")
        fsops.makedirs(norm)
        iojson.write_bytes(probe, b"ok")
        fsops.remove(probe)
        out["writable"] = True
    except (OSError, ValueError) as e:
        out["reasons"].append(f"该位置不可写：{e}")
        return out
    out["projects"] = _count_projects(norm)
    out["used_bytes"] = _used_bytes(norm)
    with contextlib.suppress(OSError):
        out["free_bytes"] = shutil.disk_usage(norm).free
    if out["is_current"]:
        out["reasons"].append("与当前数据目录相同")
        return out
    out["ok"] = True
    return out


def write_pointer(dst: str) -> None:
    fsops.makedirs(os.path.dirname(utils.LOCATION_POINTER))
    iojson.write_json(utils.LOCATION_POINTER + ".tmp", {"data_root": dst})
    fsops.replace(utils.LOCATION_POINTER + ".tmp", utils.LOCATION_POINTER)


# PowerShell 调系统文件夹选择框（桌面端场景：服务与浏览器在同一台机器）
_BROWSE_PS = r"""
$ErrorActionPreference = 'Stop'
try {
  $shell = New-Object -ComObject Shell.Application
  # BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE：只要文件夹、可调整大小、可新建文件夹
  $flags = 0x00000001 -bor 0x00000040
  # 树根默认 0（完整命名空间：桌面 + 此电脑 + 各盘 + 用户目录都可点）；
  # 旧默认 17（仅驱动器）会把「桌面/下载」等特殊文件夹从树上藏掉，导致"只能选 C 盘或 D 盘"。
  $init = if ($env:AL_BROWSE_INIT) { $env:AL_BROWSE_INIT } else { 0 }
  $folder = $shell.BrowseForFolder(0, $env:AL_BROWSE_TITLE, $flags, $init)
  if ($null -ne $folder) {
    $picked = $folder.Self.Path
    if ($picked) { Set-Content -LiteralPath $env:AL_BROWSE_OUT -Value $picked -Encoding UTF8 }
  }
} catch {
  Set-Content -LiteralPath $env:AL_BROWSE_ERR -Value $_.Exception.Message -Encoding UTF8
}
"""


def browse_folder(initial: str = "", timeout: int = 180,
                  title: str = "选择 AutoLabel 数据目录") -> str:
    """弹出系统文件夹选择框，返回选中的绝对路径（取消/超时返回空串）。

    只在 Windows 桌面端可用；失败由调用方回退为「手动输入路径」。
    """
    import subprocess
    import tempfile
    stamp = f"{os.getpid()}-{int(time.time() * 1000)}"
    out = os.path.join(tempfile.gettempdir(), f"autolabel-browse-{stamp}.txt")
    err = os.path.join(tempfile.gettempdir(), f"autolabel-browse-{stamp}.err.txt")
    env = dict(os.environ)
    env["AL_BROWSE_OUT"] = out
    env["AL_BROWSE_ERR"] = err
    env["AL_BROWSE_INIT"] = initial or ""
    env["AL_BROWSE_TITLE"] = title or "选择文件夹"
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
             "-Command", _BROWSE_PS],
            env=env, timeout=timeout, capture_output=True, text=True, errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        if proc.returncode != 0:
            logging.getLogger("autolabel").warning(
                "文件夹选择框进程退出码 %s：%s", proc.returncode,
                (proc.stderr or "").strip()[:300])
    except (subprocess.TimeoutExpired, OSError) as e:
        logging.getLogger("autolabel").warning("文件夹选择框启动失败：%s", e)
        return ""
    try:
        with open(err, "r", encoding="utf-8-sig") as f:
            msg = f.read().strip()
        if msg:
            logging.getLogger("autolabel").warning("文件夹选择框报错：%s", msg[:300])
    except OSError:
        logging.getLogger("autolabel").debug("读取文件夹选择框错误输出失败", exc_info=True)
    finally:
        with contextlib.suppress(OSError):
            os.remove(err)
    try:
        with open(out, "r", encoding="utf-8-sig") as f:
            path = f.read().strip()
    except OSError:
        return ""
    finally:
        with contextlib.suppress(OSError):
            os.remove(out)
    return path if os.path.isdir(path) else ""


def open_folder(path: str) -> bool:
    """在资源管理器打开目录（仅 Windows）。"""
    if os.name != "nt" or not os.path.isdir(path):
        return False
    try:
        os.startfile(path)  # type: ignore[attr-defined]
        return True
    except OSError:
        return False


# PowerShell 调系统「选择文件」框（单文件版，权重 .pt 选路径用）
_PICKFILE_PS = r"""
$ErrorActionPreference = 'Stop'
try {
  Add-Type -AssemblyName System.Windows.Forms
  $dlg = New-Object System.Windows.Forms.OpenFileDialog
  $dlg.Title = $env:AL_BROWSE_TITLE
  $dlg.Filter = $env:AL_BROWSE_FILTER
  if ($env:AL_BROWSE_INIT) { $dlg.InitialDirectory = $env:AL_BROWSE_INIT }
  $dlg.CheckFileExists = $true
  if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
    Set-Content -LiteralPath $env:AL_BROWSE_OUT -Value $dlg.FileName -Encoding UTF8
  }
} catch {
  if ($env:AL_BROWSE_ERR) { Set-Content -LiteralPath $env:AL_BROWSE_ERR -Value $_.ToString() -Encoding UTF8 }
}
"""


def browse_file(initial: str = "", timeout: int = 180,
                title: str = "Select a file",
                file_filter: str = "PT weights (*.pt)|*.pt|All files (*.*)|*.*") -> str:
    """弹出系统文件选择框，返回选中的文件绝对路径（取消/超时/选目录返回空串）。

    只在 Windows 桌面端可用；调用方自行对返回路径做业务校验（如是否 .pt、是否可读）。
    """
    import subprocess
    import tempfile
    stamp = f"{os.getpid()}-{int(time.time() * 1000)}"
    out = os.path.join(tempfile.gettempdir(), f"autolabel-pickfile-{stamp}.txt")
    err = os.path.join(tempfile.gettempdir(), f"autolabel-pickfile-{stamp}.err.txt")
    env = dict(os.environ)
    env["AL_BROWSE_OUT"] = out
    env["AL_BROWSE_ERR"] = err
    env["AL_BROWSE_INIT"] = initial or ""
    env["AL_BROWSE_TITLE"] = title or "Select a file"
    env["AL_BROWSE_FILTER"] = file_filter
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
             "-Command", _PICKFILE_PS],
            env=env, timeout=timeout, capture_output=True, text=True, errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        if proc.returncode != 0:
            logging.getLogger("autolabel").warning(
                "文件选择框进程退出码 %s：%s", proc.returncode,
                (proc.stderr or "").strip()[:300])
    except (subprocess.TimeoutExpired, OSError) as e:
        logging.getLogger("autolabel").warning("文件选择框启动失败：%s", e)
        return ""
    try:
        with open(out, "r", encoding="utf-8-sig") as f:
            path = f.read().strip()
    except OSError:
        return ""
    finally:
        for junk in (out, err):
            with contextlib.suppress(OSError):
                os.remove(junk)
    def _clean(p: str) -> str:
        # 对话框返回的路径一般没有引号，但兜底剥一遍，别让 "D:\...\x.pt" 被引号坑住
        return p.strip().strip('"')
    path = _clean(path)
    return path if os.path.isfile(path) else ""


def _checkpoint_wal(root: str) -> None:
    """迁移前把各项目 meta.db 的 WAL 合并回主库，避免复制出半写状态。"""
    pdir = os.path.join(root, "projects")
    if not os.path.isdir(pdir):
        return
    for name in os.listdir(pdir):
        db = os.path.join(pdir, name, "meta.db")
        if not os.path.isfile(db):
            continue
        with contextlib.suppress(sqlite3.Error):
            conn = sqlite3.connect(db, timeout=10)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.close()


def _collect(src: str) -> list:
    files = []
    for item in MIGRATE_ITEMS:
        p = os.path.join(src, item)
        if os.path.isfile(p):
            files.append((p, item))
        elif os.path.isdir(p):
            for dirpath, _dirs, names in os.walk(p):
                for fn in names:
                    full = os.path.join(dirpath, fn)
                    rel = os.path.relpath(full, src)
                    files.append((full, rel))
    return files


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_log(src: str, dst: str, lines: list) -> None:
    """迁移记录写到「源目录 + 目标目录」，两边都能查到；不动无关的默认目录。"""
    text = "".join(lines)
    for base in (dst, src):
        with contextlib.suppress((OSError, ValueError)):
            if not os.path.isdir(base):
                continue
            iotext.append_line(os.path.join(base, LOG_NAME), text)


def migrate(src: str, dst: str, mode: str, task=None, confirm_move: bool = False) -> dict:
    """复制（可选移动）数据根目录内容，校验通过后写指针。"""
    src_r, dst_r = os.path.realpath(src), os.path.realpath(dst)
    if src_r == dst_r:
        raise DataLocationError("same_path", "源与目标目录相同")
    if dst_r.startswith(src_r + os.sep):
        raise DataLocationError("nested_path", "目标目录不能位于当前数据目录内部",
                                "请选择当前数据目录之外的路径，避免边复制边扫描自己")
    if src_r.startswith(dst_r + os.sep):
        raise DataLocationError("nested_path", "当前数据目录不能位于目标目录内部",
                                "请选择与当前数据目录互不包含的路径")
    _checkpoint_wal(src)
    files = _collect(src)
    total = len(files)
    total_bytes = 0
    for full, _rel in files:
        with contextlib.suppress(OSError):
            total_bytes += os.path.getsize(full)
    if task is not None:
        task.total = total
        task.result = {"total_bytes": total_bytes, "copied_bytes": 0, "files": total}
    copied = skipped = 0
    copied_bytes = 0
    failed = []
    for i, (full, rel) in enumerate(files):
        if task is not None and task.should_stop():
            # 取消：不动源数据、不写指针，已完成的部分保留在目标目录
            return {"cancelled": True, "path": dst, "copied": copied, "skipped": skipped,
                    "copied_bytes": copied_bytes, "total_bytes": total_bytes}
        target = os.path.join(dst, rel)
        try:
            fsops.makedirs(os.path.dirname(target))
            if os.path.isfile(target):
                if os.path.getsize(target) == os.path.getsize(full):
                    skipped += 1
                    if task is not None:
                        task.step()
                    continue
                # 目标已有不同内容：不覆盖（避免破坏目标位置已有数据）
                skipped += 1
                failed.append(f"跳过同名不同内容：{rel}")
                if task is not None:
                    task.step()
                continue
            shutil.copy2(full, target)
            copied += 1
            copied_bytes += os.path.getsize(full)
        except OSError as e:
            failed.append(f"{rel}: {e}")
        if task is not None:
            task.step()
            if i % 10 == 0:
                task.result = {"total_bytes": total_bytes, "copied_bytes": copied_bytes,
                               "files": total, "conflicts": 0}

    # 校验：文件数一致 + 抽样 5 个 SHA256 一致
    src_set = {rel for _f, rel in files}
    dst_set = set()
    for rel in src_set:
        if os.path.isfile(os.path.join(dst, rel)):
            dst_set.add(rel)
    missing = sorted(src_set - dst_set)
    sample = sorted(src_set)[:5]
    bad_hash = []
    for rel in sample:
        try:
            if _sha256(os.path.join(src, rel)) != _sha256(os.path.join(dst, rel)):
                bad_hash.append(rel)
        except OSError:
            bad_hash.append(rel)
    verified = not missing and not bad_hash
    if not verified:
        raise DataLocationError(
            "verify_failed",
            f"迁移校验失败（缺失 {len(missing)} 个文件，哈希不一致 {len(bad_hash)} 个），"
            "原数据未删除、指针未改动",
            "可改用「只改指针」或检查目标磁盘空间/权限")

    deleted = 0
    if mode == "move":
        if not confirm_move:
            raise DataLocationError("need_confirm", "移动模式需要二次确认（confirm_move=true）")
        # 审计 🟡8：指针必须先于删源落盘。旧顺序（删完源再写指针）在两步之间断电
        # 会让服务仍指向已清空的旧目录，表现为"全部项目消失"（数据其实在新目录，
        # 但要手工编辑 data-location.json 才能找回）。先写指针，崩溃后最坏情况
        # 只是旧目录残留副本，属安全态；随后删源失败也只留下冗余文件，无害。
        write_pointer(dst)
        # 逐个文件做全量哈希比对，只删除「目标位置确实有同一份内容」的源文件，
        # 避免把「跳过同名不同内容」的文件误删。
        for full, rel in files:
            if rel in missing:
                continue
            with contextlib.suppress(OSError):
                if _sha256(full) != _sha256(os.path.join(dst, rel)):
                    continue
                os.remove(full)
                deleted += 1
    else:
        write_pointer(dst)
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"[{ts}] 数据位置迁移 {src} -> {dst}\n",
        f"  模式：{'移动（校验后删源）' if mode == 'move' else '复制（保留源）'}\n",
        f"  文件总数：{total}，复制 {copied}，跳过 {skipped}，删除源文件 {deleted}\n",
        f"  校验：文件数一致={'是' if not missing else '否'}，抽样 5 个 SHA256 一致={'是' if not bad_hash else '否'}\n",
    ]
    if failed:
        lines.append("  异常：" + "；".join(failed[:10]) + "\n")
    _write_log(src, dst, lines)
    return {"ok": True, "path": dst, "mode": mode, "files": total,
            "copied": copied, "skipped": skipped, "deleted": deleted,
            "total_bytes": total_bytes, "copied_bytes": copied_bytes,
            "verified": True, "conflicts": len(failed),
            "hint": "已保存并校验通过。请重启服务生效（stop.bat → start.bat）"}
