# AutoLabel — 高精度标注与数据集管理工具

[English](README.en.md) | 简体中文

在 Windows 本机运行的图像标注与数据集管理服务，通过 Cloudflare Tunnel 暴露公网，手机任意网络可上传、预标注、精修、分组、版本管理与批量导出。面向 YOLO 检测与实例分割数据集，支持矩形框与多边形掩码。

> 边界：不做模型训练、团队协作、视频标注、云端存储。预标注提供【本地离线 YOLO】与【VL 视觉 API 增强】两种模式，API 模式纯可选。

## 功能特性

- **标注**：矩形框、多边形掩码、椭圆；顶点吸附、撤销/重做、快捷键、缩放平移
- **预标注**：本地 YOLO 检测/分割，可选 VL 视觉 API 增强；SAM2 点/框交互式分割
- **管理**：类别与颜色、图片分组、自动划分 train/val，图片按内容哈希去重
- **版本与恢复**：快照与回退、隔离区误删恢复、操作审计日志
- **导出**：YOLO 检测 / YOLO-Seg / VOC XML / COCO JSON / LabelMe JSON
- **多端**：桌面浏览器与手机 PWA，Cloudflare Tunnel 公网访问，纯本地无 CDN

---

## 界面预览

> 以下截图来自 `tools/make_sample.py` 生成的合成示例项目，不含任何真实数据。

**标注画布（桌面端）**：矩形框与多边形掩码，支持顶点吸附、类别切换、撤销/重做与 SAM 交互式分割。

![标注画布](docs/images/02-annotate.png)

| 项目管理 | 类别管理 |
| --- | --- |
| ![项目管理](docs/images/01-projects.png) | ![类别管理](docs/images/05-classes.png) |

| 版本快照 | 图片管理 |
| --- | --- |
| ![版本快照](docs/images/04-snapshots.png) | ![图片管理](docs/images/03-images.png) |

**移动端**：通过 Cloudflare Tunnel 在手机浏览器里上传、标注、精修。

<img src="docs/images/06-mobile.png" alt="移动端标注" width="320">

---

## 1. 安装

### 环境要求
- Windows 10/11 + Python 3.11（加入 PATH）
- 磁盘空间：核心程序约 200MB；若启用本地 YOLO 另需约 **2.5–3GB**（ultralytics 含 PyTorch），首次安装耗时可能 10–40 分钟
- 可选 GPU：NVIDIA 显卡；RTX 50 系（Blackwell）请运行 `install-cuda.bat`（CUDA 13.0 版 torch，约 1.9GB）；无 GPU 自动用 CPU

### 快速开始
```
双击桌面 AutoLabel 快捷方式（推荐，无控制台）
或双击 start.bat（同样静默启动）
```
启动时会出现一个**美式彩漫风加载窗**（半调网点 + 粗描边 + 硬阴影 + 珊瑚进度条），
后台静默启动服务；就绪后自动打开浏览器并关闭加载窗。`start.bat` 只负责检查
Python/核心依赖，然后交给 `launcher.pyw`（pythonw 无控制台运行）。
若 60 秒仍未就绪，会弹窗并给出 `data/logs/launcher-app.log` 路径。

### 启用本地 YOLO（可选）
```
双击 install-yolo.bat        # 安装 ultralytics + torch（2.5-3GB）
python download_weights.py   # 预下载轻量权重到 weights/
```
权重默认从 GitHub（ultralytics 官方 release）下载；断网或下载失败时程序给出明确提示不卡死，可手动下载 `.pt` 放入 `weights/` 目录。也可在界面中直接输入任意 `.pt` 权重的绝对路径（自定义权重导入）。

### 启用 GPU（RTX 50 系 / Blackwell）
```
双击 install-cuda.bat        # 安装 CUDA 13.0 版 PyTorch（约 1.9GB）
# 等价命令：python -m pip install -r requirements-cuda.txt
```
- RTX 50 系是 Blackwell（sm_120），必须 **CUDA 12.8+** 的 torch；本项目实测 **torch 2.12.0+cu130 + RTX 5070 Laptop 8GB** 可用
- 装好后 YOLO / YOLO-World / SAM2 会自动使用 GPU（界面会显示 `GPU` 与显卡名）；没装 CUDA 或驱动不支持时自动退回 CPU，不需要改配置

### 前端说明（技术取舍）
前端为原生 HTML + 原生 JS + Canvas。因目标环境无 Node 构建链，未使用 Tailwind 编译产物，改为**手写预编译 CSS**（`static/css/app.css`）：以 CSS 变量管理全部设计令牌（颜色/圆角 10–16px/4 倍数间距/分层阴影/缓动），复刻 shadcn/ui 的视觉与交互规范（细边框、克制圆角、Radix 式微动效），**完全本地化、无任何 CDN 依赖**。

## 1.5 配置（可选）

所有配置均有默认值，正常使用无需设置环境变量。常用变量：

| 变量 | 默认 | 用途 |
| --- | --- | --- |
| `AUTOLABEL_DATA` | `<程序目录>/data` | 数据根目录 |
| `AUTOLABEL_PORT` | `5180` | 监听端口 |
| `AUTOLABEL_SECRET_KEY` | 自动生成并落盘 | 会话签名密钥 |
| `AUTOLABEL_NO_BROWSER` | 未设置 | `1` = 不自动打开浏览器 |
| `AUTOLABEL_NO_TUNNEL` | 未设置 | `1` = 禁用公网隧道 |
| `AUTOLABEL_TASK_WORKERS` | `1` | 异步任务并发数 |

完整列表与数据目录结构见 [docs/CONFIGURATION.md](docs/CONFIGURATION.md)。

---

## 2. 首次设置密码

首次启动后，在本机打开的页面（仅 127.0.0.1 可操作）设置登录密码：**至少 8 位且同时包含字母与数字**，werkzeug 哈希存储于 `data/settings.json`。

设置完成后公网隧道自动开启。登录策略：
- 同 IP 每分钟最多 5 次失败；连错 10 次锁定 5 分钟
- 会话闲置 60 分钟失效；Cookie 为 HttpOnly + SameSite=Lax，经隧道（https）访问时附加 Secure
- 所有 `/api/*` 未登录返回 401；状态变更接口校验 CSRF Token 与 Origin/Referer

---

## 3. 手机使用与 PWA

1. 本机首页会显示**公网地址与二维码**，手机扫码直达
2. 手机浏览器菜单选「添加到主屏幕」即可以 PWA（standalone）方式使用
3. **quick tunnel 每次重启地址会变**，变更后需重新打开新地址并重新添加 PWA
4. 手机相册多选上传即可；手机端不支持文件夹选择（桌面端支持 webkitdirectory）
5. 断网时显示离线页；已保存的标注都在本机，恢复网络后继续

### 固定公网地址（可选升级）
quick tunnel 免费但不固定。如需固定地址：
```
cloudflared tunnel login
cloudflared tunnel create autolabel
cloudflared tunnel route dns autolabel label.你的域名.com
cloudflared tunnel run --url http://127.0.0.1:5180 autolabel
```
将 `tunnel.py` 中启动参数替换为命名隧道命令即可（或直接用上面的命令替代自动隧道）。

---

## 4. 数据组织

```
data/
  settings.json          # 密码哈希、API 配置（Key 明文仅存此文件）
  audit.log              # 关键操作审计日志
  projects/<项目id>/
    project.json         # 元数据、分组、标签、快照索引、编号策略
    classes.json         # {id, name, color}，导出按 id 排序
    meta.db              # SQLite 图片索引/分组归属/标签关联
    images/              # 原图（内容哈希命名，不可变，EXIF 已校正）
    thumbs/              # 缩略图与显示缓存
    annotations/<iid>.json  # 每图标注数组 + 版本号
    snapshots/           # 快照（只存元数据）
    exports/             # 导出 ZIP
    isolation/           # 回退隔离区 / 删除图片暂存
```

**坐标规范**：存储一律为原图像素（bbox `{x,y,w,h}`、polygon `[[x,y],...]`），画布缩放只影响显示；导出时才归一化。带 EXIF 方向的手机照片导入时自动校正，标注与显示统一基于校正后的图。大于 2000 万像素的图显示时服务端降采样，存储与导出仍用原图坐标。

**数据根目录可切换（新增）**，三级优先级：`环境变量 AUTOLABEL_DATA` > `data/data-location.json 指针` > 默认 `data/`。五项增强新增的数据都在数据根目录内：`models.json`（开放词表映射）、`cache/sam/`（分割缓存）、`logs/`（运行日志）；权重仍固定在 `weights/`（故意不随数据走）。

```
data/
  models.json            # 开放词表 提示词→项目类别 映射（新增）
  cache/sam/             # SAM 分割结果缓存（同图同点 5 分钟内复用，新增）
  logs/autolabel.log     # 运行日志（新增，轮转 2MB×3）
  data-location.json     # 仅默认 data/ 下：自定义数据根的指针文件
```

**自动保存**：标注变更后 800ms 防抖写盘；切图、切项目、关闭页面前强制保存。多标签页通过版本号检测冲突（409 提示刷新）。

---

## 5. 使用流程

### 5.1 类别与图片
- 拖拽/多选上传：jpg/jpeg/png/webp，单图 ≤20MB、每批 ≤50 张；前端每请求分批 ≤4 张以避开隧道 100MB 请求体上限；失败项逐条列出可重试；重复图片自动跳过
- 类别支持增删改、颜色、重排（id 自动连续）；删除被使用的类别会把受影响标注标记 `invalid_class` 进校验面板，不静默删除
- 支持 classes.txt 导入导出

### 5.2 画布标注
- 工具：选择 / 矩形 / 多边形 / 顶点编辑 / 删除
- 矩形：拖拽创建、八方向缩放、整体移动、方向键微移 1px（Shift 10px）
- 多边形：点击打点、双击或回车闭合、Esc 取消、边线中点「+」插入顶点；顶点命中半径桌面 8px、触屏 24px；顶点 <3 禁止闭合
- 快捷键：Ctrl+Z/Y 撤销重做（上限 100 步，一次拖拽只占一步）、Delete 删除、1–9 切换类别、Space 平移、F 适配窗口
- 编号可开关/调字号/双色策略（单图重置 / 全局连续，删除自动重排）
- 低置信（API 模式 <0.6）黄色虚线 + 「建议复核」；校验异常红色描边

### 5.3 预标注
**模式 A：本地离线 YOLO（推荐）**
选择 `weights/` 中的 .pt 或输入自定义路径；模型类别与项目类别按名称自动映射，可手动调整；可调置信度阈值与 NMS IoU；分割权重输出掩码并经 OpenCV 提轮廓 + approxPolyDP 简化为可编辑顶点。**全程不联网**。有 CUDA 时单图热推理约 0.02 秒（RTX 5070 实测），无 GPU 时约 1–3 秒/张（CPU, 1080p）。支持 YOLOv8 / v11 / v12（v9 支持不全，避开）。

**模式 B：VL 视觉 API（可选）**
设置中配置 OpenAI 兼容接口（base_url、model、api_key），Key 保存后前端仅显示掩码（如 `sk-****a1b2`）。执行时显示实时进度与已用 Token。
> ⚠ **能力边界：API 模式仅支持检测框**——纯文本视觉模型无法输出像素级掩码。需要掩码请使用本地分割权重。
> 安全边界：仅识别当张图时上传该图到你所配置的接口；离线模式图片绝不出本机。接口地址仅允许 http/https 且拒绝内网/本机/保留地址（防 SSRF）。

### 5.4 校验
免费本地规则校验（两模式共用）：空标注、越界、宽高 0、顶点不足、自相交、非法/已删类别、面积过小（阈值可配）、完全重复。画布红色描边 + 校验面板按位置列出，点击条目自动定位放大。「导出时禁止存在错误」硬开关默认开启。

### 5.5 分组与自动划分
- 内置 train/val/test + 未分组；支持自定义分组与多样本标签（模糊/小目标/遮挡/夜景/待复审/已归档，可自定义）
- 批量操作一律作用于显式勾选项；「全选当前筛选结果」显示数量；危险操作弹确认框并列出受影响数量
- 自动划分：固定随机种子（可自定义）保证两次结果完全一致；三种模式：①仅未分组（默认，保护手工分组）②全量重划分（二次确认）③按类别分层抽样；总数 <10 禁止；完成后提示检查同场景连拍泄漏
- 归档图片锁定手动移动分组（系统动作不受影响），解锁需二次确认；删除分组将图片移入未分组

### 5.6 版本快照
- 快照只存元数据（类别定义 + 每图标注/分组/标签/哈希），**绝不复制图片**
- 回退语义：新增图片移入 `isolation/`（不物理删除）、删除过的图片恢复、标注分组标签完全覆盖；回退前自动创建「回退前备份」（最多保留 5 个，超出按时间清理）
- 回退为异步任务：锁定项目 → 临时目录写入 → 校验 → 原子替换 → 失败自动回滚
- 差异对比输出四级列表（新增图片/删除图片/标注变更/分组标签变更），超 5000 张降级为仅统计
- 快照上限 30 个；隔离区可查看占用并手动清理（二次确认）

### 5.7 导出
- 格式：YOLO 检测 TXT（`class cx cy w h` 6 位小数）、YOLO-Seg TXT（归一化多边形）、VOC XML（原图像素）、COCO JSON（**纯 Python 实现 RLE**，不依赖 pycocotools）、LabelMe JSON
- ZIP 标准结构：`dataset/images/{train,val,test}/`、`dataset/labels/...`、**data.yaml**（path/train/val/test/nc/names，与 classes.txt 一致）、classes.txt、export_meta.json
- 导出范围可选全部/指定分组/指定标签；异步任务 + 进度 + 完成即下载；文件名含项目名与时间戳
- 导出不自动改归档状态；另有显式「标记为已交付」记入导出历史

### 5.8 五项增强能力（本次新增）

**① 类别分布看板（右栏「分析」页）**
- 纯 CSS 横向柱状图：每类标注数 / 含该类图片数 / 占比 / 平均每图
- 状态：标注数 <5 `critical`（⛔）、<20 `scarce`（⚠）、其余 `ok`
- 顶部指标：总标注、总图片、失衡比（最大/最小，最小 0 用 1 兜底）
- 长尾提示：标注数 < 最大类 20% 的类别单独列出；空项目显示空状态 + 「去上传图片」
- 统计口径：只算仍存在且未标 `invalid_class` 的标注；图片数为去重后的张数

**② 主动学习排序**
- 不确定度 = `1 − 平均置信度`；无任何检测结果记 `1.0`（模型最没把握）
- 「分析 → 扫描优先级」异步逐图推理落库（可用本地 YOLO 或已配置的 VL API，最多 500 张/次，支持取消）
- 图片列表排序选「主动学习优先级」：高不确定在前，未评估排最后；卡片右上角显示 `U 0.82` 徽章（≥0.7 红色）
- 快捷筛选「只看未评估」「只看高不确定 >0.7」；重新扫描覆盖旧值
- 单图失败只跳过该图，任务结束汇总成功/失败/跳过

**③ 开放词表检测（YOLO-World）**
- 预标注面板新增「开放词表」：填英文提示词（如 `cracked tile`）→ 映射到项目类别，不用重训模型
- 三种映射模式：`mapped`（默认，逐行映射）/ `direct`（提示词同名直连）/ `prompt`（自由描述，按类名模糊匹配）
- 模型进程内单例，换提示词只调 `set_classes`；有 CUDA 自动用 GPU（界面显示显卡名/显存），无 GPU 回退 CPU
- 首次需权重：`python download_weights.py --extra`（`yolov8s-worldv2.pt` + 文本编码器 `ViT-B-32.pt`，共约 364MB，走镜像）

**④ SAM2 交互式分割**
- 画布工具栏魔法棒「智能圈选」：点目标中心出掩码预览（`Alt+点` = 负样本，`Shift+拖` = 框选）
- `Enter` 确认转成 polygon 标注（类别用当前类别，可再改）；`Esc` 取消；预览请求 300ms 防抖
- 后端按 `SAM2 → mobile_sam → FastSAM` 三级降级；都没有时入口置灰并给出安装命令（不隐藏功能）
- 首次加载约 5–10 秒（可在右侧勾选「启动时预加载」）；单次推理 CPU 约 1–3 秒，RTX 5070 热推理约 0.01 秒；同图同点集 5 分钟内命中缓存
- 掩码转多边形复用 `polygon_from_mask_cv`，并做「≤200 点 + 无自相交 + 坐标在图像内」清洗，保证能导出

**⑤ 顶点吸附**
- 拖多边形顶点时自动贴近图像边缘（Sobel 边缘图，最长边缩放到 800 计算）
- 强度：关闭 / 弱 6px / 中 12px（默认）/ 强 20px，选择会持久化；按住 `Alt` 临时关闭
- 吸附成功顶点放大 1.3 倍 + 青色高亮环；边缘不明显（密度 <2%）会提示
- 吸附半径按缩放反算，屏幕视觉吸力一致；存盘坐标始终是原图像素
- 矩形/椭圆不受影响（只有多边形顶点吸附）

**大权重下载**（一次性，走本机可用镜像）：
```
python download_weights.py --extra
# yolov8s-worldv2.pt + ViT-B-32.pt + sam2_hiera_tiny.pt（FastSAM-s.pt 可选兜底）
```
已有权重会自动跳过；FastSAM 仅作三级兜底，SAM2 可用时无需下载。

### 5.9 交互增强与新版界面

**导入已有标注**：图片列表上方「导入标注」→ 三步向导（来源 / 类别映射 / 预览确认），支持 YOLO、YOLO-Seg、
LabelMe、COCO、VOC；预扫描只读，先给出匹配数、未匹配文件、缺失标注图片、冲突图片；类别未映射会跳过并计数；
`merge` 保留人工标注，`replace` 需输入「替换」二次确认（锁定标注始终保留）；导入标注 `source=import`、`confirmed=0`。

**画布效率**
- 多选：`Ctrl+点击` 累加、`Shift+点击` 范围；`Ctrl+C / Ctrl+V` 复制粘贴（同图每次 +10px 级联偏移，跨图按目标尺寸等比缩放并自动选中）
- 锁定：`L` 锁定 / `Shift+L` 解锁，也可点标注列表里的「锁定」；锁定后显示小锁、虚线描边，点不中、不能拖/改顶点/改类别/删除，但仍参与校验与导出；`locked` 为新增字段，旧数据默认未锁定
- 连续标注：右侧「编号显示 → 连续标注」开关（默认开）；关闭后画完自动回选择工具
- 类别记忆：按矩形/椭圆/多边形分别记住上次类别（存 localStorage），刷新后保留；`[` `]` 切上/下一个类别，`Alt+点击` 取已有标注的类别
- 顶部「⚡ 自动标注」：来源（本地 YOLO / 开放词表 / VL API / SAM）、范围（当前图 / 选中 / 筛选结果 / 全部未标注）、置信度、覆盖策略、先试跑 20 张，并给出预估耗时；右侧原预标注卡片仍保留为高级配置

**界面结构**
- 左侧 6 个一级视图：画布 / 项目 / 数据集 / 统计 / 模型 / 设置；≥1440px 自动展开为 200px，其余为 56px 图标条
- 视图内分组可折叠（记住展开状态，支持全部展开/收起，Tab + Enter 可操作，带 `aria-expanded`）
- 深链接：`/#/stats`、`/#/models` 等，刷新后停留在原视图；设置 → 外观可切回「旧版三栏布局」
- ≤768px 变为底部 5 个入口（画布 / 项目 / 数据集 / 模型 / 更多），「更多」里放统计与设置；390px 无横向溢出
- 启动加载窗：彩漫风，DPI 感知、矢量网点、60fps 事件驱动；按 `Esc` 可取消启动

**移动端与可访问性（2026-10-25 修毛病轮）**
- 390px 画布铺满顶栏与底栏之间；底部「更多」提供统计 / 设置 / 图片列表 / 属性面板，Esc 或点遮罩关闭
- Toast 固定在顶栏下方，不再遮挡账号/退出；最多同时 3 条
- 浅色、深色主题的辅助文字对比度均 ≥ 4.5:1（深 5.46 / 浅 5.67）
- 图片列表、标注列表可用键盘 Enter/Space 操作；导航、折叠标题、列表行有 3px 焦点环
- 快捷键：`?` 打开面板、`Ctrl+S` 保存、`Ctrl+A` 全选、`PageUp/PageDown` 翻图、`+/-/0` 缩放、`S` SAM、`M` 移动；输入框/导入/自动标注/更多面板均可 Esc 关闭
- 右侧标注操作按钮在手机上为 32px 高，复选框 18px；开放词表输入、颜色选择器均有可访问名称
- 视图内自动隐藏与折叠分组标题重复的卡片标题；标注来源 `human` 显示为「人工」

---

## 6. 磁盘占用与清理

| 项目 | 位置 | 说明 |
|---|---|---|
| 原图+缩略图 | `data/projects/*/images|thumbs` | 内容哈希去重 |
| 导出产物 | `data/projects/*/exports` | 手动删除 |
| 隔离区 | `data/projects/*/isolation` | 界面「隔离区管理」清理 |
| 权重 | `weights/` | 轻量 YOLO 约 6–12MB/个；YOLO-World 26MB + CLIP 338MB；SAM2 tiny 149MB |
| YOLO 环境 | Python site-packages | 2.5–3GB |

**备份（区分源码/数据，数据位置自动按当前解析结果）**：
```
python tools/backup.py source --dry-run   # 先看要备份什么（源码，不含 data/weights）
python tools/backup.py source             # 生成源码 zip 到上一级 _归档/
python tools/backup.py data               # 备份当前 DATA_ROOT（输出会写明路径与来源：环境变量/指针/默认）
```

---

## 6.5 忘记密码找回（手机号）

登录页提供「忘记密码？通过手机号找回」，两条通道：

**通道一：备份恢复码（默认可用，零依赖）**
1. 登录后点击顶栏「账号」→ 输入手机号 → 「保存绑定并生成备份恢复码」
2. 系统返回 16 位恢复码，**仅显示一次，请立即抄写保存**
3. 忘记密码时：登录页 → 忘记密码 → 「备份恢复码」标签 → 输入手机号 + 恢复码 + 新密码即可重置；重置成功后旧恢复码自动作废（需重新登录生成新的）

**通道二：短信验证码（可选，需阿里云短信服务）**
1. 「账号」弹窗中配置阿里云短信：AccessKey ID/Secret、短信签名、模板 Code（模板需含 `${code}` 变量；需 AliyunDysmsFullAccess 权限与已备案签名/模板）
2. 找回时输入绑定手机号 → 获取验证码（60 秒冷却、10 分钟有效、错误 5 次作废）→ 重置

安全设计：找回接口免登录但有完整防护——发送限频、验证码尝试上限、手机号探测统一文案（不泄露绑定状态）、重置需密码策略校验、全程写审计日志、AccessKey/恢复码明文永不回传前端。

未配置短信时通道一会明确提示并引导使用备份恢复码。

## 7. 安全须知（务必阅读）

1. **公网链接勿分享**：任何拿到地址并知道密码的人都能访问你的图片
2. 密码至少 8 位含字母数字；登录失败有限流与锁定
3. API Key 仅存后端 `data/settings.json`，任何接口不下发明文；请勿把该文件发给他
4. 离线模式图片不出本机；API 模式仅上传当次识别的图片且 UI 明示
5. 用完可运行 `stop.bat` 断开公网（结束 flask 与 cloudflared）
6. 不要把整个 `data/` 目录上传到公开仓库（含密码哈希与 API Key）

---

## 8. 常见问题

- **隧道不可用**：查看 `logs_server.txt`；断网时本地功能不受影响，仅公网访问暂不可用
- **本地 YOLO 提示未安装**：运行 `install-yolo.bat`
- **上传大图失败**：单请求体上限 100MB（Cloudflare），前端已自动分批；仍失败请减少每批张数
- **手机顶点拖不动/误触**：顶点命中半径触屏为 24px，用顶点编辑工具（画布工具条第 4 个）
- **端口被占用**：默认 127.0.0.1:5180，可用环境变量 `AUTOLABEL_PORT` 临时改端口（隧道配置需同步修改）
- **开放词表提示缺少文本编码器**：`ViT-B-32.pt` 没下全，运行 `python download_weights.py ViT-B-32.pt`（约 338MB）
- **智能圈选点了没反应/很慢**：首次要加载模型 5–10 秒，看画布左上角提示；无 GPU 时单次 1–3 秒，RTX 5070 热推理约 0.01 秒；可在右侧勾选「启动时预加载」
- **改了数据位置不生效**：位置在启动时解析，必须重启服务；环境变量 `AUTOLABEL_DATA` 优先级最高，界面改不动时先取消它

## 9. 已知限制

- quick tunnel 地址不固定（升级方案见第 3 节）
- API 预标注仅检测框；如需掩码走本地分割权重
- 外发接口地址（VL API 模式）禁止内网/本机地址，本地大模型需通过公网域名接入
- 自动划分不感知图像内容，同场景连拍需人工检查泄漏
- YOLOv9 不受支持（ultralytics 支持不全）
- SAM2 在 CPU 上单次 1–3 秒（首次加载 5–10 秒）；FastSAM 兜底权重（24MB）未预置，需 `download_weights.py FastSAM-s.pt`
- 开放词表依赖 YOLO-World + CLIP 文本编码器（共约 364MB）；无 GPU 时首图较慢，后续复用模型
- 顶点吸附只对多边形生效；低对比度图片会提示「边缘不明显」，此时吸附可能无效

## 10. 目录结构

| 路径 | 说明 |
| --- | --- |
| `app.py` / `entry.py` | 应用入口（源码态 / 打包态） |
| `routes_*.py` | HTTP 路由（核心、图片、批次、数据、AI、系统） |
| `storage.py` / `snapshots.py` / `exporters.py` / `importer.py` | 数据层、版本快照、导出、外部标注导入 |
| `inference.py` / `segmentation.py` / `embeddings.py` | 本地推理、交互式分割、图像嵌入 |
| `auth.py` / `appcommon.py` / `utils.py` / `tasks.py` | 认证、公共设施、配置解析、异步任务 |
| `launcher.pyw` / `start.bat` / `stop.bat` | 无控制台启动器与启停脚本 |
| `download_weights.py` | 权重下载（多源 + SHA256 校验） |
| `static/` / `templates/` | 原生前端（HTML/CSS/JS/Canvas） |
| `tests/` | pytest 回归用例 |
| `tools/` | 示例数据、图标、备份等辅助脚本 |
| `installer/` / `build.spec` | Inno Setup 安装包与 PyInstaller 配置 |
| `requirements*.txt` | 依赖清单（`requirements.lock` 为完整环境快照） |

## 11. 许可

本项目以 GNU Affero General Public License v3.0（AGPL-3.0）发布，全文见 [LICENSE](LICENSE)。
本仓库直接使用 Ultralytics（AGPL-3.0），因此对外分发时需按 AGPL-3.0 提供完整源码；
第三方组件与模型权重的许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

