# -*- coding: utf-8 -*-
"""五个最高价值用例（P1-5）——全部走 test_client 的 HTTP 层，不手写数据文件。

这五条覆盖的是「出错时界面上完全看不出来、却直接毁数据」的路径：
1. 版本冲突必须 409 且不写盘（两个窗口同时改，后写的静默覆盖前者 = 丢标注）
2. 空保存必须有 confirm_clear 守卫（撤销过头/画布异常把标注清空 = 丢标注）
3. 删图 → 隔离区 → 恢复，标注与标签必须完整回来
4. 导入 replace 模式无二次确认必须拒绝（覆盖人工标注）
5. 导出 ZIP 的 data.yaml 类别顺序必须与 classes.json 一致（错位 = 训练全错，界面看不出来）
"""
import io
import time

import pytest
from PIL import Image

import app as appmod
import storage
import utils


class Api:
    """带 CSRF 头的 test_client 薄封装。"""

    def __init__(self):
        self.c = appmod.app.test_client()
        assert self.c.get("/api/health").status_code == 200
        with self.c.session_transaction() as s:
            self.csrf = s.get("csrf", "")

    def _h(self, headers):
        h = dict(headers or {})
        h.setdefault("X-CSRF-Token", self.csrf)
        return h

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def post(self, url, **kw):
        kw["headers"] = self._h(kw.get("headers"))
        return self.c.post(url, **kw)

    def put(self, url, **kw):
        kw["headers"] = self._h(kw.get("headers"))
        return self.c.put(url, **kw)

    def delete(self, url, **kw):
        kw["headers"] = self._h(kw.get("headers"))
        return self.c.delete(url, **kw)


@pytest.fixture()
def api():
    return Api()


def _png_bytes(w=100, h=80, color=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    buf.seek(0)
    return buf


def _mk_project(api, name):
    r = api.post("/api/projects", json={"name": name})
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()["project"]["id"]


def _mk_image(api, pid, name="a.png"):
    r = api.post(f"/api/projects/{pid}/images",
                 data={"files": [(_png_bytes(), name)]},
                 content_type="multipart/form-data")
    assert r.status_code == 200, r.get_data(as_text=True)
    out = r.get_json()["results"][0]
    assert out["ok"], out
    return out["image"]


def _ann(version, class_id=0):
    return [{"id": "t1", "type": "bbox", "class_id": class_id, "seq": 1,
             "data": {"bbox": {"x": 10, "y": 10, "w": 30, "h": 30}}}]


def _get_version(api, pid, iid):
    r = api.get(f"/api/projects/{pid}/images/{iid}/annotations")
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def _wait_task(api, tid, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = api.get(f"/api/tasks/{tid}")
        assert r.status_code == 200
        t = r.get_json()
        if t.get("status") in ("done", "error", "cancelled"):
            return t
        time.sleep(0.15)
    raise AssertionError("任务超时未完成")


def test_version_conflict_returns_409_and_no_write(api):
    pid = _mk_project(api, "冲突-" + utils.new_id()[:8])
    iid = _mk_image(api, pid)["id"]
    first = _get_version(api, pid, iid)
    v = first["version"]
    # 保存一次到 v+1
    r = api.put(f"/api/projects/{pid}/images/{iid}/annotations",
                json={"annotations": _ann(v), "version": v})
    assert r.status_code == 200
    assert r.get_json()["version"] == v + 1
    # 用旧版本号再保存 → 必须 409，且磁盘内容仍是 v+1 那次的结果
    r = api.put(f"/api/projects/{pid}/images/{iid}/annotations",
                json={"annotations": _ann(v, class_id=1), "version": v})
    assert r.status_code == 409
    assert r.get_json()["code"] == "version_conflict"
    cur = storage.get_annotations(pid, iid, strict=True)
    assert cur["version"] == v + 1
    assert cur["annotations"][0]["class_id"] == 0      # 旧版本请求的内容没有写进去


def test_empty_save_requires_confirm_clear(api):
    pid = _mk_project(api, "空保存-" + utils.new_id()[:8])
    iid = _mk_image(api, pid)["id"]
    v = _get_version(api, pid, iid)["version"]
    r = api.put(f"/api/projects/{pid}/images/{iid}/annotations",
                json={"annotations": _ann(v), "version": v})
    assert r.status_code == 200
    # 不带 confirm_clear 的空保存 → 409 拒绝，原标注不变
    r = api.put(f"/api/projects/{pid}/images/{iid}/annotations",
                json={"annotations": [], "version": _get_version(api, pid, iid)["version"]})
    assert r.status_code == 409
    assert r.get_json()["code"] == "clear_confirm_needed"
    assert len(storage.get_annotations(pid, iid)["annotations"]) == 1
    # 带 confirm_clear 才放行
    r = api.put(f"/api/projects/{pid}/images/{iid}/annotations",
                json={"annotations": [], "version": _get_version(api, pid, iid)["version"],
                      "confirm_clear": True})
    assert r.status_code == 200
    assert storage.get_annotations(pid, iid)["annotations"] == []


def test_delete_image_isolation_restore_roundtrip(api):
    pid = _mk_project(api, "恢复-" + utils.new_id()[:8])
    img = _mk_image(api, pid)
    iid = img["id"]
    # 建一个标签并打上
    r = api.post(f"/api/projects/{pid}/tags", json={"name": "待复核"})
    assert r.status_code == 200
    tag = r.get_json().get("tag") or r.get_json()
    tag_id = tag.get("id") if isinstance(tag, dict) else None
    assert tag_id, r.get_data(as_text=True)
    v = _get_version(api, pid, iid)["version"]
    r = api.put(f"/api/projects/{pid}/images/{iid}/annotations",
                json={"annotations": _ann(v), "version": v})
    assert r.status_code == 200
    r = api.put(f"/api/projects/{pid}/images/{iid}/tags", json={"tags": [tag_id]})
    assert r.status_code == 200, r.get_data(as_text=True)

    # 软删除 → 待恢复区
    r = api.delete(f"/api/projects/{pid}/images/{iid}?confirm=1")
    assert r.status_code == 200
    r = api.get(f"/api/projects/{pid}/isolation")
    items = [m for m in r.get_json()["items"] if m["id"] == iid]
    assert items and items[0]["recoverable"], r.get_data(as_text=True)
    assert items[0]["ann_count"] == 1

    # 恢复 → 标注与标签都必须回来
    r = api.post(f"/api/projects/{pid}/isolation/{iid}/restore")
    assert r.status_code == 200, r.get_data(as_text=True)
    cur = storage.get_annotations(pid, iid, strict=True)
    assert len(cur["annotations"]) == 1
    assert cur["annotations"][0]["data"]["bbox"]["w"] == 30
    assert storage.image_tags_of(pid, iid) == [tag_id]


def test_import_replace_requires_confirm(api):
    pid = _mk_project(api, "导入-" + utils.new_id()[:8])
    r = api.post(f"/api/projects/{pid}/import/execute",
                 json={"mode": "replace", "source": "x"})
    assert r.status_code == 400
    body = r.get_json()
    assert body["code"] == "need_replace_confirm"


def test_export_data_yaml_class_order_matches_classes_json(api):
    """类别顺序错位是最难自查的数据事故：界面上完全看不出来，训练全错。"""
    pid = _mk_project(api, "导出-" + utils.new_id()[:8])
    img = _mk_image(api, pid)
    # 三个类别（乱序创建，靠 id 排序对齐）
    names = ["板件", "车门", "大灯"]
    for n in names:
        r = api.post(f"/api/projects/{pid}/classes", json={"name": n})
        assert r.status_code == 200
    classes = storage.get_classes(pid)
    v = _get_version(api, pid, img["id"])["version"]
    ann = _ann(v, class_id=2)     # 用最后一个类别标注，保证非空
    r = api.put(f"/api/projects/{pid}/images/{img['id']}/annotations",
                json={"annotations": ann, "version": v})
    assert r.status_code == 200, r.get_data(as_text=True)

    r = api.post(f"/api/projects/{pid}/export", json={"formats": ["yolo"]})
    assert r.status_code == 200, r.get_data(as_text=True)
    t = _wait_task(api, r.get_json()["task_id"])
    assert t["status"] == "done", t

    import json as _json
    import zipfile
    export_file = storage.get_project(pid)["export_history"][-1]["file"]
    zip_path = utils.safe_join(storage.proot(pid), "exports", export_file)
    with zipfile.ZipFile(zip_path) as zf:
        assert "dataset/data.yaml" in zf.namelist()
        yaml_text = zf.read("dataset/data.yaml").decode("utf-8")
        labels = [n for n in zf.namelist() if n.startswith("dataset/labels/")]
        assert labels, "labels 目录为空"
    # data.yaml 的 names 行
    names_line = [l for l in yaml_text.splitlines() if l.startswith("names:")]
    assert names_line, yaml_text
    yaml_names = _json.loads(names_line[0][len("names:"):].strip())
    # 类别顺序必须 == classes.json 按 id 排序后的顺序（exporter 的既定契约）
    expect = [c["name"] for c in sorted(classes, key=lambda c: c["id"])]
    assert yaml_names == expect, f"data.yaml 顺序 {yaml_names} != classes 顺序 {expect}"
