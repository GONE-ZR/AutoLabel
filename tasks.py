# -*- coding: utf-8 -*-
"""异步任务管理器：单工作线程串行执行，适配 Cloudflare 隧道 100 秒超时——
所有批量推理/导出/快照回退均通过 POST 拿 task_id，前端轮询 GET /api/tasks/<id>。"""
import logging
import os
import queue
import threading
import time
import traceback

log = logging.getLogger("autolabel.tasks")

MAX_TASKS = 200

_project_locks_guard = threading.Lock()
_project_locks = {}  # pid -> 锁定的任务类型（"predict" / "restore" / "export"）


def acquire_project_lock(pid: str, kind: str) -> bool:
    with _project_locks_guard:
        if _project_locks.get(pid):
            return False
        _project_locks[pid] = kind
        return True


def release_project_lock(pid: str) -> None:
    with _project_locks_guard:
        _project_locks.pop(pid, None)


class Task:
    def __init__(self, tid: str, kind: str, pid: str = "", total: int = 0, label: str = ""):
        self.id = tid
        self.kind = kind
        self.pid = pid
        self.total = total
        self.current = 0
        self.status = "pending"   # pending/running/done/error/cancelled
        self.progress = 0
        self.eta_seconds = None
        self.tokens_used = 0
        self.errors = []
        self.result = {}
        self.label = label
        self.cancelled = False
        self.created_at = time.time()
        self.started_at = None
        self.finished_at = None
        # 并发任务（如 VL API 多路并行识别）会从多个线程同时上报进度，
        # 保护 current/progress 的读-改-写，避免计数丢失导致进度倒退。
        self._lock = threading.RLock()

    def step(self, n: int = 1, tokens: int = 0) -> None:
        with self._lock:
            self.current += n
            if tokens:
                self.tokens_used += tokens
            self.progress = int(self.current / self.total * 100) if self.total else 100
            if self.started_at and self.current:
                elapsed = time.time() - self.started_at
                remain = elapsed / self.current * (self.total - self.current)
                self.eta_seconds = max(0, int(remain))

    def add_error(self, msg: str) -> None:
        self.errors.append(msg)
        if len(self.errors) > 200:
            self.errors = self.errors[-200:]

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in (
            "id", "kind", "pid", "total", "current", "status", "progress",
            "eta_seconds", "tokens_used", "errors", "result", "label", "cancelled")}

    def should_stop(self) -> bool:
        """任务体每处理一个单元调用一次：收到取消请求即提前退出（已完成的部分保留）。"""
        return self.cancelled


class TaskManager:
    def __init__(self):
        self.tasks = {}
        self.order = []
        self.q = queue.Queue()
        self.workers = []
        for i in range(self._worker_count()):
            w = threading.Thread(target=self._run, daemon=True, name=f"al-task-worker-{i}")
            w.start()
            self.workers.append(w)
        # 向后兼容：保留单 worker 引用（指向第一个 worker）
        self.worker = self.workers[0]

    @staticmethod
    def _worker_count() -> int:
        """任务工作线程数：默认 1（串行，与原行为完全一致，零风险）。

        可经环境变量 AUTOLABEL_TASK_WORKERS 调大（1-4）——不同项目的
        导出/导入/快照等非推理任务可并行；推理任务由 inference 的
        _infer_lock 串行保护，同一项目仍由 _project_locks 串行，保证数据一致。"""
        try:
            n = int(os.environ.get("AUTOLABEL_TASK_WORKERS", "1"))
        except (TypeError, ValueError):
            n = 1
        return max(1, min(n, 4))

    def submit(self, kind: str, fn, pid: str = "", total: int = 0, label: str = "") -> str:
        import uuid
        tid = uuid.uuid4().hex[:16]
        t = Task(tid, kind, pid, total, label)
        self.tasks[tid] = t
        self.order.append(tid)
        # 审计 🟡7：淘汰只针对已结束的任务——旧实现按提交顺序盲删，
        # 连仍在排队/执行中的任务一起删，前端轮询会得到"任务不存在"而误判失败重跑
        while len(self.order) > MAX_TASKS:
            evicted = False
            for old in list(self.order):
                ot = self.tasks.get(old)
                if ot and ot.status in ("done", "error", "cancelled"):
                    self.order.remove(old)
                    self.tasks.pop(old, None)
                    evicted = True
                    break
            if not evicted:
                break
        self.q.put((t, fn))
        return tid

    def get(self, tid: str):
        return self.tasks.get(tid)

    def cancel(self, tid: str) -> bool:
        """请求取消：pending 直接标记；running 由任务体在下一个单元前自行退出。"""
        t = self.tasks.get(tid)
        if not t or t.status in ("done", "error", "cancelled"):
            return False
        t.cancelled = True
        if t.status == "pending":
            t.status = "cancelled"
            t.finished_at = time.time()
        return True

    def _run(self):
        while True:
            t, fn = self.q.get()
            if t.status == "cancelled":
                # 排队中被取消：worker 不会再执行，必须在这里释放项目锁
                t.finished_at = time.time()
                if t.pid:
                    release_project_lock(t.pid)
                continue
            t.status = "running"
            t.started_at = time.time()
            try:
                t.result = fn(t) or {}
                if t.cancelled:
                    t.status = "cancelled"
                else:
                    t.status = "done"
                    if t.errors and t.kind in ("predict", "restore"):
                        res = t.result or {}
                        # 预测任务：全部失败（processed=0）才算 error，部分成功仍标 done
                        if (t.kind == "predict" and res.get("processed", 1) == 0) or \
                                (t.kind != "predict" and t.current == 0):
                            t.status = "error"
            except Exception as e:  # 全局兜底：任务失败不影响服务
                log.error("任务 %s 失败: %s\n%s", t.id, e, traceback.format_exc())
                t.add_error(f"任务失败：{e}")
                t.status = "cancelled" if t.cancelled else "error"
            finally:
                if not t.cancelled:
                    t.progress = 100
                t.finished_at = time.time()
                if t.pid:
                    release_project_lock(t.pid)


manager = TaskManager()
