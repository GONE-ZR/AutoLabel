# 配置与环境变量

所有配置都有默认值，正常使用不需要设置任何环境变量。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AUTOLABEL_DATA` | `<程序目录>/data` | 数据根目录（项目、设置、日志）。优先级高于界面里的“数据位置”指针文件 |
| `AUTOLABEL_PORT` | `5180` | 监听端口。隧道会自动使用同一端口回源，改端口时两边都以此为准 |
| `AUTOLABEL_SECRET_KEY` | 自动生成并落盘 | 会话签名密钥。多实例/容器部署时显式指定同一值 |
| `AUTOLABEL_NO_BROWSER` | 未设置 | 设为 `1` 时启动后不自动打开浏览器（服务器/无桌面环境） |
| `AUTOLABEL_NO_TUNNEL` | 未设置 | 设为 `1` 时禁用隧道（离线或安全隔离环境） |
| `AUTOLABEL_TRUST_LOOPBACK` | `1` | 回环请求免登录。用 frp / socat / SSH -L 自建转发时设为 `0` |
| `AUTOLABEL_TASK_WORKERS` | `1` | 异步任务（导入/导出/预标注）并发数。显存小时保持 1 |
| `AUTOLABEL_DEBUG` | 未设置 | 设为 `1` 开放调试接口（仅开发用，生产不要开） |
| `AUTOLABEL_CLOUDFLARED_SHA256` | 内置值 | 覆盖 cloudflared 二进制的期望摘要（升级版本时使用） |

## 数据目录结构

```
data/
├── projects/<pid>/
│   ├── project.json        项目元数据（名称、分组、标签、快照列表）
│   ├── classes.json        类别表（id/name/color，顺序即导出顺序）
│   ├── meta.db             SQLite 索引（图片、状态、标签关联、不确定度）
│   ├── images/             普通图片（内容哈希命名）
│   ├── thumbs/             缩略图
│   ├── annotations/        每图一个 JSON（version + annotations + annotation_hash）
│   ├── snapshots/          版本快照（只存元数据）
│   ├── exports/            导出产物
│   └── isolation/          隔离区（删除的图片/标注可恢复）
├── settings.json           账号、API、短信、权重目录等设置
├── audit.log               操作审计（5 MB 轮转）
└── data-location.json      数据位置指针（位于默认 data/ 下）
```

## 备份

- 版本快照：界面内创建/回退，最多保留 30 个。
- 完整备份：直接复制整个 `data/` 目录。停止服务后复制可保证 SQLite(WAL) 一致。
- 源码备份：`python tools/backup.py source`（生成 zip 到上一级 `_归档/`）。
