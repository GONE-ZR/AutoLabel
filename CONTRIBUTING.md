# 贡献指南

感谢你愿意改进 AutoLabel。本项目是 Windows 本机运行的图像标注/数据集管理工具，
后端 Python 3.11 + Flask，前端为原生 HTML/CSS/JS（无 Node 构建链）。

## 开发环境

```bat
py -3.11 -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements-core.txt -r requirements-dev.txt
python app.py            :: 仅启动本地服务（默认 127.0.0.1:5180）
```

启用本地 YOLO 推理需要额外安装（约 2.5–3 GB）：

```bat
install-yolo.bat
python download_weights.py
```

## 提交前自检

```bat
python -m compileall -q .
ruff check .
python -m pytest -q
```

- ruff 只把错误级规则（E9 / F）作为门禁，风格问题不作为阻断条件。
- `tests/` 必须全部通过；新增修复请尽量补一条能复现问题的用例。
- 改动涉及数据写入时，优先保证「失败可回滚、操作前有备份」，不要引入半写状态。

## 代码约定

- 注释用中文，解释“为什么这样做”，不要复述代码在做什么。
- 数据目录、端口、权重目录等一律通过 `utils` / `appcommon` 解析，不要硬编码盘符。
- 任何来自外部的路径都要走 `safe_join` / `fsops._check` / `validate_weight_path` 校验。
- 下载的可执行文件或模型权重必须带 SHA256 校验；新增权重先补 `download_weights.SHA256`。

## Pull Request

1. 一个 PR 只做一件事，说明“问题是什么、怎么验证”。
2. 界面改动请附截图（移动端与桌面端各一张）。
3. 不要提交 `data/`、`weights/`、`logs/`、`dist/`、`build/` 等运行产物（已在 `.gitignore` 中）。

## 许可

提交代码即表示你同意以 AGPL-3.0 许可发布你的贡献。详见 [LICENSE](LICENSE)。
