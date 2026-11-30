# 第三方组件与许可声明

AutoLabel 自身以 **GNU Affero General Public License v3.0（AGPL-3.0）** 发布，全文见
[LICENSE](LICENSE)。

> 为什么是 AGPL-3.0：本项目直接 `import ultralytics` 并在同一进程内使用其推理接口。
> Ultralytics 采用 AGPL-3.0，衍生/组合作品对外分发时也必须按 AGPL-3.0 提供完整源码。
> 若你只在自己机器上使用、不对外分发，AGPL 不产生额外义务；若要以闭源方式分发，
> 需要另行取得 Ultralytics 的商业许可。

## 运行时依赖

| 组件 | 用途 | 许可 |
| --- | --- | --- |
| Ultralytics | 本地 YOLO / YOLO-World / YOLOE 推理 | AGPL-3.0 |
| PyTorch / torchvision | Ultralytics 的计算后端 | BSD-3-Clause |
| OpenCV (opencv-python) | 图像/掩码处理 | Apache-2.0 |
| Pillow | 图像读写与缩放 | HPND |
| NumPy | 数值计算 | BSD-3-Clause |
| Flask | HTTP 路由 | BSD-3-Clause |
| Waitress | WSGI 服务器 | ZPL-2.1 |
| requests | 出站 HTTP（VL API / 下载） | Apache-2.0 |
| lxml | 标注格式转换 | BSD-3-Clause |
| pyotp / qrcode | 两步验证与二维码 | MIT / BSD-3-Clause |
| SAM 2 (sam2) | 交互式分割（可选） | Apache-2.0 |
| cloudflared | Cloudflare Quick Tunnel 客户端（单独下载的二进制） | Apache-2.0 |
| MobileCLIP / CLIP 文本编码器权重 | 开放词表文本编码 | 见各自模型卡（Apple / OpenAI） |

## 模型权重

`weights/` 下的预训练权重不随源码分发，由 `download_weights.py` 在用户机器上下载，
下载后会按内置 SHA256 清单校验。权重版权与许可归各自发布方（Ultralytics、Meta、
Apple、OpenAI 等）所有。

## 前端

前端为手写 HTML/CSS/JavaScript，未引入任何 CDN 或第三方前端框架。
