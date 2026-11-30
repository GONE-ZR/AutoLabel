# -*- coding: utf-8 -*-
"""历史数据体检 / 清洗（默认只报告，加 --apply 才写盘）。

为什么需要
----------
新代码已经保证「新导入 / 新导出」的类别名、文件名是干净的，但**历史项目**里
仍可能残留早期版本写进去的脏数据：
  - 类别名带换行/制表符/首尾空格（导出 data.yaml 时曾直接破坏 YAML）；
  - 图片 orig_name 里带 ../../ 路径段；
  - 标注 id 缺失或重复（同图两条标注共用一个 id，改一条等于改两条）；
  - 图片记录已删、annotations/*.json 还留着；
  - 标注引用了已被删除的类别。

本脚本只做「低风险、结果可预期」的修复，绝不猜业务语义：
  ✅ 规整类别名（去控制字符、折叠空白、去首尾空格，id 不变 → 标注不受影响）
  ✅ 图片 orig_name / filename 里的绝对路径、上跳段剥掉（保留 "JPEGImages/001.jpg"
     这类导入时留下的合法子目录前缀，只做提示）
  ✅ 标注 id 缺失/重复 → 按现有规则重新生成
  ✅ 孤立标注文件 → 移到 isolation/orphan-annotations/（不删除）
  ❌ 不合并同名类别（可能是用户有意为之，交给人判断）
  ❌ 不删除任何图片、不改标注几何、不自动修正 class_id 越界

用法
----
    python scripts/cleanup_dirty_data.py                 # 体检所有项目
    python scripts/cleanup_dirty_data.py --project <pid> # 只查一个项目
    python scripts/cleanup_dirty_data.py --apply         # 体检并修复
    python scripts/cleanup_dirty_data.py --data D:/AutoLabel/App-Data

注意：必须先停止 AutoLabel 服务再 --apply（脚本会检查后端单实例锁）。
"""
import argparse
import json
import os
import shutil
import sys
import time

# 允许从项目根目录直接运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def resolve_data_root(explicit=None):
    """与 check_class_leak.py 同口径：显式参数 > 环境变量 > App-Data > 源码 data。"""
    if explicit:
        return os.path.abspath(explicit)
    env = (os.environ.get("AUTOLABEL_DATA") or "").strip()
    if env:
        return env
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (os.path.join(os.path.dirname(base), "App-Data"),
                 os.path.join(base, "data")):
        if os.path.isdir(os.path.join(cand, "projects")):
            return cand
    return os.path.join(base, "data")


def norm_class_name(name):
    """去控制字符、折叠空白、去首尾空格；非字符串返回 None。"""
    if not isinstance(name, str):
        return None
    s = "".join(" " if (ord(ch) < 32 or ord(ch) == 127) else ch for ch in name)
    return " ".join(s.split())


def _load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _check_classes(root, pid, storage, apply, issues):
    """返回规范化后的类别表与有效 id 集合。"""
    classes = storage.get_classes(pid)
    valid_ids, renamed, names = set(), 0, {}
    out = []
    for c in classes:
        c = dict(c)
        cid = c.get("id")
        if isinstance(cid, int):
            if cid in valid_ids:
                issues.append("类别 id 重复：%r（同 id 的两条类别表现会互相覆盖）" % (cid,))
            valid_ids.add(cid)
        else:
            issues.append("类别 id 非法：%r" % (cid,))
        clean = norm_class_name(c.get("name", ""))
        if clean is None:
            issues.append("类别 id=%r 的名称不是字符串" % (cid,))
        elif not clean:
            issues.append("类别 id=%r 的名称为空" % (cid,))
        elif clean != c.get("name"):
            c["name"] = clean
            renamed += 1
            issues.append("类别名含控制字符/多余空白：%r → %r" % (c.get("id"), clean))
        if clean:
            names.setdefault(clean, []).append(cid)
        out.append(c)
    for name, ids in names.items():
        if len(ids) > 1:
            issues.append("类别名重复「%s」：id=%s（不自动合并，请人工确认）" % (name, ids))
    if apply and renamed:
        src = os.path.join(root, "classes.json")
        if os.path.isfile(src):
            shutil.copy2(src, src + ".bak-%d" % int(time.time()))
        storage.save_classes(pid, out)
    return valid_ids, renamed


def _is_unsafe_path(value):
    """只判真正危险的名字：绝对路径 / 上跳段。子目录前缀属于导入时保留的合法元数据。"""
    raw = str(value or "").strip()
    if not raw:
        return False
    norm = raw.replace("\\", "/")
    if raw.startswith(("/", "\\")) or (len(raw) > 1 and raw[1] == ":"):
        return True
    return any(seg == ".." for seg in norm.split("/"))


def _check_images(root, pid, storage, apply, issues, notes):
    """返回 (图片行列表, 需要修复的字段数)。"""
    conn = storage._db(pid)
    fixes = []
    subpath = 0
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, filename, orig_name, status, abs_path FROM images")]
        for r in rows:
            for field in ("orig_name", "filename"):
                val = r.get(field) or ""
                if _is_unsafe_path(val):
                    fixes.append((field, os.path.basename(str(val).replace("\\", "/")),
                                  r["id"], val))
                elif "/" in str(val) or "\\" in str(val):
                    # 导入 VOC/COCO 时常见的 "JPEGImages/001.jpg"：显示用，保留
                    subpath += 1
        if apply and fixes:
            for field, base, iid, _old in fixes:
                conn.execute("UPDATE images SET %s=? WHERE id=?" % field, (base, iid))
            conn.commit()
        for r in rows:
            p = storage.image_path(pid, r)
            if not os.path.isfile(p):
                issues.append("图片文件缺失：%s -> %s" % (r.get("orig_name") or r["id"], p))
    finally:
        conn.close()
    for field, base, iid, old in fixes:
        issues.append("图片 %s 含绝对路径/上跳段：%r → %r" % (field, old, base))
    if subpath:
        notes.append("%d 处 orig_name 含子目录前缀（导入时的合法元数据，保留原样）" % subpath)
    return rows, len(fixes)


def _check_annotations(root, pid, storage, rows, valid_ids, apply, issues):
    """孤立文件 / 损坏 JSON / 越界类别 / id 缺失重复。返回修复数量。"""
    ann_dir = os.path.join(root, "annotations")
    db_ids = {r["id"] for r in rows}
    fixed = 0
    disk = set()
    if os.path.isdir(ann_dir):
        disk = {fn[:-5] for fn in os.listdir(ann_dir) if fn.endswith(".json")}

    orphans = sorted(disk - db_ids)
    for iid in orphans:
        issues.append("孤立标注文件（图片已不在库中）：%s.json" % iid)
    if apply and orphans:
        dst = os.path.join(root, "isolation", "orphan-annotations")
        os.makedirs(dst, exist_ok=True)
        for iid in orphans:
            try:
                os.replace(os.path.join(ann_dir, iid + ".json"),
                           os.path.join(dst, iid + ".json"))
                fixed += 1
            except OSError as e:
                issues.append("孤立标注移动失败：%s.json（%s）" % (iid, e))

    for r in rows:
        if (r.get("status") or "none") != "none" and r["id"] not in disk:
            issues.append("标注文件缺失但状态为 %s：%s" % (r["status"], r.get("orig_name") or r["id"]))

    for iid in sorted(disk & db_ids):
        path = os.path.join(ann_dir, iid + ".json")
        data = _load_json(path)
        if not isinstance(data, dict):
            issues.append("标注 JSON 已损坏，未自动覆盖：%s.json" % iid)
            continue
        anns = data.get("annotations") or []
        if not isinstance(anns, list):
            issues.append("标注结构异常（annotations 不是数组）：%s.json" % iid)
            continue
        bad = [a for a in anns if a.get("class_id") not in valid_ids]
        if bad:
            issues.append("标注引用了不存在的类别：%s.json 共 %d 条" % (iid, len(bad)))
        ids = [a.get("id") for a in anns if isinstance(a, dict)]
        broken = any(not i for i in ids) or len(set(ids)) != len(ids)
        if not broken:
            continue
        issues.append("标注 id 缺失/重复：%s.json" % iid)
        if not apply:
            continue
        try:
            res = storage.save_annotations(pid, iid, anns, data.get("version"))
        except Exception as e:  # noqa: BLE001
            issues.append("标注 id 修复失败：%s.json（%s）" % (iid, e))
            continue
        if isinstance(res, dict) and res.get("conflict"):
            issues.append("标注 id 修复冲突（服务端版本已变化）：%s.json" % iid)
        else:
            fixed += 1
    return fixed


def check_project(pid, apply):
    import storage
    root = storage.proot(pid)
    issues, notes = [], []
    valid_ids, renamed = _check_classes(root, pid, storage, apply, issues)
    rows, img_fixes = _check_images(root, pid, storage, apply, issues, notes)
    ann_fixes = _check_annotations(root, pid, storage, rows, valid_ids, apply, issues)
    return issues, notes, renamed, img_fixes, ann_fixes


def main():
    ap = argparse.ArgumentParser(description="AutoLabel 历史数据体检 / 清洗")
    ap.add_argument("--data", help="数据根目录（默认自动定位 App-Data / data）")
    ap.add_argument("--project", help="只处理指定项目 id")
    ap.add_argument("--apply", action="store_true", help="实际写盘（默认只报告）")
    args = ap.parse_args()

    root = resolve_data_root(args.data)
    os.environ["AUTOLABEL_DATA"] = root      # 必须在 import storage 之前设置

    import instancelock
    import storage

    print("数据目录：%s" % root)
    if not instancelock.acquire(root):
        print("检测到 AutoLabel 后端正在使用该数据目录，请先停止服务再执行。")
        return 2
    try:
        if args.project:
            pids = [args.project]
        else:
            pids = [p["id"] for p in storage.list_projects()]
        if not pids:
            print("没有找到任何项目。")
            return 0

        total_issues = 0
        total_fixed = 0
        for pid in pids:
            try:
                issues, notes, renamed, img_fixes, ann_fixes = check_project(pid, args.apply)
            except Exception as e:  # noqa: BLE001
                print("\n[%s] 检查失败：%s" % (pid, e))
                total_issues += 1
                continue
            fixed = renamed + img_fixes + ann_fixes
            total_issues += len(issues)
            total_fixed += fixed
            tag = "已修复 %d 项" % fixed if args.apply else "发现 %d 项" % len(issues)
            print("\n[%s] %s" % (pid, tag))
            for msg in issues:
                print("  - %s" % msg)
            for msg in notes:
                print("  · %s" % msg)

        mode = "已修复 %d 项，剩余 %d 项需人工确认" % (total_fixed, total_issues - total_fixed) \
            if args.apply else "共发现 %d 项；加 --apply 可自动修复其中可安全处理的部分" % total_issues
        print("\n完成：%s" % mode)
        return 0
    finally:
        instancelock.release()


if __name__ == "__main__":
    sys.exit(main())
