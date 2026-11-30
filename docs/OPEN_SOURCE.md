# 开源发布说明（本副本的清理记录）

本目录是 `AutoLabel` 的**开源副本**，由私有开发目录复制后做了“去隐私、去运行产物、
补齐社区文件”的处理。原始开发目录未被修改。

## 一、已移除的部分

### 1. 用户数据与运行产物（绝不能公开）

| 路径 | 原因 |
| --- | --- |
| `data/` | 真实项目、账号、API Key、短信凭证、审计日志、会话密钥 |
| `logs/` | 运行日志，含本机路径与用户操作记录 |
| `weights/` | 模型权重（含自训练模型），体积大且可能含训练数据信息 |
| `mobileclip_blt.ts` | 599 MB CLIP 文本编码器 |
| `cloudflared.exe` | 55 MB 第三方二进制（应由下载脚本获取） |
| `build/`、`dist/`、`installer/output/` | 打包产物（3.5 GB 级） |
| `evidence/`、`tools/_audit2/out/`、`tools/_tagaudit/out/` | 截图、日志、审计报告 |
| `evil/`、`relative/` | 早期验证路径穿越时误建的目录 |
| `__pycache__/`、`.pytest_cache/`、`.ruff_cache/` | 缓存 |
| `.git/` | 私有提交历史（可能包含已删除的敏感文件） |

### 2. 个人 / 机器相关信息

| 路径 | 原因 |
| --- | --- |
| `AI_CONTEXT.md`、`PROGRESS.md`、`START_HERE.md` | 内部开发上下文与进度记录 |
| `提示词_*.md`、`网页性能优化报告.md` | 内部需求/优化记录 |
| `文档/`（约 20 份） | 验收报告、深度检查报告、审计报告、个人固定流程 |
| `docs/`（原目录） | 打包基线、环境快照、路径台账等机器相关信息 |
| `打开AutoLabel网页.url` | 本机快捷方式 |
| `make_lnk.py / make_lnk.iss / make_lnk.vbs / make_lnk.exe` | 指向本机 `D:\AutoLabel\App` 的快捷方式生成工具 |
| `scripts/`（整套探针/验收脚本） | 一次性开发探针，依赖本机密码环境变量 |
| `tools/_deep_check_*.py`、`tools/check_*.py`、`tools/ui_*.py` 等 | 一次性界面/接口探针 |

### 3. 硬编码本机安装路径

- `installer/AutoLabel.iss`：`DefaultDirName=D:\AutoLabel` → `{localappdata}\Programs\AutoLabel`
- `installer/AutoLabel-Models.iss`：默认目录与注册表兜底路径同步改为 `{localappdata}\Programs\AutoLabel`
- `requirements.lock`：删除指向本机临时目录的 `lightglue @ file:///...`（代码未使用）
- `docs/` 与 lock 中的 `C:\Users\<用户名>` 已全部替换（本副本已不包含这些文档）

## 二、已增加的部分

| 文件 | 作用 |
| --- | --- |
| `LICENSE` | AGPL-3.0 全文（依赖 Ultralytics 的必然结果） |
| `THIRD_PARTY_NOTICES.md` | 第三方组件、模型权重的许可与归属 |
| `README.md` 第 11 节 | 许可与合规说明 |
| `README.en.md` | 英文 README（与中文版互相链接，内容与截图一一对应） |
| `CONTRIBUTING.md` | 开发环境、提交前自检、代码约定、PR 要求 |
| `SECURITY.md` | 漏洞报告渠道、部署安全边界（公网暴露/权重/隧道） |
| `CODE_OF_CONDUCT.md` | 社区行为准则 |
| `CHANGELOG.md` | 版本记录（0.1.0 起） |
| `.github/workflows/ci.yml` | Windows + Python 3.11 上跑 compileall / ruff / pytest |
| `.github/ISSUE_TEMPLATE/*.yml` | Bug 与功能建议模板 |
| `.github/pull_request_template.md` | PR 自检清单 |
| `.gitattributes` | 统一换行与二进制标记 |
| `.editorconfig` | 缩进/编码/换行约定 |
| `docs/CONFIGURATION.md` | 环境变量、数据目录结构、备份方式 |
| `docs/DESIGN.md` | 公开的架构与设计取舍说明 |
| `docs/images/*.png` | README 演示截图（由 `tools/make_sample.py` 的合成数据生成，无真实内容） |
| `docs/OPEN_SOURCE.md` | 本次清理台账 + 发布前检查清单 |
| `scripts/cleanup_dirty_data.py` | 历史数据体检/清洗（默认只报告） |

## 三、发布前检查清单

- [ ] `python -m compileall -q .` 无报错
- [ ] `ruff check .` 通过
- [ ] `python -m pytest -q` 全绿
- [ ] 全仓库搜索 `C:\Users`、`D:\AutoLabel`、真实姓名/手机号/邮箱，确认无残留
- [ ] 确认没有 `data/`、`weights/`、`*.log`、`*.zip`、`*.exe` 被提交
- [ ] 确认 `git status` 中不存在历史误提交的大文件（必要时用 `git filter-repo`）
- [ ] 新建空仓库后首次提交，再打 tag（不要把私有历史推上去）
- [ ] 按 AGPL-3.0 在发布页提供源码获取方式

## 四、如何运行这份副本

```bat
py -3.11 -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements-core.txt -r requirements-dev.txt
python app.py
```

启用本地 YOLO（可选，约 2.5–3 GB）：

```bat
install-yolo.bat
python download_weights.py
```

> 首次启动会在 `data/` 下生成全新的空数据目录，不会包含任何原有项目。
