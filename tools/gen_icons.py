# -*- coding: utf-8 -*-
"""生成 PWA 图标（192 / 512 / maskable512）到 static/icons/。"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "static", "icons")


def draw_icon(size: int, maskable: bool = False) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = int(size * 0.26) if maskable else int(size * 0.12)
    r = int(size * 0.22)
    d.rounded_rectangle([pad, pad, size - pad, size - pad], radius=r, fill=(7, 11, 20, 255))
    # 画布 + 定位框图形
    m = size // 16
    cx, cy = size // 2, size // 2
    s = size // 5
    d.rectangle([cx - s, cy - s, cx + s, cy + s], outline=(59, 130, 246, 255), width=max(2, size // 64))
    d.line([cx - s - m, cy, cx - s + m // 2, cy], fill=(34, 211, 238, 255), width=max(2, size // 64))
    d.line([cx + s - m // 2, cy, cx + s + m, cy], fill=(34, 211, 238, 255), width=max(2, size // 64))
    d.line([cx, cy - s - m, cx, cy - s + m // 2], fill=(34, 211, 238, 255), width=max(2, size // 64))
    d.line([cx, cy + s - m // 2, cx, cy + s + m], fill=(34, 211, 238, 255), width=max(2, size // 64))
    d.ellipse([cx - size // 40, cy - size // 40, cx + size // 40, cy + size // 40],
              fill=(34, 211, 238, 255))
    return img


def save(path: str, img: Image.Image) -> None:
    if ".." in str(path):
        raise ValueError("路径不允许包含上跳段")
    img.save(path, "PNG")


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for size, name in ((192, "icon192.png"), (512, "icon512.png"), (512, "maskable512.png")):
        icon = draw_icon(size, maskable="maskable" in name)
        save(os.path.join(OUT, name), icon)
        print("生成", name)
