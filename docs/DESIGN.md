# 架构与设计取舍

这份文档给准备读源码或提交 PR 的人一个全局视角；具体行为以代码与 README 为准。

## 1. 进程与网络

```
浏览器 / 手机 ──HTTP──> waitress (127.0.0.1:5180) ──> Flask 蓝图
                                     │
                                     └─ 可选：cloudflared quick tunnel（公网域名）
```

- **单进程 + 多线程**：`tasks.py` 里有一个小型任务池（默认 1 个 worker，可用
  `AUTOLABEL_TASK_WORKERS` 调整），导入、导出、预标注等重活都走后台任务，避免请求超时。
- **单实例**：`instancelock.py` 按数据目录哈希创建互斥量，同一份数据只允许一个后端，
  防止两个进程同时对同一标注文件做「读-改-写」。
- 只监听回环地址；公网能力是显式可选的，并且要求先设置访问密码。

## 2. 数据分层

每个项目是一个自包含目录：

- `meta.db`（SQLite / WAL）：图片索引、状态、标签关联、不确定度、嵌入向量。
- `annotations/<id>.json`：**标注的唯一事实来源**，带 `version` 与 `annotation_hash`。
- `images/`：按内容哈希命名的图片，天然去重、不可变。
- `project.json` / `classes.json`：项目元数据与类别表。

设计原则：

1. **标注不进数据库**。标注结构演进频繁，JSON 便于逐图读写、备份与人工排查；
   SQLite 只存可重建的索引字段（状态、版本号、哈希）。
2. **内容寻址**。图片名是内容哈希，同一文件重复导入不会产生副本；
   重命名只改 `orig_name`，不动磁盘文件。
3. **失败可回滚**。写 JSON 用 `tmp + os.replace` 原子替换；DB 更新失败会回滚 JSON；
   删除进隔离区；类别重排/删除前自动快照。
4. **锁的粒度**。`_ann_lock` / `_cls_lock` / `_project_lock` 是进程内互斥；
   `_db` 首次建表带双重检查，避免多线程同时执行 DDL。

## 3. 请求链路

`app.py` 创建 Flask 应用并注册蓝图：

| 蓝图 | 职责 |
| --- | --- |
| `routes_core.py` | 项目、类别、导入、健康检查 |
| `routes_images.py` | 上传、列表、批处理、移动项目 |
| `routes_batches.py` | 用户文件夹（批次）导入、编号、解除登记 |
| `routes_data.py` | 快照、隔离区、导出、数据位置 |
| `routes_ai.py` | 预标注、主动学习、嵌入检索、SAM、权重下载 |
| `routes_system.py` | 设置、权重、隧道、审计、文件浏览 |

请求进来先过 `auth.py` 的 `before_request`：校验登录态、CSRF、公网访问密码；
回环请求默认免登录（`AUTOLABEL_TRUST_LOOPBACK=0` 可关闭）。

## 4. 版本快照与隔离区

- **快照只存元数据**（图片清单 + 标注内容 + 分组/标签），不复制图片，因此创建只需毫秒级。
- 回退时先自动备份当前状态（最多 5 份），失败自动还原，避免「回退到一半」。
- 删除图片时把文件与标注移入 `isolation/`，恢复时按 `abs_path` 放回原位；
  批次图片记录原路径，普通图片回到 `images/`。

## 5. 前端

原生 HTML + CSS + Canvas，没有构建步骤：

- `static/js/app.js`：状态机（`S`）、视图渲染、列表与批量操作。
- `static/js/editor.js`：画布坐标系、绘制、命中测试、顶点编辑、吸附。
- `static/js/ui.js`：通用组件（弹窗、Toast、Esc 关闭等）。
- `templates/index.html`：一次性骨架，视图内容由 JS 渲染。

取舍：不做前端框架与打包链，换来「拷走就能跑、无 node_modules」。代价是手写 DOM 较多，
所以约定：所有用户输入渲染必须过 `UI.esc`，事件绑定集中在 `bind*` 函数。

## 6. 安全边界

- 路径：外部输入一律经 `safe_join` / `fsops._check` 校验，拒绝上跳段与绝对路径注入。
- 权重：`validate_weight_path` 限制在权重目录/数据目录内；下载带 SHA256 校验。
- 上传：文件名取 basename；解码前检查像素上限，避免超大图打爆内存。
- 导出：文件名与 `data.yaml` 做转义，类别名不会破坏 YAML 结构。
- 公网：未设置密码不启动隧道；隧道回源自检，避免把错误端口暴露出去。

## 7. 扩展点

- **新导出格式**：`exporters.py` 增加分支，并在 `routes_data.api_export` 的参数校验里登记。
- **新推理后端**：`inference.py` 提供统一返回结构（框/多边形 + 类别 id + 置信度），
  路由层不关心具体模型。
- **新分割后端**：`segmentation.py` 按优先级探测 sam2 → mobile_sam → FastSAM，
  新增后端实现 `status / preload / predict / clear_cache` 即可。
- **新前端视图**：在 `templates/index.html` 加 `data-view` 按钮，在 `app.js` 的
  `buildView` 里注册渲染函数，并同步 `VIEW_TITLES`。
